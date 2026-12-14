"""Summarize existing daily capture checkpoints and the latest publication audit."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, datetime, timezone
import json
from pathlib import Path

from botocore.exceptions import ClientError

from constellation.control import Control
from constellation.finlight_owner import transferred
from constellation.gap_worker_inventory import parse_entries
from constellation.historical_backfill_audit import CATALOG, get
from constellation.sources import PROVIDERS
from forecast_dashboard.datapoints import refresh_inventory
from forecast_dashboard.historical_status import ARM, CONTROLLER, HOSTS, ROOT, instance_states, iso, timestamp, write_snapshot
from source_pauses import is_paused

OUTPUT = ROOT / 'state/forecast-dashboard/daily.json'
PUBLIC_STATUS = ROOT / 'constellation/expansion/public-status.json'


def read(path):
    return json.loads(path.read_text())


def capture_state(state, records):
    if state == 'complete':
        return 'checkpoint' if records is None else 'captured' if records else 'empty_window'
    return {
        'failed': 'failed', 'partial': 'partial', 'in_progress': 'partial',
        'accepted_unavailable': 'reviewed_gaps', 'deferred_not_a_gap': 'cooldown',
    }.get(state, 'unreported')


def collect():
    control = Control()
    prefix = control.config['prefix'].rstrip('/')
    monitor = read(ROOT/'config/collection-monitoring.json')
    today = datetime.now(timezone.utc).date()
    check = iso()
    issues = []
    catalogue = {}
    for match, _ in parse_entries(CATALOG.read_text()):
        ident, name, key = match.groups()
        item = catalogue.setdefault(key, {'key': key, 'name': name, 'ids': [], 'aliases': [], 'jobs': []})
        item['ids'].append(ident)
        if name != item['name']:
            item['aliases'].append(name)

    def add(key, label, **fields):
        item = catalogue.setdefault(key, {'key': key, 'name': key.replace('_',' '), 'ids': [], 'aliases': [], 'jobs': []})
        item['jobs'].append({'label': label, **fields})

    public = read(PUBLIC_STATUS)
    public_at = iso(PUBLIC_STATUS.stat().st_mtime)
    for source in public['rows']:
        key = source['source']
        result = source.get('daily') or {}
        saved = result.get('done') or {}
        counts = Counter(item.get('kind') for item in saved.values())
        failures = len(result.get('failures') or {})
        outcome = ('held' if not source.get('enabled', True) or is_paused(key) else
                   'capture_errors' if failures else 'captured' if counts['public_document'] else
                   'discovery' if saved else 'unreported')
        add(key, 'Public archive capture', host=CONTROLLER, state=outcome,
            observed_at=timestamp(result.get('updated_at')),
            groups={'Saved route state': {'files': counts['public_document'],
                    'discovery pages': len(saved)-counts['public_document'],
                    'pending': len(result.get('frontier') or {}), 'open errors': failures}})

    adapters = [row['source'] for row in read(ROOT/'constellation/expansion/new-adapters.json') if row.get('daily_enabled', True)]
    news_keys = {key.split('/')[-2]: 'research-data/'+key
                 for key in monitor['jobs']['optima-news-collection.service']['progress_keys'] if key.endswith('/daily.json')}
    market_key = next(key for key in monitor['jobs']['optima-market-collection.service']['progress_keys']
                      if key.endswith('/daily.json'))

    def fetch(path):
        try:
            return get(control, path)
        except ClientError as error:
            # The view can distinguish an unreadable checkpoint from a collector failure.
            return {'inspection_error': error.response['Error']['Code']}

    with ThreadPoolExecutor(max_workers=6) as pool:
        api_future = [pool.submit(fetch, f'{prefix}/daily-api-schedulers/{key}/daily.json') for key in adapters]
        raw_future = {}
        for key in PROVIDERS:
            for offset in range(1, 8):
                day=today-timedelta(days=offset)
                raw_future[key,day]=pool.submit(fetch,f'{prefix}/daily-raw/states/{today}/{key}/{day}.json')
        audit_future = pool.submit(fetch, monitor['prefix'].rstrip('/')+'/daily-health/latest.json')
        hosts_future = pool.submit(instance_states,control)
        news_futures = {key:pool.submit(fetch,path) for key,path in news_keys.items()}
        market_future = pool.submit(fetch,'research-data/'+market_key)
        for key, future in zip(adapters, api_future):
            result = future.result() or {}
            windows = [r for r in (result.get('jobs') or {}).values() if r.get('source') == key]
            latest = max(windows, key=lambda row:row.get('last_attempt') or '', default={})
            records = latest.get('records')
            retry = timestamp((result.get('source_retries') or {}).get(key))
            state = 'held' if is_paused(key) else 'cooldown' if retry and retry > check else capture_state(latest.get('status'), records)
            add(key, 'Public API capture', host=CONTROLLER, state=state,
                observed_at=timestamp(latest.get('last_attempt')), retry_at=retry,
                window=[latest.get('start'),latest.get('end_exclusive')],
                groups={'Latest window':{'records': records}} if isinstance(records,int) else {})
        for key in PROVIDERS:
            results = [(day,raw_future[key,day].result() or {}) for day in (today-timedelta(days=i) for i in range(1,8))]
            for day, cp in results:
                if not cp.get('status'):
                    continue
                add(key, 'Raw API capture', host=CONTROLLER, state=capture_state(cp['status'],cp.get('record_count')),
                    observed_at=timestamp(cp.get('updated_at')), window=[str(day),str(day+timedelta(days=1))],
                    groups={'Window counts': {'records': cp['record_count']}} if isinstance(cp.get('record_count'),int) else {})
            if not any(cp.get('status') for _,cp in results):
                add(key, 'Raw API capture', host=CONTROLLER, state='unreported')
        audit = audit_future.result() or {}
        hosts = hosts_future.result()
        news = {key:future.result() or {} for key,future in news_futures.items()}
        market = market_future.result() or {}
    for key, value in news.items():
        result = value.get('last_result') or {}
        state = ('held' if is_paused(key) else 'checkpoint' if result.get('status')=='complete'
                 else capture_state(result.get('status'),result.get('records')))
        add(key, 'News capture checkpoint', host=ARM if key=='finlight' and transferred() else CONTROLLER,
            state=state, observed_at=timestamp(value.get('updated_at')), cursor=value.get('next_date'))
    symbols = (market.get('symbols') or {}).values()
    newest = max(filter(None,(timestamp(row.get('last_attempt')) for row in symbols)),default=None)
    add('eodhd_market','Daily symbol checkpoints',host=CONTROLLER,state='checkpoint' if symbols else 'unreported',
        observed_at=newest,groups={'Symbol counts':{'tracked':len(symbols)}})
    audit_at = timestamp(audit.get('checked_at'))
    if not audit_at:
        issues.append('The daily publication audit is unavailable.')
    for route in (audit.get('published_route_proofs') or {}).values():
        key = route.get('source')
        if key not in catalogue:
            continue
        state = 'publication_verified' if route.get('status') == 'verified' else 'review'
        add(key, 'Athena audit · '+str(route.get('dataset') or 'published route'), state=state,
            observed_at=audit_at,
            groups={'Audited route': {'records':route['records']}} if isinstance(route.get('records'),int) else {})
    if (datetime.now(timezone.utc)-datetime.fromisoformat(public_at)).total_seconds()>1800:
        issues.append('The public archive report was more than 30 minutes old at snapshot time.')
    try:
        refresh_inventory(control.s3, control.config['bucket'])
    except (ClientError, OSError, ValueError):
        issues.append('The previous production inventory is shown. The latest catalogue could not be verified.')
    return {'schema_version':1, 'checked_at':check, 'attempted_at':check,
            'public_at':public_at, 'publication_audit_at':audit_at, 'issues':issues,
            'instances':[{'id':key,'name':HOSTS[key],'state':hosts[key]} for key in (CONTROLLER,ARM) if key in hosts],
            'sources':sorted((r for r in catalogue.values() if r['jobs']),key=lambda row:row['name'].casefold())}


def main():
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip() != CONTROLLER:
        raise SystemExit('Run the daily capture check on the controller.')
    try:
        snapshot = collect()
    except Exception as exc:
        snapshot = read(OUTPUT) if OUTPUT.exists() else {'schema_version':1,'checked_at':None,'instances':[],'sources':[]}
        snapshot.update(attempted_at=iso(),issues=['Daily collection snapshot failed ('+type(exc).__name__+').'])
        write_snapshot(OUTPUT,snapshot)
        raise
    write_snapshot(OUTPUT,snapshot)
    print(json.dumps({'checked_at':snapshot['checked_at'],'sources':len(snapshot['sources']),
                      'publication_audit_at':snapshot['publication_audit_at'],'issues':snapshot['issues']}),flush=True)


if __name__=='__main__':
    main()
