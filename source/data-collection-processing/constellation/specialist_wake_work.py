"""Estimate C7 specialist demand from committed capture reports and retry state."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from constellation.legacy_dispatch import TRIAL_TRANSFER, _trial_opendart
from constellation.legacy_routes import route_hash
from source_pauses import is_paused, unit_pause

PENDING_PROVIDER = {
    'census_period_not_yet_published', 'eia_period_not_published',
    'eia_report_not_published', 'copernicus_queue_wait', 'nhsbsa_release_not_yet_published',
}
REPAIR_FIRST = {
    'additional_key_missing', 'additional_credentials_unavailable',
    'source_http_400', 'source_http_401', 'source_http_403',
    'filing_provider_http_401', 'filing_provider_http_403',
}
WAKE_CACHE = Path(__file__).resolve().parent / 'autostop/specialist-wake-cache.json'
CACHE_SECONDS = 600


def selected_routes(routes):
    try:
        marker = json.loads(TRIAL_TRANSFER.read_text())
        elsewhere = set(marker['sources']) if marker.get('phase') == 'active' else set()
    except (FileNotFoundError, OSError, ValueError, TypeError, KeyError):
        elsewhere = set()
    for row in routes:
        source = row.get('specialist_source')
        if (source and row.get('execution_enabled') and source not in elsewhere
                and not _trial_opendart(row) and not is_paused(source)
                and not unit_pause(row.get('original_unit', row['unit']))):
            yield row


def runnable(remaining, state, source, now_iso):
    if state.get('source_retries', {}).get(source, '') > now_iso:
        return 0, 'source_cooldown'
    jobs = [r for r in state.get('jobs', {}).values()
            if r.get('source') == source and r.get('status') not in ('complete', 'accepted_unavailable')]
    latest = max(jobs, key=lambda r: r.get('last_attempt') or '', default={})
    if latest.get('reason') in REPAIR_FIRST and latest.get('status') == 'failed':
        return 0, 'provider_or_request_repair'
    # Unattempted windows are part of the exact plan's remaining count.
    # Subtract retained nonterminal rows conservatively if plans were revised.
    ready = max(0, remaining - len(jobs))
    ready += sum(r.get('status') in ('partial', 'pending', 'queued') and
                 r.get('reason') not in PENDING_PROVIDER and
                 r.get('retry_after', '') <= now_iso for r in jobs)
    return min(remaining, ready), 'checkpoint_and_plan'


def ready_windows(control, routes, now):
    prefix = control.config['prefix']
    bucket = control.config['bucket']
    now_iso = datetime.fromtimestamp(now, timezone.utc).isoformat().replace('+00:00', 'Z')
    routes = tuple(selected_routes(routes))
    scope = [[row['unit'], row['end_exclusive'], route_hash(row)] for row in routes]
    try:
        saved = json.loads(WAKE_CACHE.read_text())
        if saved.get('scope') == scope and saved.get('bucket') == bucket and 0 <= now - saved['at'] < CACHE_SECONDS:
            return saved['details']
    except (OSError, KeyError, ValueError, TypeError):
        pass
    lookups = []
    with control.db() as cursor:
        for row in routes:
            cursor.execute(
                """SELECT spec_json,result_json FROM backfill_jobs FORCE INDEX(source_status_updated)
                   WHERE source_key=%s AND status='succeeded' ORDER BY updated_at DESC LIMIT 1""",
                ('legacy:' + row['unit'],))
            item = cursor.fetchone()
            if not item or not item['result_json']:
                continue
            result, spec = json.loads(item['result_json']), json.loads(item['spec_json'])
            if (not result.get('checkpoint_verified') or result.get('route_drained')
                    or spec.get('end') != row['end_exclusive']
                    or spec['parameters']['route_sha256'] != route_hash(row)):
                continue
            ref = urlsplit(result.get('report_uri', ''))
            if ref.scheme == 's3' and ref.netloc == bucket and ref.path.startswith('/' + prefix + '/legacy-reports/'):
                lookups.append((row, ref.path[1:]))

    def measure(item):
        row, key = item
        source = row['specialist_source']
        try:
            obj = control.s3.get_object(Bucket=bucket, Key=key, Range='bytes=-65536')
            with obj['Body'] as stream:
                rows = stream.read().decode(errors='replace').splitlines()
            remaining = None
            for line in reversed(rows):
                if '"specialist_summary"' not in line:
                    continue
                try:
                    summary = json.loads(line)['specialist_summary']
                except (ValueError, KeyError):
                    continue
                if summary.get('mode') == 'historical':
                    remaining = summary.get('remaining_jobs')
                    break
            if type(remaining) is not int or not 0 <= remaining <= 1000000:
                return 'legacy:' + row['unit'], {'source': source, 'ready': 0, 'status': 'no_verified_plan_count'}
            state_key = prefix + '/specialist-schedulers/' + row['unit'] + '/historical.json'
            with control.s3.get_object(Bucket=bucket, Key=state_key)['Body'] as stream:
                state = json.load(stream)
            count, reason = runnable(remaining, state, source, now_iso)
            return 'legacy:' + row['unit'], {'source': source, 'ready': count, 'remaining': remaining, 'status': reason}
        except Exception as error:
            # Unreadable evidence is not runnable work. Keep other sources live.
            return 'legacy:' + row['unit'], {'source': source, 'ready': 0, 'status': type(error).__name__}

    with ThreadPoolExecutor(max_workers=4) as pool:
        details = dict(pool.map(measure, lookups))
    try:
        with tempfile.NamedTemporaryFile('w', dir=WAKE_CACHE.parent, delete=False) as stream:
            draft = Path(stream.name)
            json.dump({'at': now, 'scope': scope, 'bucket': bucket, 'details': details}, stream)
        os.replace(draft, WAKE_CACHE)
    except OSError:
        # A controller filesystem problem must not disable a verified estimate.
        if 'draft' in locals():
            draft.unlink(missing_ok=True)
    return details
