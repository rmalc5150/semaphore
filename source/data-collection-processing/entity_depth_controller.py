"""Controller moves committed metadata and original bytes. Extract/score on m7i."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json,os,re,subprocess,tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from metadata_profile_worker_controller import worker_connection,remote
from nonnews_calibration_controller import ENV,ROOT,BUCKET,digest

NAME='non-news-entity-depth-2026-12-10'
DEST='/home/ec2-user/semiotic-run/'+NAME
OUT=ROOT/'sandbox/semiotic'/NAME

def put(ssh,path,name=None):
    dest=DEST+'/'+(name or path.name)
    with path.open('rb') as f:remote(ssh,['tee',dest+'.part'],stdin=f,stdout=subprocess.DEVNULL,check=True)
    remote(ssh,['mv','--',dest+'.part',dest],check=True)
def get(ssh,name):
    p=OUT/(name+'.part');dest=DEST+'/'+name
    h=remote(ssh,['sha256sum',dest],capture_output=True,text=True,check=True).stdout.split()[0]
    with p.open('wb') as f:remote(ssh,['cat',dest],stdout=f,check=True)
    if digest(p)!=h:raise ValueError('result transfer checksum mismatch')
    p.replace(OUT/name)
def task(ssh,stage):
    remote(ssh,[*ENV,DEST+'/entity_depth_worker.py',stage,DEST],check=True)
def relay_files(ssh,items,folder):
    s=boto3.client('s3',region_name='us-east-1',config=Config(connect_timeout=5,read_timeout=20,
        retries={'total_max_attempts':2},max_pool_connections=18))
    results=[]
    with ThreadPoolExecutor(max_workers=14) as ex,TemporaryDirectory(prefix='entity-depth-relay-') as td:
        def fetch(obj):
            key,uri,cap=obj
            u=urlsplit(uri)
            if u.scheme!='s3' or u.netloc!=BUCKET or not u.path.startswith('/research-data/') or u.query or u.fragment:
                raise ValueError('ref outside controlled AWS archive')
            if not re.fullmatch(r'[0-9a-f]{64}(?:\.(?:parquet|receipt))?',key):raise ValueError('bad destination')
            try:
                r=s.get_object(Bucket=BUCKET,Key=u.path.lstrip('/'));body=r['Body']
                try:
                    if r['ContentLength']>cap:return key,'over_size_limit',None
                    dst=Path(td)/key
                    with dst.open('wb') as f:
                        for chunk in body.iter_chunks(chunk_size=1<<20):f.write(chunk)
                    if dst.stat().st_size!=r['ContentLength']:return key,'length_mismatch',None
                    return key,'read',dst
                finally:body.close()
            except ClientError as e:return key,str(e.response['Error']['Code']),None
            except Exception as e:return key,type(e).__name__,None
        for i in range(0,len(items),90):
            paths=[]
            for name,state,p in ex.map(fetch,items[i:i+90]):
                results.append({'file':name,'status':state})
                if p:paths.append(p)
            if paths:
                t=Path(td)/'buffer.tar'
                with tarfile.open(t,'w') as a:
                    for p in paths:a.add(p,arcname=p.name,recursive=False)
                with t.open('rb') as f:
                    remote(ssh,['tar','--skip-old-files','--no-same-owner','--no-same-permissions','-x','-C',DEST+'/'+folder,'-f','-'],stdin=f,check=True)
                t.unlink()
                for p in paths:p.unlink()
            print(json.dumps({'stream':folder,'seen':len(results),'total':len(items),
                              'relayed':sum(x['status']=='read' for x in results)}),flush=True)
    p=OUT/(folder+'-relay.json');p.write_text(json.dumps(results)+'\n');put(ssh,p)
def main():
    p=argparse.ArgumentParser()
    p.add_argument('stage',choices=('intake','intake-staged','originals','freeze','diagnose','verify','fixtures'))
    s=p.parse_args().stage
    os.environ.setdefault('AWS_DEFAULT_REGION','us-east-1');OUT.mkdir(parents=True,exist_ok=True)
    with worker_connection() as ssh:
        remote(ssh,['install','-d','-m','700',DEST,DEST+'/originals',DEST+'/metadata-jobs'],check=True)
        put(ssh,ROOT/'entity_depth_worker.py')
        if (OUT/'reviewed-isic-seeds.json').exists():put(ssh,OUT/'reviewed-isic-seeds.json')
        if s=='intake':
            p=OUT/'job-refs.json';put(ssh,p)
            put(ssh,ROOT/'sandbox/semiotic/profile-sample-50-2026-12-05/selection-plan.csv')
            refs=json.loads(p.read_text())
            # Receipt and Parquet bytes pass through; m7i does hash/row checks and sampling.
            items=[]
            for r in refs:
                items.append((r['job_id']+'.receipt',r['receipt_uri'],65536))
                items.append((r['job_id']+'.parquet',r['output_uri'],64*1024*1024))
            relay_files(ssh,items,'metadata-jobs')
            task(ssh,s)
            for name in ('intake-summary.json','original-requests.json'):get(ssh,name)
        elif s=='intake-staged':
            task(ssh,'intake')
            for name in ('intake-summary.json','original-requests.json'):get(ssh,name)
        elif s=='originals':
            req=json.loads((OUT/'original-requests.json').read_text())
            relay_files(ssh,[(h,a['s3_uri'],10*1024*1024) for h,a in req.items()],'originals')
        else:
            task(ssh,s)
            names={'freeze':['cohort-manifest.json'],'diagnose':['diagnosis.json','regression-misses.csv','verified-isic-examples.csv'],
                   'verify':['test-summary.json','entity-review.csv','isic-review.csv','verification-by-source.csv',
                             'typed-observations.jsonl.gz','entity-depth-ledger.sqlite3','README.md'],
                   'fixtures':['fixture-results.json']}[s]
            for n in names:get(ssh,n)

if __name__=='__main__':main()
