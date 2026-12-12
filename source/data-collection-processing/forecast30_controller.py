"""Controller-only AWS transactions and transfer. No parsing, training or scoring on t3."""
import collections,json,re,subprocess,sys,time
from pathlib import Path
import boto3
from botocore.exceptions import ClientError
import entity_depth_controller as relay
from entity_depth_controller import worker_connection,remote,ENV,ROOT,digest,BUCKET
RUN='forecast-30000-2026-12-11';DEST='/home/ec2-user/semiotic-run/'+RUN;OUT=ROOT/'sandbox/semiotic'/RUN
PREV='/home/ec2-user/semiotic-run/non-news-free-text-entities-2026-12-10'
SECRET='metadata-engine/semiotic-forecast-test-writer';REGION='us-east-1'
DATABASE='optima_semiotic_forecast_test';TABLE='versioned_observations_20261211';WORKGROUP='optima-collected-data'
PREFIX='research-data/sandbox/semiotic/'+RUN
TEXT_RUNTIME='/home/ec2-user/semiotic-run/isic-news-benchmark/independent-field-tests-dec08/gliner/packages:/home/ec2-user/semiotic-run/hybrid/packages:/home/ec2-user/semiotic-run/hybrid/nlp'
RUNTIME=[a+':'+PREV+'/registry-packages:'+TEXT_RUNTIME if a.startswith('PYTHONPATH=') else a for a in ENV]
def client(n):return boto3.client(n,region_name=REGION)
def put(s,p,name=None):
    n=DEST+'/'+(name or p.name)
    with p.open('rb') as f: remote(s,['tee',n+'.part'],stdin=f,stdout=subprocess.DEVNULL,check=True)
    remote(s,['mv','--',n+'.part',n],check=True)
def get(s,n,target):
    from pathlib import Path
    full=DEST+'/'+n
    h=remote(s,['sha256sum',full],text=True,capture_output=True,check=True).stdout.split()[0]
    p=target.with_suffix(target.suffix+'.part')
    with p.open('wb') as f:remote(s,['cat',full],stdout=f,check=True)
    if digest(p)!=h:raise ValueError('transfer SHA mismatch')
    p.replace(target)
def invoke(s,phase,batch,sql=False):
    kw={}
    if sql:kw['input']=client('secretsmanager').get_secret_value(SecretId=SECRET)['SecretString'].encode()
    env=['env','OPTIMA_FORECAST_TEXT=1',*RUNTIME[1:]] if phase=='fresh' else RUNTIME
    remote(s,[*env,DEST+'/forecast30_worker.py',phase,DEST,batch],check=True,**kw)
def use_athena(q):
    a=client('athena')
    job=a.start_query_execution(QueryString=q,WorkGroup=WORKGROUP,ResultConfiguration={
        'OutputLocation':f's3://{BUCKET}/{PREFIX}/athena-results/'})['QueryExecutionId']
    for i in range(100):
        s=a.get_query_execution(QueryExecutionId=job)['QueryExecution']['Status']
        if s['State']=='SUCCEEDED':
            return job,[[x.get('VarCharValue') for x in r['Data']] for r in a.get_query_results(QueryExecutionId=job,MaxResults=50)['ResultSet']['Rows']]
        if s['State'] in {'FAILED','CANCELLED'}:raise RuntimeError(s.get('StateChangeReason') or s['State'])
        time.sleep(1)
    raise TimeoutError('Athena readback '+job)
def publication(s,batch):
    output=OUT/'publication';output.mkdir(exist_ok=True)
    for k in (batch+'.parquet',batch+'-manifest.json'):
        get(s,'publication/'+k,output/k)
    m=json.loads((output/(batch+'-manifest.json')).read_text());f=output/(batch+'.parquet')
    if m['parquet_sha256']!=digest(f):raise ValueError('Parquet digest invalid')
    invoke(s,'stage',batch,True)
    ss=client('s3');g=client('glue')
    prefix=PREFIX+'/observations/'+batch
    location=f's3://{BUCKET}/{prefix}/'
    data_key=prefix+'/part.parquet'
    try:
        with f.open('rb') as b:ss.put_object(Bucket=BUCKET,Key=data_key,Body=b,IfNoneMatch='*',Metadata={'sha256':m['parquet_sha256']})
    except ClientError as e:
        if e.response['Error']['Code'] not in ('412','PreconditionFailed'):raise
    h=ss.head_object(Bucket=BUCKET,Key=data_key)
    if h['Metadata'].get('sha256')!=m['parquet_sha256'] or h['ContentLength']!=f.stat().st_size:raise ValueError('immutable S3 conflict')
    cols=m['columns']
    def descriptor(loc):
        return {'Columns':cols,'Location':loc,'InputFormat':'org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat',
            'OutputFormat':'org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat',
            'SerdeInfo':{'SerializationLibrary':'org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe'}}
    try:g.create_database(DatabaseInput={'Name':DATABASE,'Description':'Isolated forecast sandbox versioned metadata observations'})
    except g.exceptions.AlreadyExistsException:pass
    storage=descriptor(f's3://{BUCKET}/{PREFIX}/observations/')
    # The physical files already carry batch_id. Partitioning by a separate
    # receipt key lets the readback check that the value in the file agrees.
    try:g.create_table(DatabaseName=DATABASE,TableInput={'Name':TABLE,'TableType':'EXTERNAL_TABLE','Parameters':{'EXTERNAL':'TRUE'},
           'StorageDescriptor':storage,'PartitionKeys':[{'Name':'receipt_batch','Type':'string'}]})
    except g.exceptions.AlreadyExistsException:
        old=g.get_table(DatabaseName=DATABASE,Name=TABLE)['Table'];assert old['StorageDescriptor']['Location']==storage['Location']
        assert old['StorageDescriptor']['Columns']==cols
    try:g.create_partition(DatabaseName=DATABASE,TableName=TABLE,PartitionInput={'Values':[batch],'StorageDescriptor':descriptor(location)})
    except g.exceptions.AlreadyExistsException:
        assert g.get_partition(DatabaseName=DATABASE,TableName=TABLE,PartitionValues=[batch])['Partition']['StorageDescriptor']['Location']==location
    q=f"""SELECT count(*), count(distinct observation_id), min(producer_version), max(producer_version),
          count_if(batch_id <> receipt_batch OR run_id <> '{RUN}' OR original_sha256 IS NULL OR profile_version IS NULL)
          FROM {DATABASE}.{TABLE} WHERE receipt_batch='{batch}'"""
    aid,out=use_athena(q)
    expect=[str(m['observations']),str(m['observations']),m['producer_version'],m['producer_version'],'0']
    if len(out)!=2 or out[1]!=expect:raise ValueError(('Athena readback mismatch',out,expect))
    receipt={'athena_query_id':aid,'athena_database':DATABASE,'athena_table':TABLE,'observations':m['observations'],
             's3_object':f's3://{BUCKET}/{data_key}','parquet_sha256':m['parquet_sha256'],'status':'athena_verified'}
    p=output/(batch+'-athena-readback.json');p.write_text(json.dumps(receipt,sort_keys=True)+'\n')
    put(s,p,'publication/'+p.name);invoke(s,'commit',batch,True)
    (output/(batch+'-committed.json')).write_text(json.dumps({**m,**receipt,'status':'committed'},indent=2)+'\n')
def fresh_inventory(s,batch,per_source,uncovered_only=False):
    broad=OUT/'all-source-cohort-inventory.json'
    breadth=broad.is_file()
    inv=json.loads((broad if breadth else OUT/'committed-job-inventory.json').read_text())
    use=collections.defaultdict(int);chosen=[]
    seen=set()
    for p in (OUT/'source-batches').glob('*.json'):
        if p.stem!=batch:seen.update(r['job_id'] for r in json.loads(p.read_text()))
    if breadth:
        used_keys=set()
        tried=collections.Counter()
        for x in sorted((OUT/'source-batches').glob('*.json')):
            if x.stem==batch:continue
            for r in json.loads(x.read_text()):
                if r.get('coverage_sweep'):tried[r['source']]+=1
        published={k for p in (OUT/'publication').glob('fresh-*-committed.json') for k in json.loads(p.read_text())['sources']}
        # One route per pass before substituting volume from dense sources.
        by=collections.defaultdict(list)
        for r in inv['jobs']:
            if r['job_id'] not in seen and (not uncovered_only or r['source'] not in published):by[r['source']].append(r)
        order=sorted(by,key=lambda k:(k in published,tried[k],k))
        for source in order:
            rows=sorted(by[source],key=lambda x:(x['output_rows']>3000,x['output_rows']<8,-min(x['output_rows'],35),x['finished_at'],x['job_id']))
            slots=min(2,len(rows))
            chosen.extend({**x,'coverage_sweep':True} for x in rows[:slots])
            used_keys.add(source)
            if len(chosen)>=min(620,2*max(25,per_source)):break
    else:
        for r in inv['jobs']:
            if r['job_id'] not in seen and use[r['source']]<per_source:
                chosen.append(r)
                use[r['source']]+=1
    (OUT/'source-batches').mkdir(exist_ok=True)
    p=OUT/'source-batches'/(batch+'.json')
    if p.exists():chosen=json.loads(p.read_text())
    else:p.write_text(json.dumps(chosen)+'\n')
    sref=OUT/'source-entries.json';sref.write_text(json.dumps(inv['source_entries'])+'\n')
    put(s,p,'job-refs.json');put(s,sref)
    # Adapt the proven controller relay for this dedicated run directory.
    relay.DEST=DEST;relay.OUT=OUT
    objects=[]
    for r in chosen:
        objects.extend(((r['job_id']+'.receipt',r['receipt_uri'],65536),(r['job_id']+'.parquet',r['output_uri'],64*1024*1024)))
    relay.relay_files(s,objects,'metadata-jobs')
    if not chosen:raise ValueError('no unused committed job references')
    invoke(s,'prepare',batch)
    for n in ('frame-summary.json','original-requests.json'):
        get(s,n,OUT/n)
    (OUT/(batch+'-frame.json')).write_bytes((OUT/'frame-summary.json').read_bytes())
    req=json.loads((OUT/'original-requests.json').read_text())
    relay.relay_files(s,[(h,a['s3_uri'],10*1024*1024) for h,a in req.items()],'originals')
    invoke(s,'fresh',batch)
    get(s,'admission-summary.json',OUT/(batch+'-admission.json'))
    get(s,batch+'-holding.jsonl',OUT/(batch+'-holding.jsonl'))
    return json.loads((OUT/(batch+'-admission.json')).read_text())['fresh_admitted']
def main():
    phase=sys.argv[1];batch=sys.argv[2] if len(sys.argv)>2 else 'canary-000'
    assert re.fullmatch('[a-z0-9-]{1,60}',batch)
    OUT.mkdir(exist_ok=True,parents=True)
    if phase=='fresh' and (OUT/'breadth-hold').is_file():
        print('Stopped at a batch boundary for catalogue-wide admission.',flush=True)
        raise SystemExit(75)
    with worker_connection() as s:
        remote(s,['install','-d','-m','700',DEST,DEST+'/publication',DEST+'/originals',DEST+'/batch-frames',DEST+'/metadata-jobs'],check=True)
        put(s,ROOT/'forecast30_worker.py')
        if phase=='canary':invoke(s,'canary',batch)
        elif phase=='fresh':
            if not fresh_inventory(s,batch,int(sys.argv[3]) if len(sys.argv)>3 else 5,'--uncovered' in sys.argv):return
        elif phase!='publish':raise ValueError(phase)
        publication(s,batch)
if __name__=='__main__':main()
