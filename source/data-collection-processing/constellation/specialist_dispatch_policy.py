"""Defer historical specialist dispatch only on proven, scoped retry state."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError
from constellation.legacy_routes import route_hash

CACHE = Path(__file__).resolve().parent / 'autostop' / 'specialist-dispatch-deferrals'
MAX_CACHE_SECONDS = 900
TERMINAL = {'complete', 'accepted_unavailable'}


def epoch(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def next_gate(state, source, now, remaining=None):
    until = epoch(state.get('source_retries', {}).get(source))
    if until is not None and until > now:
        return 'source_cooldown', until
    if type(remaining) is not int or remaining <= 0:
        return None
    unfinished = [row for row in state.get('jobs', {}).values()
                  if row.get('source') == source and row.get('status') not in TERMINAL]
    # Do not infer that unknown or unattempted windows are gated.
    if len(unfinished) != remaining:
        return None
    deadlines = [epoch(row.get('retry_after')) for row in unfinished]
    if all(until is not None and until > now for until in deadlines):
        return 'all_windows_in_retry_wait', min(deadlines)
    return None


def remaining_from_receipt(control, row, last):
    if not last or not last.get('result_json'):
        return None
    result = json.loads(last['result_json'])
    spec = json.loads(last['spec_json'])
    uri = urlsplit(result.get('report_uri') or '')
    key = uri.path.lstrip('/')
    if (not result.get('checkpoint_verified') or spec.get('end') != row['end_exclusive']
            or spec.get('parameters', {}).get('route_sha256') != route_hash(row)
            or uri.scheme != 's3' or uri.netloc != control.config['bucket']
            or not key.startswith(control.config['prefix'] + '/legacy-reports/')):
        return None
    response = control.s3.get_object(Bucket=uri.netloc, Key=key, Range='bytes=-65536')
    with response['Body'] as stream:
        for line in reversed(stream.read().decode(errors='replace').splitlines()):
            if '"specialist_summary"' not in line:
                continue
            try:
                summary = json.loads(line)['specialist_summary']
            except (ValueError, KeyError, TypeError):
                continue
            if summary.get('mode') == 'historical':
                count = summary.get('remaining_jobs')
                return count if type(count) is int and 0 <= count <= 1000000 else None
    return None


def retry_gate(control, row, last, now):
    source = row.get('specialist_source')
    if not source or row.get('route_kind') != 'independent_specialist_historical':
        return None
    bucket, prefix = control.config['bucket'], control.config['prefix']
    identity = [bucket, prefix, row['end_exclusive'], route_hash(row), (last or {}).get('updated_at')]
    cache = CACHE / (row['unit'] + '.json')
    try:
        saved = json.loads(cache.read_text())
        if (saved['identity'] == identity and 0 <= now - saved['read_at'] < MAX_CACHE_SECONDS
                and now < saved['until']):
            return saved['status'], saved['until']
    except (OSError, TypeError, ValueError, KeyError):
        pass
    try:
        key = prefix + '/specialist-schedulers/' + row['unit'] + '/historical.json'
        response = control.s3.get_object(Bucket=bucket, Key=key)
        with response['Body'] as stream:
            raw = stream.read(32 * 1024**2 + 1)
        if len(raw) > 32 * 1024**2:
            return None
        state = json.loads(raw)
        result = next_gate(state, source, now)
        # Only use a plan count from a successful invocation at least as new as
        # this scheduler state, and only if every retained window has a wait.
        state_at = epoch(state.get('updated_at'))
        unfinished = [r for r in state.get('jobs', {}).values()
                      if r.get('source') == source and r.get('status') not in TERMINAL]
        if (not result and last and state_at is not None and state_at < last['updated_at'] + 1
                and next_gate(state, source, now, len(unfinished))):
            result = next_gate(state, source, now, remaining_from_receipt(control, row, last))
    except (BotoCoreError, ClientError, OSError, TypeError, ValueError, KeyError, AttributeError):
        # Telemetry failures do not invent a cooldown or prevent other routes.
        return None
    if result:
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', dir=CACHE, delete=False) as handle:
                draft = Path(handle.name)
                json.dump({'identity': identity, 'read_at': now, 'status': result[0], 'until': result[1]}, handle)
            draft.replace(cache)
        except OSError:
            if 'draft' in locals():
                draft.unlink(missing_ok=True)
    return result
