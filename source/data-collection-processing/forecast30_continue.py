"""Continue committed fresh batches until the run reaches its target or usable inventory is exhausted."""
import csv,fcntl,json,os,sys,subprocess,time
from collections import Counter
from pathlib import Path
from forecast30_controller import OUT,ROOT
TARGET=30000
MIN_SOURCES=200
STRETCH_SOURCES=220
def stop_reason(n,sources,remaining):
    if n>=TARGET and len(sources)>=STRETCH_SOURCES:return 'volume_and_stretch_source_target_met'
    if n>=TARGET and not remaining-sources:
        return ('volume_and_minimum_source_target_met' if len(sources)>=MIN_SOURCES else
                'direct_source_routes_exhausted_before_source_target')
    if not remaining:return 'direct_inventory_exhausted_before_targets'
    return None

def status(reason):
    batches=[json.loads(p.read_text()) for p in sorted((OUT/'publication').glob('fresh-*-committed.json'))]
    n=sum(v['observations'] for v in batches)
    breadth=OUT/'all-source-cohort-inventory.json'
    src=Counter();catalog=Counter()
    for b in batches:
        src.update(b['sources']);catalog.update(b.get('catalogue_counts',{}))
    doc={'status':reason,'target':TARGET,'fresh_committed_observations':n,
        'fresh_batches':len(batches),'fresh_sources':len({s for b in batches for s in b['sources']}),
        'fresh_free_text_records':sum(x.get('records_with_free_text_pass',0) for x in batches),
        'fresh_assertions_committed':sum(x['assertions'] for x in batches),'launches_are_sequential':True,
        'canary_replay_not_counted':True}
    doc.update(minimum_distinct_sources=MIN_SOURCES,stretch_distinct_sources=STRETCH_SOURCES,
        observation_target_met=n>=TARGET,source_target_met=len(src)>=MIN_SOURCES,
        source_stretch_target_met=len(src)>=STRETCH_SOURCES)
    if breadth.is_file():
        b=json.loads(breadth.read_text());rows=b['coverage']
        attempted_catalog_ids=Counter()
        for p in (OUT/'source-batches').glob('*.json'):
            if not (OUT/(p.stem+'-admission.json')).exists():continue
            for r in json.loads(p.read_text()):
                if r.get('coverage_sweep'):
                    attempted_catalog_ids.update(r.get('catalogs',[r['catalog']]))
        alternate=OUT/'bridge-admission-audit.json'
        bridge=Counter()
        if alternate.is_file():
            for r in json.loads(alternate.read_bytes()):bridge[r['catalogue_id']]+=1
        by_key=Counter(r['source_key'] for r in rows)
        audit=[]
        for r in rows:
            cid,key=r['catalog_id'],r['source_key']
            committed=src[key] if by_key[key]==1 else catalog[cid]
            state='processed_and_committed' if committed else ('attempted_no_admitted_record' if attempted_catalog_ids[cid] or bridge[cid] else r['status'])
            audit.append({**r,'fresh_committed':committed,'trace_state':state,'sweep_receipts_attempted':attempted_catalog_ids[cid],
                          'alternate_route_attempts':bridge[cid]})
        with (OUT/'source-coverage-live.part').open('w',newline='',encoding='utf-8-sig') as f:
            w=csv.DictWriter(f,fieldnames=list(audit[0]));w.writeheader();w.writerows(audit)
        (OUT/'source-coverage-live.part').replace(OUT/'source-coverage-live.csv')
        doc.update(catalogue_rows=len(audit),catalogue_rows_committed=sum(x['fresh_committed']>0 for x in audit),
            coverage_states=dict(Counter(x['trace_state'] for x in audit)))
    p=OUT/'run-status.json';tmp=p.with_suffix('.part');tmp.write_text(json.dumps(doc,indent=2)+'\n');tmp.replace(p)
    print(json.dumps(doc),flush=True)
    return n,set(src)
def batches():
    broad=OUT/'all-source-cohort-inventory.json'
    inv=json.loads((broad if broad.is_file() else OUT/'committed-job-inventory.json').read_text())
    for k in range(int(sys.argv[1]) if len(sys.argv)>1 else 1,101):
        n,sources=status('running')
        batch=f'fresh-{k:03d}'
        if (OUT/'publication'/(batch+'-committed.json')).exists():continue
        seen={r['job_id'] for p in (OUT/'source-batches').glob('*.json') if p.stem!=batch for r in json.loads(p.read_text())}
        available={r['source'] for r in inv['jobs'] if r['job_id'] not in seen}
        if stop:=stop_reason(n,sources,available):
            status(stop);return
        options=['--uncovered'] if broad.is_file() and n>=TARGET else []
        p=subprocess.run([sys.executable,str(ROOT/'forecast30_controller.py'),'fresh',batch,'90' if broad.is_file() else '22',*options],cwd=ROOT)
        if p.returncode:
            if p.returncode==75:status('held_at_batch_boundary');return
            status('stopped_at_batch_failure');raise SystemExit(p.returncode)
    status('iteration_bound')

def main():
    with (OUT/'controller.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if len(sys.argv)>2:
            p=OUT/'publication'/(sys.argv[2]+'-committed.json')
            # Do not run two m7i extraction batches concurrently or let one
            # use another batch's intake manifests. This is one active job,
            # not a scheduled future automation.
            for i in range(120):
                if p.is_file():break
                time.sleep(5)
            else:status('waiting_for_predecessor_failed');return
        batches()
if __name__=='__main__':main()
