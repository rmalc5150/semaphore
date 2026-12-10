"""Read-only bounded extraction of a seeded sample from committed metadata and originals."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit

from botocore.config import Config
from pymysql.err import OperationalError
from botocore.exceptions import BotoCoreError, ClientError
from metadata_engine.runtime_db import Database
from metadata_profile_native import MAX_BYTES
from metadata_profile_sample_audit import ROOT, digest_record
from semiotic_batch import read_parquet
from semiotic_pilot import verified_receipt
from semiotic_raw_text import ArchivedEvidenceReader
from semiotic_sandbox import encoded, sha

SEED = 'optima-metadata-sampling-2026-12-01'
MAX_JOBS_SCANNED = 36
POOL_ROWS = 34
CANDIDATE_RECEIPTS = 120
SOURCE_SECONDS = 95


def candidate_jobs(db, source, limit, indexed_frame=False):
    # Scope the expensive scan before joining if the latest-publication seek
    # reaches its SQL execution budget.
    with db.tx() as cur:
        if indexed_frame:
            cur.execute("""SELECT /*+ MAX_EXECUTION_TIME(10000) */
              j.job_id,j.output_rows,r.s3_uri AS receipt_uri,r.manifest_sha256
              FROM (SELECT job_id,output_rows FROM engine_jobs FORCE INDEX(source_publication_order)
                    WHERE source_key=%s AND state='accepted' AND output_rows>0 LIMIT %s) j
              JOIN publication_releases r ON r.release_id=UNHEX(SUBSTRING(j.job_id,1,32))
              WHERE r.status='published' AND r.release_kind='labelled'""",(source,limit))
        else:
            cur.execute("""SELECT /*+ MAX_EXECUTION_TIME(10000) */
              j.job_id,j.output_rows,r.s3_uri AS receipt_uri,r.manifest_sha256
              FROM engine_jobs j FORCE INDEX(source_publication_order)
              JOIN publication_releases r ON r.release_id=UNHEX(SUBSTRING(j.job_id,1,32))
              WHERE j.source_key=%s AND j.state='accepted' AND j.output_rows>0
              AND r.status='published' AND r.release_kind='labelled'
              ORDER BY j.finished_at DESC,j.job_id DESC LIMIT %s""",(source,limit))
        return cur.fetchall()


USPTO_DATASETS = {'040': {'patent_records', 'patent_assignment_records'},
                  '063': {'patent_office_actions'}, '064': {'patent_petition_decisions'}}


def fetch_source(entry, config, db, glue, s3, archive, seed, take, indexed_frame=False, *,
                 candidate_limit=CANDIDATE_RECEIPTS, job_limit=None):
    source = entry['key']
    id_ = entry['id']
    summary = {'catalog_id':id_, 'source_key':source, 'profile':entry['profile'],
               'job_candidates':0,'jobs_loaded':0,'distinct_candidates':0,'selected':0,
               'selected_with_verified_original':0,'reasons':{}}
    def flag(reason):
        flags = summary['reasons']
        flags[reason] = flags.get(reason,0)+1
    datasets = USPTO_DATASETS.get(id_) if source=='uspto_odp' else None
    if str(entry['shared_key'])=='True' and not datasets:
        flag('shared_key_requires_catalogue_dataset_binding')
        return [], [], summary
    summary['frame']='bounded_index' if indexed_frame else 'latest_published'
    try:
        try:
            jobs = candidate_jobs(db, source, candidate_limit,indexed_frame)
        except OperationalError:
            if indexed_frame:
                raise
            summary['frame']='bounded_index'
            jobs = candidate_jobs(db, source, candidate_limit,True)
    except Exception as err:
        flag('job_ledger_'+type(err).__name__)
        return [], [], summary
    summary['job_candidates']=len(jobs)
    if not jobs:
        flag('no_published_job_receipts')
        return [], [], summary
    jobs = sorted(jobs,key=lambda job:digest_record(seed, id_, job['job_id']))
    pool, refs = {}, {}
    started = monotonic()
    max_jobs = job_limit or (MAX_JOBS_SCANNED if take <= 40 else min(candidate_limit, max(72,take*2)))
    for job in jobs[:max_jobs]:
        if monotonic()-started>SOURCE_SECONDS:
            flag('source_collection_time_budget')
            break
        try:
            receipt = verified_receipt(s3,config,job)
            snapshot, files = read_parquet(glue,s3,[job['job_id']],config['bucket'],config['prefix'])
            row_file,=files
            if (len(snapshot['observations'])!=receipt['rows'] or
                    receipt['output_uri']!=f"s3://{config['bucket']}/{row_file['key']}"):
                raise ValueError('publication file differs from verified receipt')
            good = []
            for row in snapshot['observations']:
                if row['source_key']!=source:
                    raise ValueError('mixed source publication job')
                if (row.get('quality_status')!='accepted' or not isinstance(row.get('source_record_id'),str)
                        or datasets and row['dataset'] not in datasets):
                    continue
                good.append(row)
            for row in good:
                key=(row['dataset'],row['source_record_id'])
                pool.setdefault(key,(row,job['job_id']))
            refs[job['job_id']]={**row_file,'publication_receipt_uri':job['receipt_uri'],
                                  'receipt_sha256':job['manifest_sha256']}
            summary['jobs_loaded']+=1
            if len(pool)>=max(POOL_ROWS,take):
                break
        except (ValueError,KeyError,TypeError,ClientError,BotoCoreError) as err:
            if isinstance(err,ClientError):
                flag('publication_'+err.response.get('Error',{}).get('Code','ClientError'))
            else:
                flag('publication_'+type(err).__name__)
    summary['distinct_candidates']=len(pool)
    picked=sorted(pool,key=lambda item:digest_record(seed,id_,'/'.join(item)))[:take]
    summary['selected']=len(picked)
    reader = ArchivedEvidenceReader(s3,config['bucket'],max_artifact_bytes=MAX_BYTES,
                                    max_run_bytes=24*1024*1024) if archive is not None else None
    output = {}
    used = set()
    for key in picked:
        row,jid=pool[key]
        ok=False
        used.add(jid)
        output.setdefault(jid,[]).append(row)
        if reader is None:
            continue
        for art in row.get('raw_artifacts',[]):
            if art.get('origin')!='first_party_source' or art.get('representation'):
                continue
            value = art['sha256'].removeprefix('sha256:')
            if not re.fullmatch(r'[a-f0-9]{64}',value):
                flag('invalid_artifact_hash')
                continue
            dst = archive/value
            try:
                if dst.is_file():
                    ok=True
                    continue
                if art.get('bytes',0)>MAX_BYTES:
                    flag('original_exceeds_runner_byte_budget')
                    continue
                body=reader.fetch(art)
                if body is None:
                    flag('original_exceeds_runner_byte_budget')
                    continue
                try:
                    with dst.open('xb') as dest:
                        dest.write(body)
                except FileExistsError:
                    pass
                ok=True
            except (ValueError,RuntimeError,KeyError,TypeError,ClientError,BotoCoreError,OSError) as err:
                flag('original_'+type(err).__name__)
        summary['selected_with_verified_original']+=int(ok)
    batches=[dict(environment='sandbox',jobs=[jid],observations=rows,observations_sha256=sha(encoded(rows)))
             for jid,rows in sorted(output.items())]
    return batches,[refs[j] for j in sorted(used)],summary


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('--plan',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--only-profiles',nargs='+',type=int)
    p.add_argument('--take',default=20,type=int)
    p.add_argument('--workers',default=6,type=int)
    p.add_argument('--indexed-frame',action='store_true')
    p.add_argument('--ledger-only',action='store_true',help='Write independent verified handoffs as each source finishes, without staging originals on the controller.')
    p.add_argument('--seed',default=SEED)
    p.add_argument('--candidate-limit',type=int,choices=range(50,241),default=CANDIDATE_RECEIPTS,metavar='50..240')
    p.add_argument('--job-scan-limit',type=int,choices=range(1,181),metavar='1..180')
    args=p.parse_args()
    if not(20<=args.take<=50 and 1<=args.workers<=6):
        p.error('bounded run requires 20–50 requested observations and 1–6 workers')
    with args.plan.open(newline='') as f:
        entries=[r for r in csv.DictReader(f) if r['key'] and
                 (not args.only_profiles or int(r['profile']) in args.only_profiles)]
    args.output.mkdir(parents=True,exist_ok=False)
    archive=None if args.ledger_only else args.output/'archive'
    if archive is not None:
        archive.mkdir()
    config=json.loads((ROOT/'config/metadata-engine.json').read_text())
    db=Database(config)
    clients=Config(connect_timeout=4,read_timeout=10,retries={'total_max_attempts':2},
                   max_pool_connections=args.workers+2)
    glue=db.session.client('glue',config=clients)
    s3=db.session.client('s3',config=clients)
    all_batch,all_refs,summaries=[],[],[]
    def stage(e):
        result=fetch_source(e,config,db,glue,s3,archive,args.seed,args.take,args.indexed_frame,
                            candidate_limit=args.candidate_limit,job_limit=args.job_scan_limit)
        if args.ledger_only:
            batches,refs,summary=result
            path=args.output/(e['id']+'.json')
            pending=path.with_suffix('.tmp')
            pending.write_bytes(encoded({'seed':args.seed,'summary':summary,
                                         'frozen':{'batches':batches,'files':refs}})+b'\n')
            pending.replace(path)
        print(json.dumps(result[2]),flush=True)
        return result
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for b,r,s in ex.map(stage,entries):
            if not args.ledger_only:
                all_batch.extend(b)
                all_refs.extend(r)
            summaries.append(s)
    result={'environment':'sandbox','seed':args.seed,'candidate_receipts_per_source':args.candidate_limit,
            'max_jobs_read_per_source':args.job_scan_limit or (MAX_JOBS_SCANNED if args.take<=40 else min(args.candidate_limit,max(72,args.take*2))),
            'candidate_record_stop_at':max(POOL_ROWS,args.take),
            'source_sampling':'seeded job order over each recorded bounded frame, then seeded distinct record draw',
            'summary':summaries,'frozen':{'batches':all_batch,'files':all_refs}}
    if not args.ledger_only:
        (args.output/'handoff.json').write_bytes(encoded(result)+b'\n')
    (args.output/'collection-coverage.json').write_text(json.dumps(summaries,indent=2)+'\n')


if __name__=='__main__':
    main()
