"""Build a bounded, read-only controller feed from existing test receipts."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
import csv
import json
import re

from experiments import collect
from metadata_profile_inventory import HEAD, INVENTORY

BATCH = re.compile(r'fresh-(?:\d{3,}|bridge-\d{3,})\Z')
HISTORICAL = Path(__file__).resolve().parents[1] / 'state/forecast-dashboard/historical.json'
DAILY = HISTORICAL.with_name('daily.json')
METADATA_RECEIPTS = HISTORICAL.parents[1] / 'metadata-publication-counts.json'
METADATA_VERSION_SEED = HISTORICAL.with_name('metadata-versions.json')
OVERVIEW_FIELD = re.compile(r'^(.+?)[ \t]{2,}(\S.*)$')
OVERVIEW_SINGLE_SPACE = re.compile(r'^(Athena grouped|Latest raw publication) (\S.*)$')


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


@lru_cache(maxsize=1)
def overview_entries(path, revision):
    """Keep inventory fields in file order, including supplemental notes and evidence."""
    text = path.read_text(encoding='utf-8')
    headings = list(HEAD.finditer(text))
    entries = {}
    for index, heading in enumerate(headings):
        catalog_id, _, source_key = heading.groups()
        limit = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        fields = []
        for line in text[heading.end():limit].splitlines():
            line = line.strip()
            if not line or line == 'DERIVED FEEDS':
                continue
            field = OVERVIEW_FIELD.fullmatch(line) or OVERVIEW_SINGLE_SPACE.fullmatch(line)
            fields.append(list(field.groups()) if field else ['', line])
        identity = catalog_id, source_key
        if identity in entries:
            raise ValueError(f'Duplicate source overview entry for {catalog_id}')
        entries[identity] = {'heading': heading[0].rstrip(), 'fields': fields}
    return entries


def join_source_overview(sources):
    try:
        stat = INVENTORY.stat()
        entries = overview_entries(INVENTORY, (stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError):
        return
    for source in sources:
        entry = entries.get((source['id'], source['key']))
        if entry:
            source['overview'] = entry


def metadata_publication():
    saved = (read_json(METADATA_RECEIPTS, {}) or {}).get('receipts') or {}
    seed = read_json(METADATA_VERSION_SEED, {}) or {}
    return max((saved, seed), key=lambda report: report.get('as_of', ''))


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


def join_source_audit(root, sources):
    directory = root / 'source-audit'
    audit = read_json(directory / 'report.json')
    if not audit or audit.get('run_id') != root.name:
        return None
    fields = defaultdict(lambda: defaultdict(list))
    for row in rows(directory / 'tags-by-source.csv'):
        family = row.get('family')
        if family not in {'native', 'semantic'}:
            continue
        keys = ('rows_with_value', 'rows_with_point_in_time_value', 'values_with_evidence_reference', 'missing', 'not_applicable', 'failed')
        fields[(row['catalogue_id'], row['source_key'])][family].append([row['tag'], *(number(row[k]) for k in keys)])
    for source in sources:
        match = audit['sources'].get(source['id'])
        if not match or match['source_key'] != source['key']:
            continue
        source['audit'] = match
        observed = fields[(source['id'], source['key'])]
        source['audit']['native_fields'] = observed['native']
        source['audit']['semantic_fields'] = observed['semantic']
        if source['key'] == 'eodhd_market':
            panel = read_json(root / 'market-panel-admission.json', {}) or {}
            source['audit']['price_panel_sample'] = {k:panel[k] for k in ('sampled_price_rows', 'eligible_price_rows', 'listing_symbol_count') if k in panel}
    return {key: audit[key] for key in ('audited_at', 'execution', 'cutoff', 'summary', 'profiles', 'inventory_provenance')}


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
    default_config, configurations, cohorts = collect(root)
    join_source_overview(sources)
    standard = next(config for config in configurations if config['key'] == default_config)
    workflow = {**standard['workflow'], **{k: standard[k] for k in ('execution', 'cutoff', 'jobs')}}
    return {'schema_version':1,'run_id':root.name,'synced_at':stamp(),'status':status,'active':active,
            'batches':attempts,'sources':sources,'models':cohorts,'failure_counts':state.most_common(12),
            'workflow':workflow,'workflow_configurations':configurations,'default_configuration':default_config,
            'source_audit':join_source_audit(root,sources),
            'metadata_engines':read_json(Path(__file__).resolve().parent.parent/'config/metadata-engines-working.json'),
            'metadata_engine_pilot':read_json(Path(__file__).resolve().parent.parent/'sandbox/semiotic/metadata-engine-pilot-2026-12-13/results.json'),
            'historical':read_json(HISTORICAL),'daily':read_json(DAILY),
            'metadata_publication':metadata_publication(),
            'datapoints':read_json(HISTORICAL.with_name('datapoints.json'))}



if __name__=='__main__':
    import sys
    json.dump(snapshot(Path(sys.argv[1])),sys.stdout,ensure_ascii=False)
