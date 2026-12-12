"""Read directly from the existing committed raw catalogue index, not a preview feed."""
import csv,hashlib,json,re,sys
from collections import Counter,defaultdict
from pathlib import Path
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
import boto3
from botocore.config import Config
ROOT=Path(__file__).resolve().parent
REG=ROOT.parent/'key.registry.json'
BUCKET='data-collection-059416028963-us-east-1-an'
OWNER='optima-committed-batches-v1'
def main():
    d=Path(sys.argv[1])
    keys=csv.DictReader((d/'source-coverage-live.csv').open(encoding='utf-8-sig'))
    todo={r['source_key']:r for r in keys if int(r['fresh_committed'])==0}
    registry=json.loads(REG.read_bytes())['sources_by_id']
    g=boto3.client('glue',region_name='us-east-1')
    s=boto3.client('s3',region_name='us-east-1',config=Config(max_pool_connections=10,connect_timeout=5,read_timeout=20))
    batches=[]
    for p in g.get_paginator('get_partitions').paginate(DatabaseName='optima_collected_data',TableName='committed_records'):
        for part in p['Partitions']:
            key,dataset=part['Values']
            if key in todo and part['Parameters'].get('optima_owner')==OWNER:
                batches.append((key,dataset,part))
    def f(t):
        key,ds,part=t;location=urlsplit(part['StorageDescriptor']['Location'])
        if location.scheme!='s3' or location.netloc!=BUCKET or not location.path.startswith('/research-data/athena-committed/'):
            return None
        names=s.list_objects_v2(Bucket=BUCKET,Prefix=location.path.lstrip('/'),MaxKeys=10)
        objects=[x for x in names.get('Contents',[]) if x['Size']<=24*1024*1024 and x['Size']>0]
        if not objects:return None
        matching=[]
        for ob in objects:
            fp=s.get_object(Bucket=BUCKET,Key=ob['Key'])['Body']
            try:body=fp.read(25*1024*1024)
            finally:fp.close()
            h=hashlib.sha256(body).hexdigest()
            if h==part['Parameters'].get('manifest_sha256'):
                matching.append((ob['Key'],body,h))
        if len(matching)!=1:return None
        i,body,h=matching[0];regex=(r's3://'+re.escape(BUCKET)+r'/research-data/raw/source='+re.escape(key)+r'/dataset='+re.escape(ds)+r'/[^\s]+-([0-9a-f]{64})\.jsonl')
        potential=[(m[0],m[1]) for l in body.decode('utf-8').splitlines() if (m:=re.fullmatch(regex,l))]
        if not potential:return None
        examples=[]
        for uri,hh in list(dict.fromkeys([potential[-1],potential[0],potential[len(potential)//2]])):
            file=urlsplit(uri).path.lstrip('/')
            ob=s.head_object(Bucket=BUCKET,Key=file)
            if 0<ob['ContentLength']<=4*1024*1024:examples.append({'s3_uri':uri,'sha256':hh,'bytes':ob['ContentLength']})
        if not examples:return None
        cid=todo[key]['catalog_id']; r=registry[cid]
        return {'source_key':key,'catalogue_id':cid,'dataset':ds,'profile':r['metadata_version']['target_profile_id'],
                'trace_state':todo[key]['trace_state'],'committed_partition_manifest':'s3://'+BUCKET+'/'+i,
                'committed_manifest_sha256':h,'listed_raw_batches':len(potential),'examples':examples}
    out=[]
    with ThreadPoolExecutor(max_workers=8) as ex:
        for d0 in ex.map(f,batches):
            if d0:out.append(d0)
    summary={'missing_or_uncommitted_sources_checked':len(todo),'matching_checkpoint_catalogue_partitions':len(batches),
             'verified_manifest_partitions':len(out),'source_keys_with_alternate_committed_raw_batch_routes':len({x['source_key'] for x in out}),
             'requested_raw_examples':sum(len(x['examples']) for x in out),
             'from_no_published_metadata_receipt':len({x['source_key'] for x in out if x['trace_state']=='no_published_metadata_receipt_found'}),
             'note':'Committed collector file references only; original completeness and route still require m7i admission.'}
    (d/'alternative-committed-routes.json').write_text(json.dumps(out,indent=2)+'\n')
    (d/'alternative-committed-route-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary),flush=True)
if __name__=='__main__':main()
