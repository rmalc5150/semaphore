import argparse
from hashlib import sha256
from pathlib import Path
import subprocess as sp
from metadata_profile_worker_controller import worker_connection, remote

a=argparse.ArgumentParser()
a.add_argument('run',type=Path)
args=a.parse_args()
root=Path.cwd()
dest='/home/ec2-user/semiotic-run/eodhd-rds-import-2026-12-10'
files=[root/'eodhd_company_rds_import.py',root/'config/semiotic-isic-rev5.csv',
       root/'config/eodhd-isic-rev5-crosswalk-v1.txt',args.run/'snapshot.jsonl.gz']
with worker_connection() as ssh:
    remote(ssh,['install','-d','-m','700',dest],check=True)
    for f in files:
        target=f'{dest}/{f.name}'
        h=sha256(f.read_bytes()).hexdigest()
        with f.open('rb') as handle:
            remote(ssh,['tee',target+'.partial'],stdin=handle,stdout=sp.DEVNULL,check=True)
        remote(ssh,['bash','-c','set -e; test "$(sha256sum "$1" | cut -d" " -f1)" = "$3"; mv -- "$1" "$2"',
                    'bash',target+'.partial',target,h],check=True)
    remote(ssh,['python3',f'{dest}/eodhd_company_rds_import.py','plan',dest,'--taxonomy',f'{dest}/semiotic-isic-rev5.csv',
                '--crosswalk',f'{dest}/eodhd-isic-rev5-crosswalk-v1.txt'],check=True)
    for name in ('worker-summary.json','worker-review.json','issuer-plan.jsonl.gz'):
        final=args.run/name; temp=final.with_suffix(final.suffix+'.partial')
        result=remote(ssh,['sha256sum',f'{dest}/{name}'],check=True,capture_output=True,text=True)
        with temp.open('wb') as out:
            remote(ssh,['cat',f'{dest}/{name}'],stdout=out,check=True)
        if sha256(temp.read_bytes()).hexdigest()!=result.stdout.split()[0]:
            raise ValueError('worker checksum mismatch for '+name)
        temp.replace(final)
