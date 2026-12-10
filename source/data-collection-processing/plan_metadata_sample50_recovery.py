"""Stage only additional or recoverable records from the frozen 50-per-source run."""
import argparse
from collections import Counter
import csv
import gzip
import json
from pathlib import Path

from metadata_original_review import exact_committed_original_refs
from semiotic_sandbox import encoded, sha

RECOVER_PROOF={'full_original_identity_not_reviewed','missing_or_ambiguous_bound_original'}
NATIVE_ROUTE_FIX={'hkex_prices','brazil_anm_mineral_yearbook','market_source_204'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('primary',type=Path)
    p.add_argument('recovery',type=Path)
    p.add_argument('--supplement',type=Path)
    p.add_argument('--prior',action='append',type=Path,default=[])
    p.add_argument('--include-unfinished',action='store_true')
    a=p.parse_args()
    with (a.primary/'selection-plan.csv').open() as f:
        entries=list(csv.DictReader(f))
    chosen=[]
    counts=Counter()
    (a.recovery/'handoffs').mkdir(parents=True,exist_ok=False)
    for e in entries:
        sid=e['id']
        initial=json.loads((a.primary/'handoffs'/f'{sid}.json').read_text())
        source_batches=[initial['frozen']]
        supplement=a.supplement/f'{sid}.json' if a.supplement else None
        if supplement and supplement.is_file():
            additional=json.loads(supplement.read_text())
            source_batches.append(additional['frozen'])
        old={(o['dataset'],o['source_record_id']) for b in initial['frozen']['batches'] for o in b['observations']}
        attempted=set()
        outcomes={}
        for directory in [a.primary,*a.prior]:
            path=directory/'rows'/f'{sid}.jsonl.gz'
            if path.is_file():
                with gzip.open(path,'rt') as f:
                    for r in map(json.loads,f):
                        outcomes[r['observation_id']]=(r['status'],r.get('reason'),r.get('staging_notes',[]))
            if directory!=a.primary:
                planned=directory/'handoffs'/f'{sid}.json'
                if planned.is_file():
                    for b in json.loads(planned.read_text())['frozen']['batches']:
                        for o in b['observations']:
                            attempted.add(o['observation_id'])
                            old.add((o['dataset'],o['source_record_id']))
        left=50-len(old)
        by_job={}
        refs={}
        for i,frame in enumerate(source_batches):
            refs.update({r['job_id']:r for r in frame['files']})
            for b in frame['batches']:
                job,=b['jobs']
                for obs in b['observations']:
                    oid=obs['observation_id']
                    if i==0:
                        if oid not in outcomes and not a.include_unfinished:
                            continue
                        status,reason,stage=outcomes.get(oid,('not_run','worker_output_missing',[]))
                        _,exact=exact_committed_original_refs(obs,int(e['profile']))
                        needed=((reason in RECOVER_PROOF and exact) or (status=='not_run' and any(
                                'archive_read_error' in note for note in stage)) or
                                (status=='blocked' and exact and (int(e['profile'])==9 or e['key'] in NATIVE_ROUTE_FIX)
                                 and reason=='unsupported_format') or
                                (a.include_unfinished and oid not in outcomes))
                        if not needed or oid in attempted:
                            continue
                        counts['replay_original']+=1
                    else:
                        key=(obs['dataset'],obs['source_record_id'])
                        if not left or key in old:
                            continue
                        left-=1
                        old.add(key)
                        counts['additional_committed_sample']+=1
                    by_job.setdefault(job,[]).append(obs)
        if by_job:
            chosen.append(e)
            batches=[dict(environment='sandbox',jobs=[job],observations=items,observations_sha256=sha(encoded(items)))
                     for job,items in by_job.items()]
            summary={**initial['summary'],'selected':sum(len(items) for items in by_job.values())}
            doc={'summary':summary,'frozen':{'batches':batches,'files':[refs[job] for job in by_job]}}
            (a.recovery/'handoffs'/f'{sid}.json').write_bytes(encoded(doc)+b'\n')
    with (a.recovery/'selection-plan.csv').open('w',newline='') as f:
        wr=csv.DictWriter(f,fieldnames=list(entries[0]))
        wr.writeheader()
        wr.writerows(chosen)
    print(json.dumps(dict(sources=len(chosen),**counts)))


if __name__=='__main__':
    main()
