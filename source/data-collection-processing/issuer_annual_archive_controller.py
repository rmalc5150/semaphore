"""Controller for archive reads and worker transfer. No publisher fetch or database writes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit
import boto3

from metadata_profile_worker_controller import RUNTIME, WORKER_ID, worker_connection, remote

ROOT=Path(__file__).resolve().parent
NAME='issuer-archived-annual-2026-12-10'
OUT=ROOT/'sandbox/semiotic'/NAME
HOME='/home/ec2-user/semiotic-run/'
DEST=HOME+NAME
REC=HOME+'eodhd-industry-recovery-2026-12-10'
INIT=HOME+'eodhd-rds-import-2026-12-10'
R2=HOME+'issuer-market-evidence-pilot-r2-2026-12-10'
REGION='us-east-1'
os.environ.setdefault('AWS_DEFAULT_REGION',REGION)
BUCKET='data-collection-059416028963-us-east-1-an'
ENV=['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64',f'PYTHONPATH={RUNTIME}/packages:{REC}:{HOME}v11-replay-2026-12-02/parser-packages',f'{RUNTIME}/bin/python3.12']
def digest(p):
    with p.open('rb') as f:
        h=hashlib.sha256()
        for piece in iter(lambda:f.read(1<<20),b''):h.update(piece)
    return h.hexdigest()
def put(ssh,p,name=None):
    dest=DEST+'/'+(name or p.name)
    with p.open('rb') as f:remote(ssh,['tee',dest+'.part'],stdin=f,stdout=subprocess.DEVNULL,check=True)
    remote(ssh,['bash','-c','set -e; test "$(sha256sum "$1" | cut -d" " -f1)" = "$3"; mv -- "$1" "$2"','bash',dest+'.part',dest,digest(p)],check=True)
def get(ssh,name):
    path=DEST+'/'+name
    expected=remote(ssh,['sha256sum',path],capture_output=True,text=True,check=True).stdout.split()[0]
    part=OUT/(name+'.part')
    with part.open('wb') as f:remote(ssh,['cat',path],stdout=f,check=True)
    if digest(part)!=expected:raise ValueError('transfer checksum mismatch')
    part.replace(OUT/name)
def prepare():
    from issuer_annual_archive_lookup import ROUTES
    with worker_connection() as ssh:
        remote(ssh,['install','-d','-m','700',DEST],check=True)
        put(ssh,ROOT/'issuer_annual_archive_lookup.py')
        remote(ssh,[*ENV,DEST+'/issuer_annual_archive_lookup.py',DEST,REC,INIT],check=True)
        get(ssh,'route-coverage.json')
        for n in ROUTES:
            if remote(ssh,['test','-s',f'{DEST}/{n}.sql']).returncode==0:get(ssh,n+'.sql')
    print((OUT/'route-coverage.json').read_text(),flush=True)
def query(extra=False):
    a=boto3.client('athena',region_name=REGION)
    s=boto3.client('s3',region_name=REGION)
    paths=sorted(p for p in OUT.glob('*.sql') if (p.stem=='archived_metadata')==extra)
    def run(p):
        sql=p.read_text()
        receipt=OUT/(p.stem+'.query-id')
        qid=receipt.read_text().strip() if receipt.exists() else a.start_query_execution(QueryString=sql,WorkGroup='optima-collected-data',
            QueryExecutionContext={'Database':'optima_collected_data'})['QueryExecutionId']
        receipt.write_text(qid+'\n')
        print(p.stem,qid,flush=True)
        for _ in range(130):
            q=a.get_query_execution(QueryExecutionId=qid)['QueryExecution'];state=q['Status']['State']
            if state in {'SUCCEEDED','FAILED','CANCELLED'}:break
            time.sleep(2)
        else:state='timed_out'
        row={'route':p.stem,'query_id':qid,'state':state,'bytes_scanned':q.get('Statistics',{}).get('DataScannedInBytes')}
        if state=='SUCCEEDED':
            u=urlsplit(q['ResultConfiguration']['OutputLocation'])
            s.download_file(u.netloc,u.path.lstrip('/'),str(OUT/(p.stem+'.csv')))
        else:row['reason']=q['Status'].get('StateChangeReason')
        print(json.dumps(row),flush=True)
        return row
    with ThreadPoolExecutor(max_workers=5) as pool:rows=list(pool.map(run,paths))
    (OUT/('metadata-query-audit.json' if extra else 'query-audit.json')).write_text(json.dumps(rows,indent=2)+'\n')
def collect():
    """Resume owned queries without resubmission and retain raw scan state."""
    a=boto3.client('athena',region_name=REGION)
    s=boto3.client('s3',region_name=REGION)
    receipts=sorted(OUT.glob('*.query-id'))
    rows=[]
    for p in receipts:
        name=p.name.removesuffix('.query-id')
        qid=p.read_text().strip()
        q=a.get_query_execution(QueryExecutionId=qid)['QueryExecution']
        state=q['Status']['State']
        row={'route':name,'query_id':qid,'state':state,'bytes_scanned':q.get('Statistics',{}).get('DataScannedInBytes')}
        if state=='SUCCEEDED':
            f=OUT/(name+'.csv')
            if not f.exists():
                u=urlsplit(q['ResultConfiguration']['OutputLocation'])
                s.download_file(u.netloc,u.path.lstrip('/'),str(f))
        elif q['Status'].get('StateChangeReason'):row['reason']=q['Status']['StateChangeReason']
        print(json.dumps(row),flush=True);rows.append(row)
    for extra in (False,True):
        p=OUT/('metadata-query-audit.json' if extra else 'query-audit.json')
        p.write_text(json.dumps([x for x in rows if (x['route']=='archived_metadata')==extra],indent=2)+'\n')

def plan():
    with worker_connection() as ssh:
        put(ssh,ROOT/'issuer_annual_archive_worker.py')
        if (OUT/'query-audit.json').exists():put(ssh,OUT/'query-audit.json')
        handoff=ROOT/'sandbox/semiotic/profile-sample-50-2026-12-05/handoffs'
        for code in ('005','007','008','092','098','174'):
            f=handoff/(code+'.json')
            if f.exists() and remote(ssh,['test','-s',DEST+f'/frozen-{code}.json']).returncode!=0:
                put(ssh,f,f'frozen-{code}.json')
        if (OUT/'opendart-archive-audit.json').exists():put(ssh,OUT/'opendart-archive-audit.json')
        for p in OUT.glob('*.csv'):
            if p.stem in {'sec_edgar','disclosure_documents','hkex_news','edinet_filings','market_source_174','south_korea_fss_opendart','cninfo_mainland_china_company_disclosures','archived_metadata','opendart-exact-archive'}:
                put(ssh,p)
        remote(ssh,[*ENV,DEST+'/issuer_annual_archive_worker.py','plan',DEST,REC,R2],check=True)
        get(ssh,'original-requests.json')
        if not (OUT/'archived_metadata.csv').exists() and remote(ssh,['test','-s',DEST+'/archived_metadata.sql']).returncode==0:
            get(ssh,'archived_metadata.sql')

def originals():
    from botocore.exceptions import ClientError
    from tempfile import TemporaryDirectory
    import re
    s=boto3.client('s3',region_name=REGION)
    requests=json.loads((OUT/'original-requests.json').read_text())
    local=[]
    with TemporaryDirectory(prefix='issuer-annual-archive-') as tmp, worker_connection() as ssh:
        remote(ssh,['install','-d','-m','700',DEST+'/archive-by-sha'],check=True)
        def fetch(item):
            url,x=item; status={'uri':url,'sha256':x['sha256']}
            u=urlsplit(url); key=u.path.lstrip('/')
            h=x['sha256']
            if (u.scheme!='s3' or u.netloc!=BUCKET or not key.startswith('research-data/') or
                    '..' in key.split('/') or not re.fullmatch('[a-f0-9]{64}',h)):raise ValueError('untrusted artifact reference')
            path=Path(tmp)/hashlib.sha256(url.encode()).hexdigest()
            try:
                head=s.head_object(Bucket=BUCKET,Key=key); n=head['ContentLength']; status['bytes']=n
                if not 0<n<=128*1024*1024:return {**status,'status':'byte_limit_or_empty'}
                z=s.get_object(Bucket=BUCKET,Key=key,IfMatch=head['ETag'])['Body']
                with path.open('wb') as f:
                    for piece in z.iter_chunks(chunk_size=1<<20):f.write(piece)
                if path.stat().st_size!=n or digest(path)!=h:return {**status,'status':'checksum_mismatch'}
                return {**status,'status':'read','path':path}
            except ClientError as e:return {**status,'status':'s3_'+str(e.response['Error']['Code'])}
            except (OSError,ValueError) as e:return {**status,'status':type(e).__name__}
        uploaded=set()
        with ThreadPoolExecutor(max_workers=5) as pool:
            for x in pool.map(fetch,requests.items()):
                path=x.pop('path',None)
                if path and x['sha256'] not in uploaded:
                    name='archive-by-sha/'+x['sha256']
                    if remote(ssh,['test','-s',DEST+'/'+name]).returncode!=0:put(ssh,path,name)
                    uploaded.add(x['sha256'])
                if path:path.unlink()
                local.append(x)
        (OUT/'original-read-audit.json').write_text(json.dumps(local,indent=2)+'\n')
        put(ssh,OUT/'original-read-audit.json')
    print(json.dumps({'requested':len(local),'read':sum(x['status']=='read' for x in local)}),flush=True)

def cvm():
    import tempfile
    src=json.loads((ROOT/'config/market-source-pilots.v1.json').read_text())['market_source_178']['dfp']
    s=boto3.client('s3',region_name=REGION)
    with tempfile.TemporaryDirectory(prefix='issuer-cvm-') as td, worker_connection() as ssh:
        refs=[]
        for mode in ('historical','daily'):
            r=src[mode]['receipt'];u=urlsplit(r['artifact_uri'])
            if u.netloc!=BUCKET or not u.path.startswith('/research-data/'):raise ValueError('invalid CVM key')
            name='cvm-'+r['sha256']
            file=Path(td)/name
            s.download_file(BUCKET,u.path.lstrip('/'),str(file))
            if file.stat().st_size!=r['bytes'] or digest(file)!=r['sha256']:raise ValueError('CVM archived object integrity')
            put(ssh,file)
            refs.append({'uri':r['artifact_uri'],'sha256':r['sha256'],'source_url':r['source_url']})
        m=Path(td)/'cvm-manifest.json';m.write_text(json.dumps(refs));put(ssh,m)
        put(ssh,ROOT/'issuer_cvm_archive_worker.py')
        put(ssh,ROOT/'issuer_annual_archive_worker.py')
        remote(ssh,[*ENV,DEST+'/issuer_cvm_archive_worker.py',DEST],check=True)
        for n in ('cvm-issuer-matches.csv','cvm-issuer-matches.jsonl'):get(ssh,n)

def dart_bridge():
    from issuer_opendart_archive_bridge import capture_registry,bridge,lookup_repaired_originals
    digest0=capture_registry(OUT)
    with worker_connection() as ssh:
        put(ssh,ROOT/'issuer_opendart_archive_bridge.py')
        put(ssh,OUT/'dart-corp-registry.zip')
        remote(ssh,[*ENV,DEST+'/issuer_opendart_archive_bridge.py',DEST],check=True)
        get(ssh,'dart-lookup-requests.json')
    bridge(OUT,digest0)
    lookup_repaired_originals(OUT)

def evaluate():
    with worker_connection() as ssh:
        put(ssh,ROOT/'issuer_annual_archive_worker.py')
        put(ssh,OUT/'segment-review-rules.json')
        remote(ssh,[*ENV,DEST+'/issuer_annual_archive_worker.py','evaluate',DEST,REC,R2],check=True)
        for name in ('issuer-summary.csv','staged-isic-candidates.csv','staged-isic-candidates.jsonl',
                     'annual-filing-evidence.jsonl','source-archive-coverage.csv','issuer-identifier-matches.csv','run-summary.json'):
            get(ssh,name)
    print((OUT/'run-summary.json').read_text(),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['prepare','query','metadata-query','collect','plan','originals','cvm','dart-bridge','evaluate'])
    stage=p.parse_args().stage
    if stage=='prepare':prepare()
    elif stage=='query':query()
    elif stage=='metadata-query':query(extra=True)
    elif stage=='collect':collect()
    elif stage=='plan':plan()
    elif stage=='originals':originals()
    elif stage=='cvm':cvm()
    elif stage=='dart-bridge':dart_bridge()
    else:evaluate()
if __name__=='__main__':main()
