"""Control and stream bytes only. Cohort construction and processing run on m7i."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json,os
from pathlib import Path
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from issuer_annual_archive_controller import digest
from metadata_profile_worker_controller import worker_connection,remote,WORKER_ID,RUNTIME,REMOTE_ROOT,BOARD

ROOT=Path(__file__).resolve().parent
OLD_NAME='non-news-calibration-1000-2026-12-10'
NAME=os.environ.get('OPTIMA_NONNEWS_CALIBRATION_RUN',OLD_NAME)
OUT=ROOT/'sandbox/semiotic'/NAME
DEST='/home/ec2-user/semiotic-run/'+NAME
CODE=REMOTE_ROOT+'/data-collection-processing'
ENV=['env','OMP_NUM_THREADS=1',f'LD_LIBRARY_PATH={RUNTIME}/lib64',f'PYTHONPATH={CODE}:{RUNTIME}/packages:{REMOTE_ROOT}/parser-packages',f'{RUNTIME}/bin/python3.12']
BUCKET='data-collection-059416028963-us-east-1-an'
os.environ.setdefault('AWS_DEFAULT_REGION','us-east-1')
ALLOW={'005','007','042','043','062','048','045','058','151','006','100','066','067','040','074','147','D05'}
def put(ssh,path,name=None):
    target=DEST+'/'+(name or path.name)
    with path.open('rb') as stream:
        remote(ssh,['tee',target+'.part'],stdin=stream,stdout=subprocess.DEVNULL,check=True)
    remote(ssh,['mv','--',target+'.part',target],check=True)
def get(ssh,name):
    target=DEST+'/'+name
    expected=remote(ssh,['sha256sum',target],capture_output=True,text=True,check=True).stdout.split()[0]
    part=OUT/(name+'.part')
    with part.open('wb') as f:remote(ssh,['cat',target],stdout=f,check=True)
    if digest(part)!=expected:raise ValueError('m7i result transfer checksum mismatch')
    part.replace(OUT/name)
def cmd(ssh,stage):
    remote(ssh,[*ENV,DEST+'/nonnews_calibration_worker.py',stage,DEST],check=True)
def setup(ssh):
    ref=ROOT/'sandbox/semiotic/profile-sample-50-2026-12-05'
    remote(ssh,['install','-d','-m','700',DEST,DEST+'/handoffs',DEST+'/originals'],check=True)
    put(ssh,ROOT/'nonnews_calibration_worker.py')
    put(ssh,ref/'selection-plan.csv')
    if NAME!=OLD_NAME:
        expanded=ROOT/'nonnews_expanded_sources.json'
        put(ssh,expanded,'expanded-sources.json')
        ALLOW.update(json.loads(expanded.read_text()))
    for directory,prefix in ((ref/'handoffs','previous'),(ROOT/'sandbox/semiotic'/OLD_NAME/'committed','fresh')):
        for p in sorted(directory.glob('*.json')):
            if p.stem in ALLOW:put(ssh,p,f'handoffs/{prefix}-{p.name}')
    cmd(ssh,'prepare')
    for n in ('frame-summary.json','original-requests.json'):get(ssh,n)
def relay(ssh):
    requests=json.loads((OUT/'original-requests.json').read_text())
    s=boto3.client('s3',config=Config(connect_timeout=6,read_timeout=18,retries={'total_max_attempts':2},max_pool_connections=12))
    read=[]
    def batches(items,width):
        for i in range(0,len(items),width):yield items[i:i+width]
    with ThreadPoolExecutor(max_workers=10) as pool,TemporaryDirectory(prefix='nonnews-original-relay-') as td:
        def fetch(t):
            h,a=t
            if not re.fullmatch('[a-f0-9]{64}',h):raise ValueError('invalid original identifier')
            u=urlsplit(a['s3_uri'])
            if u.scheme!='s3' or u.netloc!=BUCKET or not u.path.startswith('/research-data/') or '..' in u.path.split('/'):
                raise ValueError('scope exceeded')
            p=Path(td)/h
            try:
                r=s.get_object(Bucket=BUCKET,Key=u.path.lstrip('/'))
                if r['ContentLength']>10*1024*1024:
                    r['Body'].close();return h,'byte_limit',None
                stream=r['Body']
                try:
                    with p.open('wb') as f:
                        for b in stream.iter_chunks(chunk_size=1<<20):f.write(b)
                finally:stream.close()
                if p.stat().st_size!=r['ContentLength']:return h,'length_mismatch',None
                return h,'relayed',p
            except ClientError as e:return h,str(e.response['Error']['Code']),None
            except Exception as e:return h,type(e).__name__,None
        for batch in batches(list(requests.items()),50):
            files=[]
            for h,state,p in pool.map(fetch,batch):
                read.append({'sha256':h,'state':state})
                if p:files.append(p)
            if files:
                tar=Path(td)/'transfer.tar'
                # No compression or parsing on the controller. Bundle only transport bytes.
                with tarfile.open(tar,'w') as tf:
                    for p in files:tf.add(p,arcname=p.name,recursive=False)
                with tar.open('rb') as f:
                    remote(ssh,['tar','--skip-old-files','--no-same-owner','--no-same-permissions','-x','-C',DEST+'/originals','-f','-'],stdin=f,check=True)
                tar.unlink()
                for p in files:p.unlink()
            print(json.dumps({'raw_files_relayed':sum(r['state']=='relayed' for r in read),'requests_seen':len(read),'requests_total':len(requests)}),flush=True)
    log=OUT/'original-transfer-audit.json';log.write_text(json.dumps(read,indent=2)+'\n');put(ssh,log)
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('stage',choices=('setup','relay','admit','round1','round2','round3','verify'))
    a=ap.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    with worker_connection() as ssh:
        if a.stage=='setup':setup(ssh)
        elif a.stage=='relay':relay(ssh)
        else:
            put(ssh,ROOT/'nonnews_calibration_worker.py')
            cmd(ssh,a.stage)
            names=(('cohort-manifest.json','admission-summary.json','owner-review.jsonl') if a.stage=='admit' else (a.stage+'-metrics.json',))
            if a.stage=='admit':names+=('original-admission.csv',)
            if a.stage=='verify':
                names+=('graph-evidence.jsonl.gz','source-coverage.csv','test-summary.json','observation-tags.csv','tag-values-and-evidence.jsonl.gz',
                        'graph-nodes.csv','graph-edges.csv','pilot-ledger.sqlite3','review-sample.csv','calibration-diffs.csv')
            for n in names:get(ssh,n)
if __name__=='__main__':main()
