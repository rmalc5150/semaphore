import argparse
from hashlib import sha256
from pathlib import Path
import subprocess as sp
from metadata_profile_worker_controller import worker_connection,remote,RUNTIME

BASE='/home/ec2-user/semiotic-run/issuer-market-evidence-pilot-2026-12-10'
REC='/home/ec2-user/semiotic-run/eodhd-industry-recovery-2026-12-10'
DEST=BASE.replace('pilot-2026','pilot-r2-2026')
ROOT=Path.cwd()
RUN=ROOT/'sandbox/semiotic/issuer-market-evidence-pilot-r2-2026-12-10'
SRC='issuer_market_evidence_r2.py'
def hash_of(p):
    h=sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1<<20),b''):h.update(b)
    return h.hexdigest()
def put(ssh,path):
    dest=f'{DEST}/{path.name}'
    if path.stat().st_size>1<<20:
        result=remote(ssh,['bash','-c','test -f "$1" && sha256sum "$1"','bash',dest],capture_output=True,text=True)
        if not result.returncode and result.stdout.split()[0]==hash_of(path):return
    with path.open('rb') as f:remote(ssh,['tee',dest+'.part'],stdin=f,stdout=sp.DEVNULL,check=True)
    remote(ssh,['bash','-c','set -e; test "$(sha256sum "$1" | cut -d" " -f1)" = "$3"; mv -- "$1" "$2"',
        'bash',dest+'.part',dest,hash_of(path)],check=True)
def get(ssh,name):
    dest=f'{DEST}/{name}'; temp=RUN/(name+'.part')
    h=remote(ssh,['sha256sum',dest],text=True,capture_output=True,check=True).stdout.split()[0]
    with temp.open('wb') as f:remote(ssh,['cat',dest],stdout=f,check=True)
    if h!=hash_of(temp):raise ValueError('worker transfer checksum mismatch')
    temp.replace(RUN/name)
def main():
    p=argparse.ArgumentParser()
    p.add_argument('stage',choices=['plan','route','report-links','filing-plan','evaluate'])
    a=p.parse_args()
    inputs={
      'plan':('iso-mic.csv','hm-kursblatt.pdf','du-kursblatt.pdf','ha-kursblatt.pdf','venue-publication-receipts.json','r2-source-manifest.json',
        'reviewed-issuer-report-seeds.json','sem-announcements-official.html','sem-announcements-dem.html'),
      'route':('r2-lei-records.jsonl',),
      'report-links':('mauritius-page-captures.jsonl','mauritius-pages.tar.gz'),
      'filing-plan':('r2-sec-submissions.jsonl','german-home-report-seeds.json'),
      'evaluate':('r2-captures-manifest.jsonl','r2-originals.tar.gz'),
    }[a.stage]
    outs={
      'plan':('venue-identifier-matches.jsonl','new-lei-requests.json','mauritius-discovery-requests.json','r2-plan-summary.json'),
      'route':('r2-verified-identities.jsonl','r2-sec-requests.json','r2-identity-summary.json'),
      'report-links':('mauritius-report-requests.json','r2-annual-link-summary.json'),
      'filing-plan':('german-new-filing-requests.json','r2-german-route-summary.json'),
      'evaluate':('r2-document-inspection.jsonl','pilot-r2-results.csv','pilot-r2-new-evidence.csv','pilot-r2-summary.json'),
    }[a.stage]
    with worker_connection() as ssh:
        remote(ssh,['install','-d','-m','700',DEST],check=True)
        put(ssh,ROOT/SRC)
        for n in inputs:
            path=(Path('/tmp/issuer-market-evidence-r2-2026-12-10')/n) if n=='r2-originals.tar.gz' else RUN/n
            if path.exists():put(ssh,path)
            elif a.stage=='evaluate':raise FileNotFoundError(path)
        remote(ssh,['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64',f'PYTHONPATH={BASE}/pilot-deps:{RUNTIME}/packages:{BASE}:{REC}',
                    f'{RUNTIME}/bin/python3.12',f'{DEST}/{SRC}',a.stage,DEST,'--old',BASE,'--recovery',REC],check=True)
        for n in outs:get(ssh,n)
if __name__=='__main__':main()
