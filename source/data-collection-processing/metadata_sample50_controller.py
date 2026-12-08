"""Relay only selected source originals to the private EC2 sandbox and import its readouts."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import gzip
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
import tarfile
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from metadata_original_review import CONTROLLER_QUEUE, exact_committed_original_refs, update_queue
from metadata_profile_worker_controller import (BOARD, CONTROLLER_ID, REMOTE_CODE, REMOTE_ROOT, RUNTIME,
                                                 WORKER_ID, remote, worker_connection)

HERE=Path(__file__).resolve().parent
LIMIT=64*1024**2
RUN_LIMIT=2*1024**3


def add_bytes(bundle,name,raw):
    m=tarfile.TarInfo(name)
    m.size=len(raw)
    bundle.addfile(m,BytesIO(raw))


def selected_refs(doc, entry, bucket):
    refs={}
    for batch in doc['frozen']['batches']:
        for row in batch['observations']:
            if doc.get('multipass') and entry['profile']==1:
                from metadata_multipass import publisher_candidates
                candidates=publisher_candidates(row)
            else:
                candidates,_=exact_committed_original_refs(row,entry['profile'])
            for artifact in candidates:
                h=(artifact.get('sha256') or '').removeprefix('sha256:')
                u=urlsplit(artifact.get('s3_uri') or '')
                if re.fullmatch('[0-9a-f]{64}',h):
                    refs.setdefault(h,set())
                    if (u.scheme=='s3' and u.netloc==bucket and not (u.query or u.fragment)
                            and u.path.startswith('/research-data/') and '..' not in u.path.split('/')):
                        refs[h].add(u.path[1:])
    return refs


def relay(bundle, doc, bucket, s3):
    add_bytes(bundle,'input.json',json.dumps(doc,ensure_ascii=False,allow_nan=False).encode())
    stage={}
    total=0
    for digest, keys in selected_refs(doc,doc['entry'],bucket).items():
        errs=set()
        for key in sorted(keys):
            try:
                r=s3.get_object(Bucket=bucket,Key=key)
            except ClientError as exc:
                code=exc.response.get('Error',{}).get('Code')
                label=re.sub('[^A-Za-z0-9_]+','_',str(code))[:65]
                errs.add('archive_not_found' if code in {'NoSuchKey','NotFound','404'} else
                         'archive_access_denied' if code in {'AccessDenied','403'} else 'archive_read_error_'+label)
                continue
            except BotoCoreError:
                errs.add('archive_read_error')
                continue
            with r['Body'] as body:
                size=r['ContentLength']
                if size>LIMIT or total+size>RUN_LIMIT:
                    errs.add('artifact_over_64_mib' if size>LIMIT else 'source_transfer_byte_budget')
                    continue
                m=tarfile.TarInfo(digest)
                m.size=size
                bundle.addfile(m,body)
                total+=size
                stage[digest]='staged'
                break
        if digest not in stage:
            stage[digest]=('archive_not_found' if errs=={'archive_not_found'} else
                           '+'.join(sorted(errs)) if errs else 'archive_reference_outside_scope')
    add_bytes(bundle,'staging.json',json.dumps(stage).encode())
    return {'staged_bytes':total,'staging':dict(Counter(stage.values()))}


def process_source(ssh, s3, bucket, run, entry, model, model_docs, lane='', multipass=False, people=(),
                   joint_news_model=False,shared_entity_news_model=False):
    sid=entry['id']
    handoff=run/'handoffs'/f'{sid}.json'
    if not handoff.exists():
        return sid, {'collection_status':'handoff_not_completed'}, []
    doc=json.loads(handoff.read_text())
    rows=[o for b in doc['frozen']['batches'] for o in b['observations']]
    selected=doc['summary']['selected']
    if len(rows)!=selected or len({o['observation_id'] for o in rows})!=selected:
        raise ValueError(f'{sid}: invalid selected record count')
    if not selected:
        return sid, {'selected':0,'statuses':{}}, []
    output=run/'rows'/f'{sid}.jsonl.gz'
    reviews=[]
    result={}
    if not output.is_file():
        doc['entry']=entry
        if multipass:
            doc['multipass']=True
            if people:
                doc['people_registry']=people
        news_entity_model=joint_news_model or shared_entity_news_model
        if news_entity_model:
            if entry['profile']!=1:
                raise ValueError('news_entity_model_requires_me01')
            doc['joint_news_model']=joint_news_model
            doc['shared_entity_news_model']=shared_entity_news_model
        worker_dir=f'{REMOTE_ROOT}/catalogue-runs/{run.name+lane}/{sid}'
        hybrid='/home/ec2-user/semiotic-run/hybrid'
        runtime_packages=f'{REMOTE_ROOT}/ilostat-rdata-packages:{REMOTE_ROOT}/parser-packages:{RUNTIME}/packages'
        argv=['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64','OPTIMA_SANDBOX_ORIGINAL_MIB=64',
               'OMP_NUM_THREADS=1','OPENBLAS_NUM_THREADS=1','MKL_NUM_THREADS=1','TOKENIZERS_PARALLELISM=false',
               'OPTIMA_TRANSLATION_THREADS=1','OPTIMA_TRANSLATION_BEAM=1',
               'OPTIMA_LOCAL_GENERATION_TOKENS=90','OPTIMA_LOCAL_GENERATION_SECONDS=25',
              f'PYTHONPATH={hybrid}/packages:{hybrid}/nlp:{runtime_packages}',f'{RUNTIME}/bin/python3.12',
              f'{REMOTE_CODE}/metadata_sample50_worker.py','--output',worker_dir,'--assets',hybrid+'/assets']
        if model:
            argv+=['--model',model,'--model-docs',str((model_docs or selected) if news_entity_model else model_docs)]
        if news_entity_model:
            argv+=['--model-port','18086']
        command=f'test "$(cat {BOARD})" = {WORKER_ID} && cd {REMOTE_CODE} && exec '+shlex.join(argv)
        partial=output.with_name(output.name+'.partial'+lane)
        log=run/'worker-logs'/f'{sid}{lane}.log'
        with partial.open('wb') as stream, log.open('wb') as errors:
            with sp.Popen([*ssh,command],stdin=sp.PIPE,stdout=stream,stderr=errors) as child:
                try:
                    with tarfile.open(mode='w|',fileobj=child.stdin) as bundle:
                        result.update(relay(bundle,doc,bucket,s3))
                finally:
                    child.stdin.close()
                if child.wait()!=0:
                    raise RuntimeError(f'{sid}: worker process failed, see {log.name}')
        validate_ids(partial,rows)
        partial.replace(output)
    result.update(validate_ids(output,rows,reviews))
    return sid,result,reviews


def validate_ids(path,rows,reviews=None):
    want={r['observation_id'] for r in rows}
    seen=set()
    statuses=Counter()
    with gzip.open(path,'rt',encoding='utf-8') as stream:
        for line in stream:
            result=json.loads(line)
            oid=result['observation_id']
            if oid in seen or oid not in want:
                raise ValueError('unexpected or repeated worker observation')
            seen.add(oid)
            statuses[result['status']]+=1
            if reviews is not None:
                if result.get('owner_review'):
                    reviews.append(result['owner_review'])
                out=result.get('record_output') or {}
                if result['status']=='processed_partial' and out.get('artifacts') and (
                        out['artifacts'][0].get('completeness_status')=='original_attested'):
                    reviews.append(oid)
    if seen!=want:
        raise ValueError('worker returned a partial cohort')
    return {'selected':len(seen),'statuses':dict(statuses)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run',type=Path)
    p.add_argument('--workers',type=int,choices=range(1,5),default=3)
    p.add_argument('--model')
    p.add_argument('--model-docs',type=int,default=0)
    p.add_argument('--only',nargs='+',help='Resume only the listed catalogue IDs.')
    p.add_argument('--lane',default='',help='An independent remote scratch namespace for a disjoint source subset.')
    p.add_argument('--multipass',action='store_true',help='Use the source-configured news pilot where qualified.')
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--joint-news-model',action='store_true',help='Use a combined completion for ISIC, semiotics and entities.')
    mode.add_argument('--shared-entity-news-model',action='store_true',help='Extract entities in semiotics and reuse them in the ISIC pass.')
    p.add_argument('--entity-db',type=Path,help='Sandbox SQLite candidate intake for anchored model mentions.')
    p.add_argument('--people-snapshot',type=Path,help='Verified exact-profile People Registry export for author resolution.')
    a=p.parse_args()
    entity_model=a.joint_news_model or a.shared_entity_news_model
    if a.entity_db and not entity_model:
        p.error('--entity-db requires a news entity-model mode')
    if entity_model:
        from news_isic_benchmark import MODEL
        if not a.multipass or a.model not in (None,MODEL):
            p.error('the news entity-model modes require --multipass and the local Qwen3.5-4B model')
        a.model=MODEL
    if a.people_snapshot and not a.multipass:
        p.error('--people-snapshot requires --multipass')
    people=json.loads(a.people_snapshot.read_text()) if a.people_snapshot else []
    if not isinstance(people,list) or any(not isinstance(row,dict) for row in people):
        p.error('People snapshot must be a list of registry records')
    if Path(BOARD).read_text().strip()!=CONTROLLER_ID:
        p.error('run this job on the controller')
    run=a.run.resolve()
    if not re.fullmatch(r'[a-zA-Z0-9_-]+',run.name):
        p.error('invalid run directory')
    if a.lane and not re.fullmatch('[a-z0-9-]+',a.lane):
        p.error('invalid lane label')
    lane='-'+a.lane if a.lane else ''
    for folder in ('rows','worker-logs'):
        (run/folder).mkdir(exist_ok=True)
    with (run/'selection-plan.csv').open(newline='') as f:
        entries=[dict(row,profile=int(row['profile'])) for row in csv.DictReader(f)]
    if a.only:
        by_id={e['id']:e for e in entries}
        if not set(a.only)<=by_id.keys() or len(a.only)!=len(set(a.only)):
            p.error('unknown or repeated catalogue ID')
        entries=[by_id[sid] for sid in a.only]
    if entity_model and any(e['profile']!=1 for e in entries):
        p.error('the news entity-model modes only support ME-01 sources; select those catalogue IDs with --only')
    # Stationary per-source handoffs are independent. Keep short/zero-source outcomes in the plan.
    config=json.loads((HERE/'config/metadata-engine.json').read_text())
    # Role-profile STS refresh uses its own client, independent of the S3 region argument.
    os.environ.setdefault('AWS_DEFAULT_REGION',config['region'])
    s3=boto3.client('s3',region_name=config['region'],config=Config(
        connect_timeout=4,read_timeout=12,retries={'total_max_attempts':3},max_pool_connections=a.workers+2))
    queue=[]
    verified=[]
    failed=0
    # Replay newly available cohorts first. A separate pass can pick up any handoff that had not finished.
    with worker_connection() as ssh, (run/'worker-progress.jsonl').open('a',encoding='utf-8') as progress:
        with ThreadPoolExecutor(max_workers=a.workers) as pool:
            tasks={pool.submit(process_source,ssh,s3,config['bucket'],run,e,a.model,a.model_docs,lane,a.multipass,people,
                               a.joint_news_model,a.shared_entity_news_model):e['id']
                   for e in entries}
            for f in as_completed(tasks):
                sid=tasks[f]
                try:
                    _,result,reviews=f.result()
                    queue.extend(item for item in reviews if isinstance(item,dict))
                    verified.extend(item for item in reviews if isinstance(item,str))
                except Exception as exc:
                    failed+=1
                    result={'worker_status':'failed','reason':type(exc).__name__}
                row={'catalog_id':sid,**result}
                print(json.dumps(row),file=progress,flush=True)
                if result.get('selected',0) or result.get('worker_status'):
                    print(json.dumps(row),flush=True)
                if len(queue)+len(verified)>=30:
                    update_queue(CONTROLLER_QUEUE,queue,verified=verified)
                    queue.clear()
                    verified.clear()
        if queue or verified:
            print(json.dumps({'controller_owner_queue':update_queue(CONTROLLER_QUEUE,queue,verified=verified)}),flush=True)
    if entity_model:
        from news_entity_intake import candidates_from_files, save_candidates
        entity_db=a.entity_db or run/'entity-mention-intake.sqlite3'
        files=[path for e in entries if (path:=run/'rows'/f"{e['id']}.jsonl.gz").is_file()]
        stats=save_candidates(entity_db,candidates_from_files(files))
        print(json.dumps({'sandbox_entity_intake':str(entity_db),'entity_intake_counts':stats}),flush=True)
    return int(failed>0)


if __name__=='__main__':
    raise SystemExit(main())
