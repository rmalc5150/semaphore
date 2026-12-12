"""Build a bounded, read-only controller feed from existing test receipts."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import csv
import json
import re

BATCH = re.compile(r'fresh-(?:\d{3,}|bridge-\d{3,})\Z')


def stamp(t=None):
    return (datetime.fromtimestamp(t, timezone.utc) if t is not None else datetime.now(timezone.utc)).isoformat(timespec='seconds')


def read_json(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return default


def rows(path):
    try:
        with path.open(encoding='utf-8-sig', newline='') as f:
            return [r for r in csv.DictReader(f) if r.get('catalog_id') or r.get('catalogue_id')]
    except (OSError, csv.Error):
        return []


def number(v):
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        return 0


def recent_events(root):
    logs = sorted((p for p in (root/'breadth-expansion.log', root/'breadth-continuation.log', root/'continuation.log') if p.is_file()),
                  key=lambda p:p.stat().st_mtime, reverse=True)
    if not logs:
        return []
    p=logs[0]
    try:
        with p.open('rb') as f:
            f.seek(max(0, p.stat().st_size-65536)); data=f.read(65536)
    except OSError:
        return []
    events=[]
    for line in data.splitlines():
        if not line.startswith(b'{'):
            continue
        try:
            e=json.loads(line)
        except ValueError:
            continue
        if isinstance(e,dict):events.append(e)
    return events


def safe_scores(data, field):
    ans={}
    for key, score in data.get(field,{}).items():
        if not isinstance(score,dict):continue
        ans[key]={k:score[k] for k in ('mae_by_horizon','pinball','interval_coverage','mean_gate_activation') if k in score}
    return ans


def snapshot(root):
    s=read_json(root/'run-status.json',{}) or {}
    status_keys=('status','target','fresh_committed_observations','fresh_batches','fresh_sources','fresh_free_text_records',
                 'fresh_assertions_committed','minimum_distinct_sources','stretch_distinct_sources','observation_target_met',
                 'source_target_met','source_stretch_target_met','catalogue_rows')
    status={k:s[k] for k in status_keys if k in s}
    inventory=read_json(root/'all-source-inventory-summary.json',{}) or {}
    status['distinct_source_keys']=inventory.get('distinct_source_keys')
    status['status_updated_at']=stamp((root/'run-status.json').stat().st_mtime) if s else None
    plan={}; frame={}; admission={}; commits={}; progress_by_batch={}; c_counts=Counter(); pubs=defaultdict(list)
    def note(batch,p):progress_by_batch[batch]=max(p.stat().st_mtime,progress_by_batch.get(batch,0))
    for p in (root/'source-batches').glob('fresh-*.json'):
        b=p.stem
        if not BATCH.fullmatch(b):continue
        value=read_json(p)
        if not isinstance(value,list):continue
        plan[b]=value;note(b,p)
    for table,ending in ((frame,'-frame.json'),(admission,'-admission.json'),(commits,'-committed.json')):
        directory=root/'publication' if table is commits else root
        for p in directory.glob(f'fresh-*{ending}'):
            b=p.name.removesuffix(ending) if hasattr(p.name,'removesuffix') else p.name[:-len(ending)]
            if not BATCH.fullmatch(b):continue
            v=read_json(p)
            if not isinstance(v,dict):continue
            if table is commits:
                if not(v.get('status')=='committed' and v.get('athena_query_id') and not v.get('diagnostic_replay')):continue
                c_counts.update(v.get('catalogue_counts',{}))
                for cid,count in v.get('catalogue_counts',{}).items():
                    if number(count):pubs[cid].append(b)
            table[b]=v;note(b,p)
    attempts=[]; state=Counter(); source_failures=Counter(); source_candidates=Counter()
    for b in sorted(set(plan)|set(frame)|set(admission)|set(commits),key=lambda b:progress_by_batch.get(b,0)):
        p=plan.get(b,[]); f=frame.get(b,{}); a=admission.get(b,{}); c=commits.get(b,{})
        if b in frame:source_candidates.update(f.get('catalog_candidate_counts',{}))
        if b in admission:
            source_failures.update(a.get('not_admitted_by_catalogue',{}))
            state.update(a.get('failures',{}))
        outcome=('committed' if c else ('pending_publish' if number(a.get('fresh_admitted')) else 'no_admission')
                 if a else 'processing' if f else 'planned')
        attempts.append({'id':b,'status':outcome,'seen_at':stamp(progress_by_batch[b]),'receipts':len(p),
                         'sources_in_plan':len({x.get('source') for x in p if x.get('source')}),
                         'candidates':a.get('fresh_candidates',f.get('fresh_candidates',c.get('observations') if c else None)),
                         'admitted':a.get('fresh_admitted',c.get('observations') if c else None),
                         'committed':c.get('observations') if c else None,'assertions':c.get('assertions') if c else None,
                         'source_count':len(c.get('sources',{})),'version':c.get('producer_version'),
                         'athena_query_id':c.get('athena_query_id'),'top_failures':Counter(a.get('failures',{})).most_common(8),
                         'input_lane':'alternate collector archive' if 'bridge' in b else 'committed metadata receipts'})
    # Treat the receipt ledger as authoritative, even in the gap before the run totals refresh.
    if commits:
        status.update(fresh_committed_observations=sum(number(x.get('observations')) for x in commits.values()),
                      fresh_batches=len(commits),fresh_sources=len({k for x in commits.values() for k in x.get('sources',{})}),
                      fresh_assertions_committed=sum(number(x.get('assertions')) for x in commits.values()),
                      fresh_free_text_records=sum(number(x.get('records_with_free_text_pass')) for x in commits.values()))
        for k,dimension,threshold in [('observation_target_met','fresh_committed_observations','target'),
                                      ('source_target_met','fresh_sources','minimum_distinct_sources'),('source_stretch_target_met','fresh_sources','stretch_distinct_sources')]:
            status[k]=bool(number(status.get(threshold))) and status[dimension]>=number(status.get(threshold))
    newest=attempts[-1] if attempts else {}
    active=None
    if status.get('status') in {'running','alternate_archive_admission'}:
        if status['status']=='alternate_archive_admission':
            active={'id':'Alternate archive intake','phase':'Extract metadata','progress':None,'progress_label':'Validating alternate committed originals'}
        elif newest and newest['status'] in {'planned','processing','pending_publish'}:
            b=newest['id']; active={**newest,'phase':{'planned':'Read receipts','processing':'Check originals','pending_publish':'Publish and verify'}[newest['status']],
                                    'progress':None,'progress_label':None}
            relevant=[]
            for e in reversed(recent_events(root)):
                if (e.get('status')=='running' and 'fresh_batches' in e) or (e.get('batch_id') and e['batch_id']!=b):break
                relevant.append(e)
            for e in relevant:
                if ('prose_windows_processed' in e and 'total' in e and
                        newest['status']=='processing' and number(e.get('total'))):
                    active.update(phase='Extract metadata',progress=[number(e['prose_windows_processed']),number(e['total'])],
                                  progress_label='Prose windows processed');break
                if e.get('stream') in {'originals','metadata-jobs'} and newest['status']!='pending_publish' and number(e.get('total')):
                    stream=e['stream'];n=number(e.get('seen'));total=number(e['total'])
                    if (stream=='originals' or newest['status']=='planned'):
                        active.update(phase='Check originals' if stream=='originals' else 'Read receipts',progress=[n,total],
                                      progress_label='Archive transfers checked' if stream=='originals' else 'Receipt and Parquet transfers checked');break
    recovery={x['catalogue_id']:x for x in rows(root/'source-recovery-queue.csv')}
    checked=Counter(); bridge=defaultdict(list)
    for r in read_json(root/'bridge-admission-audit.json',[]) or []:
        bridge[r['catalogue_id']].append(r)
    for b,p in plan.items():
        if b not in admission:continue
        for z in p:
            checked.update(z.get('catalogs') or ([z.get('catalog')] if z.get('catalog') else []))
    sources=[]
    for v in rows(root/'source-coverage-live.csv') or rows(root/'all-source-inventory.csv'):
        cid=v['catalog_id']; r=recovery.get(cid,{}); committed=c_counts[cid] or number(v.get('fresh_committed'))
        stage=('committed' if committed else 'not_admitted' if checked[cid] or bridge[cid] else
               'held' if v.get('configured_state') in {'owner_paused','access_layer'} else
               'pending' if number(v.get('bounded_receipts')) else 'no_receipt')
        if not committed and v.get('configured_state') in {'owner_paused','access_layer'}:stage='held'
        sources.append({'id':cid,'key':v.get('source_key'),'name':v.get('name'),'profile':v.get('profile'),'state':stage,
                        'configured_state':v.get('configured_state'),'available_receipts':number(v.get('bounded_receipts')),
                        'receipts_sampled':checked[cid],'candidates':source_candidates[cid],'not_admitted':source_failures[cid],
                        'committed':committed,'batches':sorted(pubs[cid]),'alternate_paths':len(bridge[cid]),
                        'blocker':r.get('primary_observed_blocker') if not committed else None,
                        'next_action':r.get('next_action') if not committed else None})
    cohorts=[]
    baseline=read_json(root/'eodhd-real-market-baseline.json',{}) or {}
    if baseline:
        cohorts.append({'id':'eodhd','label':'EODHD price-only','scope':'retrospective','version':baseline.get('version'),
                        'holdout_rows':baseline.get('holdout_rows'),'horizons':baseline.get('horizons_observed_bars',[]),
                        'train_rows':baseline.get('train_rows'),'validation_rows':baseline.get('validation_rows'),
                        'holdout_start':baseline.get('holdout_starts'),'inputs':baseline.get('rows_archived'),
                        'methods':safe_scores(baseline,'scores'),'holdout_listings':len(baseline.get('holdout_listing_symbols',[])),
                        'exclusions':baseline.get('exclusions',{})})
    smoke=read_json(root/'model-smoke.json',{}) or {}
    if smoke:
        cohorts.append({'id':'synthetic','label':'Factor-fusion smoke test','scope':'synthetic','version':smoke.get('version'),
                        'holdout_rows':smoke.get('test_rows'),'horizons':smoke.get('horizons_trading_sessions',[]),
                        'train_rows':smoke.get('train_rows'),'validation_rows':smoke.get('validation_rows'),
                        'methods':safe_scores(smoke,'methods')})
    return {'schema_version':1,'run_id':root.name,'synced_at':stamp(),'status':status,'active':active,
            'batches':attempts,'sources':sources,'models':cohorts,'failure_counts':state.most_common(12)}


if __name__=='__main__':
    import sys
    json.dump(snapshot(Path(sys.argv[1])),sys.stdout,ensure_ascii=False)
