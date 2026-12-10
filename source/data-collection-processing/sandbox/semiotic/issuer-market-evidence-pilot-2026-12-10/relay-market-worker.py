import argparse
from pathlib import Path
from hashlib import sha256
import subprocess as sp
from metadata_profile_worker_controller import worker_connection,remote,RUNTIME
BASE='/home/ec2-user/semiotic-run/eodhd-rds-import-2026-12-10'
RECOVERY='/home/ec2-user/semiotic-run/eodhd-industry-recovery-2026-12-10'
DEST='/home/ec2-user/semiotic-run/issuer-market-evidence-pilot-2026-12-10'
ROOT=Path.cwd()
RUN=ROOT/'sandbox/semiotic/issuer-market-evidence-pilot-2026-12-10'
SCRIPT='issuer_market_evidence_pilot.py'
def sha(p):
    h=sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1<<20),b''):h.update(b)
    return h.hexdigest()
def put(ssh,p):
    name=f'{DEST}/{p.name}'
    if p.stat().st_size>20*1024*1024:
        present=remote(ssh,['bash','-c','test -f "$1" && sha256sum "$1"','bash',name],capture_output=True,text=True)
        if not present.returncode and present.stdout.split()[0]==sha(p):return
    with p.open('rb') as f:remote(ssh,['tee',name+'.partial'],stdin=f,stdout=sp.DEVNULL,check=True)
    remote(ssh,['bash','-c','set -e; test "$(sha256sum "$1" | cut -d" " -f1)" = "$3"; mv -- "$1" "$2"',
                'bash',name+'.partial',name,sha(p)],check=True)
def take(ssh,name):
    n=f'{DEST}/{name}'; f=RUN/(name+'.partial')
    h=remote(ssh,['sha256sum',n],capture_output=True,text=True,check=True).stdout.split()[0]
    with f.open('wb') as stream:remote(ssh,['cat',n],stdout=stream,check=True)
    if sha(f)!=h:raise ValueError('worker transfer checksum mismatch')
    f.replace(RUN/name)
def main():
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['selection','join','route','filing-plan','evidence','finish'])
    a=p.parse_args()
    inputs={
      'selection':(),
      'join':('frankfurt-instruments.gz','xetra-instruments','sem-official.html','sem-dem.html',
              'sem-quotes-official.html','sem-quotes-dem.html','authoritative-snapshot-receipts.json',
              'FULINS_E_20261205_01of02.zip','FULINS_E_20261205_02of02.zip'),
      'route':('pilot-gleif-records.jsonl',),
      'filing-plan':('sec-issuer-submissions.jsonl',),
      'evidence':('captures-manifest.jsonl','captured-originals.tar.gz','fonttools-runtime.tar.gz'),
      'finish':(),
    }[a.mode]
    outputs={
      'selection':('cohort.jsonl',),
      'join':('identity-plan.jsonl','identity-requests.json','identity-summary.json'),
      'route':('route-plan.jsonl','document-requests.json','route-summary.json'),
      'filing-plan':('validated-filing-requests.json','filing-plan-summary.json'),
      'evidence':('pilot-evidence-detail.jsonl','pilot-evidence-summary.json'),
      'finish':('pilot-results.csv','pilot-review.csv','pilot-summary.json')
    }[a.mode]
    with worker_connection() as ssh:
        remote(ssh,['install','-d','-m','700',DEST],check=True)
        put(ssh,ROOT/SCRIPT)
        for n in inputs:put(ssh,RUN/n)
        if a.mode=='evidence':
            remote(ssh,['install','-d','-m','700',f'{DEST}/pilot-deps'],check=True)
            remote(ssh,['tar','-xzf',f'{DEST}/fonttools-runtime.tar.gz','-C',f'{DEST}/pilot-deps'],check=True)
        remote(ssh,['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64',f'PYTHONPATH={DEST}/pilot-deps:{RUNTIME}/packages:{RECOVERY}',
                    f'{RUNTIME}/bin/python3.12',f'{DEST}/{SCRIPT}',a.mode,DEST,
                    '--base',BASE,'--recovery',RECOVERY,'--taxonomy',f'{RECOVERY}/semiotic-isic-rev5.csv'],check=True)
        for n in outputs:take(ssh,n)
if __name__=='__main__':main()
