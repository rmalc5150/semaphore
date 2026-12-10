import argparse
from hashlib import sha256
from pathlib import Path
import subprocess as sp
from metadata_profile_worker_controller import worker_connection,remote,RUNTIME

ROOT=Path.cwd()
BASE=ROOT/'sandbox/semiotic/eodhd-rds-import-2026-12-10'
RUN=ROOT/'sandbox/semiotic/eodhd-industry-recovery-2026-12-10'
DEST='/home/ec2-user/semiotic-run/eodhd-industry-recovery-2026-12-10'
TAX='semiotic-isic-rev5.csv'
CROSS='eodhd-isic-rev5-crosswalk-v1.txt'
SCRIPT='eodhd_recovery_worker.py'
BASE_FILES=('issuer-review.csv','issuer-industry-review-needed.csv','issuer-plan.jsonl.gz','snapshot.jsonl.gz')
def digest(p):
    sha=sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1<<20),b''):sha.update(b)
    return sha.hexdigest()
def upload(ssh,f,name):
    path=f'{DEST}/{name}'
    with f.open('rb') as stream:
        remote(ssh,['tee',path+'.partial'],stdin=stream,stdout=sp.DEVNULL,check=True)
    remote(ssh,['bash','-c','set -e; test "$(sha256sum "$1" | cut -d" " -f1)" = "$3"; mv -- "$1" "$2"',
                'bash',path+'.partial',path,digest(f)],check=True)
def download(ssh,name):
    path=f'{DEST}/{name}';tmp=RUN/(name+'.partial')
    h=remote(ssh,['sha256sum',path],capture_output=True,text=True,check=True).stdout.split()[0]
    with tmp.open('wb') as f:remote(ssh,['cat',path],stdout=f,check=True)
    if digest(tmp)!=h:raise ValueError('worker output checksum mismatch')
    tmp.replace(RUN/name)
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',choices=['index','registry','bulk','document-requests','document-extraction','expanded-requests','expanded-extraction','cpu','reports'])
    ap.add_argument('--model-limit',type=int,default=60)
    a=ap.parse_args()
    with worker_connection() as ssh:
        remote(ssh,['install','-d','-m','700',DEST],check=True)
        upload(ssh,ROOT/SCRIPT,SCRIPT)
        if a.mode=='index':
            upload(ssh,ROOT/'eodhd_company_rds_import.py','eodhd_company_rds_import.py')
            for n in (TAX,CROSS):upload(ssh,ROOT/'config'/n,n)
            for n in BASE_FILES:upload(ssh,BASE/n,n)
            for n in ('gleif-isin-lei.zip','sec-tickers.json'):upload(ssh,RUN/n,n)
        if a.mode=='registry':upload(ssh,RUN/'gleif-records.jsonl','gleif-records.jsonl')
        if a.mode=='bulk':
            for n in ('primary-profiles.jsonl','sec-submissions.jsonl','uk-company-register.jsonl'):upload(ssh,RUN/n,n)
        if a.mode=='document-requests':upload(ssh,BASE/'company_profiles.parquet','company_profiles.parquet')
        if a.mode=='expanded-extraction':upload(ssh,RUN/'expanded-document-captures.jsonl','expanded-document-captures.jsonl')
        if a.mode=='document-extraction':upload(ssh,RUN/'official-document-captures.jsonl','official-document-captures.jsonl')
        if a.mode=='cpu':
            if (RUN/'official-documents.jsonl').exists():upload(ssh,RUN/'official-documents.jsonl','official-documents.jsonl')
            upload(ssh,ROOT/'start_news_isic_model.sh','start_news_isic_model.sh')
            remote(ssh,['bash',f'{DEST}/start_news_isic_model.sh'],check=True)
        py=['python3'] if a.mode not in {'document-requests','expanded-requests'} else ['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64',f'PYTHONPATH={RUNTIME}/packages',f'{RUNTIME}/bin/python3.12']
        remote(ssh,[*py,f'{DEST}/{SCRIPT}',a.mode,DEST,'--taxonomy',f'{DEST}/{TAX}',
                    '--crosswalk',f'{DEST}/{CROSS}','--model-limit',str(a.model_limit)],check=True)
        outputs={
           'index':('bulk-requests.json','identity-index.jsonl','identity-summary.json'),
           'registry':('national-requests.json',),
           'bulk':('bulk-industry-candidates.jsonl','bulk-remaining.jsonl','bulk-summary.json','bulk-evidence-log.jsonl'),
           'document-requests':('official-document-requests.json','document-request-summary.json'),
           'document-extraction':('official-documents.jsonl','official-documents-summary.json'),
           'expanded-requests':('expanded-document-requests.json','expanded-document-request-summary.json'),
           'expanded-extraction':('expanded-official-documents.jsonl','expanded-official-documents-summary.json'),
           'cpu':('cpu-summary.json','cpu-industry-candidates.jsonl','cpu-dispositions.jsonl','cpu-evidence-review.jsonl','cpu-document-requests.json'),
           'reports':('industry-recovery.csv','industry-recovery-unresolved.csv','issuer-identity-exceptions.csv','quality-review-sample.csv','industry-recovery-summary.json'),
        }[a.mode]
        for n in outputs:download(ssh,n)
if __name__=='__main__':main()
