"""Checkpoint only specified in-flight sandbox source tasks before resuming remaining IDs."""
import argparse
import csv
import gzip
import json
from pathlib import Path
import re
from tempfile import TemporaryFile

from metadata_original_review import CONTROLLER_QUEUE, update_queue
from metadata_profile_worker_controller import REMOTE_CODE, REMOTE_ROOT, RUNTIME, remote, worker_connection
from semiotic_sandbox import encoded,sha

CHECKPOINT = r"""
import gzip,json,os,signal,sys
from pathlib import Path

source=Path(sys.argv[1])
script=sys.argv[2]
pid_list=[]
for proc in Path('/proc').glob('[0-9]*/cmdline'):
    try:
        args=proc.read_bytes().decode().split('\0')
    except (OSError,UnicodeError):
        continue
    if len(args)>3 and args[1:4]==[script,'--output',str(source)]:
        pid_list.append((int(proc.parent.name),args))
if len(pid_list)!=1 or (source/'rows.jsonl.gz').is_file():
    print(json.dumps({'stopped':False,'rows':[]}))
    raise SystemExit(0)
rows=[]
path=source/'rows.partial.gz'
if path.is_file():
    try:
        with gzip.open(path,'rt',encoding='utf-8') as stream:
            for line in stream:
                rows.append(json.loads(line))
    except (EOFError,UnicodeError,json.JSONDecodeError):
        pass
pid,args=pid_list[0]
check=Path(f'/proc/{pid}/cmdline')
try:
    if check.read_bytes().decode().split('\0')!=args:
        raise ProcessLookupError()
    os.kill(pid,signal.SIGTERM)
except ProcessLookupError:
    print(json.dumps({'stopped':False,'rows':[]}))
else:
    print(json.dumps({'stopped':True,'rows':rows},ensure_ascii=False))
"""


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run',type=Path)
    p.add_argument('tasks',nargs='+',help='RUN_NAME:SOURCE_ID')
    p.add_argument('--label',default='')
    a=p.parse_args()
    if a.label and not re.fullmatch('[a-z0-9-]+',a.label):
        p.error('invalid checkpoint label')
    suffix='-'+a.label if a.label else ''
    saved=a.run/('checkpoint'+suffix)
    resumed=a.run/('sample50-resumed'+suffix)
    (saved/'rows').mkdir(parents=True,exist_ok=True)
    (resumed/'handoffs').mkdir(parents=True,exist_ok=False)
    records={}
    reviews=[]
    plan=[]
    with (a.run/'selection-plan.csv').open() as f:
        catalogue={e['id']:e for e in csv.DictReader(f)}
    with worker_connection() as ssh:
        for task in a.tasks:
            run,_,sid=task.partition(':')
            if not re.fullmatch('[a-zA-Z0-9_-]+',run) or sid not in catalogue:
                p.error('invalid task key')
            location=f'{REMOTE_ROOT}/catalogue-runs/{run}/{sid}'
            with TemporaryFile() as f:
                remote(ssh,['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64',f'{RUNTIME}/bin/python3.12',
                            '-c',CHECKPOINT,location,REMOTE_CODE+'/metadata_sample50_worker.py'],stdout=f,check=True)
                f.seek(0)
                result=json.load(f)
            if not result['stopped']:
                continue
            folder=a.run if run==a.run.name else a.run/run
            h=json.loads((folder/'handoffs'/f'{sid}.json').read_text())
            picked={r['observation_id'] for b in h['frozen']['batches'] for r in b['observations']}
            good={r['observation_id']:r for r in result['rows']}
            if not good.keys() <= picked or len(good)!=len(result['rows']):
                raise ValueError('checkpoint identities do not match')
            with gzip.open(saved/'rows'/f'{sid}.jsonl.gz','wt',encoding='utf-8') as f:
                for row in good.values():
                    print(json.dumps(row,ensure_ascii=False),file=f)
                    if row.get('owner_review'):
                        reviews.append(row['owner_review'])
            batches=[]
            keep_jobs=set()
            for b in h['frozen']['batches']:
                todo=[r for r in b['observations'] if r['observation_id'] not in good or
                      good[r['observation_id']]['status']=='failed']
                if todo:
                    keep_jobs.update(b['jobs'])
                    batches.append(dict(b,observations=todo,observations_sha256=sha(encoded(todo))))
            count=sum(len(b['observations']) for b in batches)
            if count:
                h['frozen']['batches']=batches
                h['frozen']['files']=[r for r in h['frozen']['files'] if r['job_id'] in keep_jobs]
                h['summary']['selected']=count
                (resumed/'handoffs'/f'{sid}.json').write_bytes(encoded(h)+b'\n')
                plan.append(catalogue[sid])
            records[sid]={'retained':len(good),'to_resume':count,'original_run':run}
    if reviews:
        update_queue(CONTROLLER_QUEUE,reviews)
    (resumed/'checkpoint-manifest.json').write_text(json.dumps(records,indent=2)+'\n')
    with (resumed/'selection-plan.csv').open('w',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=list(next(iter(catalogue.values()))))
        wr.writeheader()
        wr.writerows(plan)
    print(json.dumps(records))


if __name__=='__main__':
    main()
