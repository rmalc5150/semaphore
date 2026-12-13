"""Take a daily, read-only snapshot of historical collection on the three owners."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
from tempfile import NamedTemporaryFile
import time

from constellation.control import Control
from constellation.finlight_owner import transferred
from constellation.gap_worker_inventory import parse_entries
from constellation.historical_backfill_audit import CATALOG, dedicated, feeds, route_index, routes
from constellation.legacy_dispatch import OPENDART_OWNER, TRIAL_SOURCES, TRIAL_TRANSFER
from constellation.legacy_routes import manifest, route_hash
from constellation.trial_historical_access import OPENDART, owns_opendart
from source_pauses import is_paused, unit_pause

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'state/forecast-dashboard/historical.json'
CONTROLLER = 'i-070bab0b09f794629'
WORKER = 'i-06241bd1c4e91c2fc'
ARM = 'i-08311762628a9830f'
HOSTS = {ARM: 'Arm collector', WORKER: 'Historical worker', CONTROLLER: 'Controller'}
CONTROLLER_JOBS = {
    'optima-assignments-reviewed-historical.service': ('uspto_assignment_histories', 'Reviewed historical assignments'),
    'optima-patents-reviewed-odp-historical.service': ('uspto_odp', 'Reviewed historical filings'),
    'optima-patents-reviewed-google.service': ('google_patents_bigquery', 'Reviewed Google Patents capture'),
}
ARM_JOBS = {
    'optima-opendart-arm.service': (OPENDART,),
    'optima-trial-specialist-backfill.service': tuple(sorted(TRIAL_SOURCES)),
    'optima-finlight-worker-archive.service': ('finlight',),
    'optima-finlight-worker-content.service': ('finlight',),
}
PROPERTIES = ('Id', 'LoadState', 'ActiveState', 'Result', 'ExecMainStartTimestamp', 'ExecMainExitTimestamp')
GAPS = Path('/home/ec2-user/historical-gap-worker')


def iso(value=None):
    dt = datetime.fromtimestamp(value, timezone.utc) if value is not None else datetime.now(timezone.utc)
    return dt.isoformat(timespec='seconds')


def timestamp(value):
    if not value:
        return None
    try:
        if isinstance(value, (float, int)):
            return iso(value)
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return (dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat(timespec='seconds')
    except (AttributeError, ValueError, OverflowError, OSError):
        return None


def service_command(units):
    return ['systemctl', '--timestamp=utc', 'show', *['-p'+name for name in PROPERTIES], *units]


def service_results(output):
    results = {}
    for block in output.strip().split('\n\n'):
        fields = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if fields.get('Id'):
            results[fields['Id']] = fields
    return results


def service_time(value):
    try:
        return datetime.strptime(value, '%a %Y-%m-%d %H:%M:%S UTC').replace(
            tzinfo=timezone.utc).isoformat(timespec='seconds')
    except (TypeError, ValueError):
        return None


def local_services():
    return service_results(subprocess.check_output(service_command(CONTROLLER_JOBS), text=True, timeout=12))


def arm_services(control):
    ssm = control.session.client('ssm')
    command = ssm.send_command(
        InstanceIds=[ARM], DocumentName='AWS-RunShellScript', TimeoutSeconds=50,
        Comment='Read approved historical job status for Semaphore',
        Parameters={'commands': [shlex.join(service_command(ARM_JOBS))], 'executionTimeout': ['20']},
    )['Command']['CommandId']
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            result = ssm.get_command_invocation(CommandId=command, InstanceId=ARM)
        except ssm.exceptions.InvocationDoesNotExist:
            time.sleep(1)
            continue
        if result['Status'] == 'Success':
            return service_results(result['StandardOutputContent'])
        if result['Status'] not in {'Pending', 'InProgress', 'Delayed'}:
            raise RuntimeError('Arm service inspection did not complete')
        time.sleep(1)
    raise TimeoutError('Arm service inspection timed out')


def instance_states(control):
    response = control.session.client('ec2').describe_instances(InstanceIds=list(HOSTS))
    return {item['InstanceId']: item['State']['Name'] for r in response['Reservations'] for item in r['Instances']}


def service_state(fields, host_state):
    if host_state in {'stopped', 'stopping'}:
        return 'worker_offline'
    if fields.get('LoadState') != 'loaded':
        return 'unreported'
    if fields.get('ActiveState') in {'active', 'activating', 'reloading'}:
        return 'running'
    if fields.get('ActiveState') == 'failed' or fields.get('Result') not in {None, '', 'success'}:
        return 'failed'
    return 'last_run_succeeded' if fields.get('ExecMainExitTimestamp') else 'scheduled'


def source_pass_state(row, ledger, specialist, now, delegated):
    latest = max(ledger.values(), key=lambda job: job['updated_at'], default={})
    completed = ledger.get('succeeded', {})
    result = completed.get('result') or {}
    recent = next(iter(specialist.get('latest', [])), {})
    drained = (completed.get('scope_end_exclusive') == row['end_exclusive']
               and completed.get('route_sha256') == route_hash(row)
               and result.get('checkpoint_verified') and result.get('route_drained'))
    retry_at = timestamp(specialist.get('source_retry'))
    if retry_at and retry_at <= iso(now):
        retry_at = None
    windows = specialist.get('status') or {}
    observed_at = max(filter(None, [timestamp(specialist.get('updated_at')),
                                  timestamp(latest.get('updated_at'))]), default=None)
    if unit_pause(row.get('original_unit', row['unit'])):
        state = 'held'
    elif not delegated and ledger.get('running', {}).get('live'):
        state = 'running'
    elif retry_at:
        state = 'cooldown'
    elif not delegated and latest.get('status') == 'blocked':
        state = 'blocked'
    elif recent.get('status') == 'failed' or (not delegated and latest.get('status') in {'retryable_failed', 'permanently_unavailable'}):
        state = 'failed'
    elif windows and not set(windows) - {'complete', 'accepted_unavailable'}:
        state = 'reviewed_gaps' if windows.get('accepted_unavailable') else 'windows_recorded'
    elif not delegated and drained:
        state = 'route_drained'
    elif not delegated and (ledger.get('pending') or ledger.get('retryable_failed')):
        state = 'queued'
    elif observed_at:
        state = 'checkpoint'
    else:
        state = 'scheduled'
    return {
        'state': state, 'observed_at': observed_at, 'retry_at': retry_at,
        'groups': {
            'Scheduler windows': windows,
            'RDS invocations': {status: value['n'] for status, value in ledger.items()} if not delegated else {},
        },
        'window': [recent.get('start'), recent.get('end_exclusive')],
    }


def archive_gaps():
    pending, retained = (defaultdict(list) for _ in range(2))
    for directory, groups in (('inbox', pending), ('receipts', retained)):
        for path in (GAPS / directory).glob('*.json'):
            try:
                record = json.loads(path.read_text())
            except FileNotFoundError:
                continue
            if record.get('source'):
                groups[record['source']].append(record)
    return pending, retained


def collect(now):
    control = Control()
    checked_at = iso(now)
    with ThreadPoolExecutor(max_workers=5) as pool:
        instance_future = pool.submit(instance_states, control)
        ledger_future = pool.submit(routes, control, now)
        feeds_future = pool.submit(feeds, control)
        dedicated_future = pool.submit(dedicated, control)
        local_future = pool.submit(local_services)
        instances = instance_future.result()
        arm_future = pool.submit(arm_services, control) if instances.get(ARM) == 'running' else None
        ledger, specialists = ledger_future.result()
        research, checkpoints = feeds_future.result(), dedicated_future.result()
        local, remote, issues = local_future.result(), {}, []
        if arm_future:
            try:
                remote = arm_future.result()
            except Exception as exc:
                issues.append('Arm service inspection unavailable (' + type(exc).__name__ + '). Saved checkpoints were checked.')
    authorities = {instance: {'id': instance, 'name': name, 'state': instances.get(instance, 'unknown')}
                   for instance, name in HOSTS.items()}
    directory = {}
    for match, _ in parse_entries(CATALOG.read_text()):
        ident, name, key = match.groups()
        source = directory.setdefault(key, {'key': key, 'name': name, 'aliases': [], 'ids': [], 'jobs': []})
        if name != source['name']:
            source['aliases'].append(name)
        source['ids'].append(ident)

    def add(key, host, label, **fields):
        source = directory.setdefault(key, {'key': key, 'name': key.replace('_', ' '), 'aliases': [], 'ids': [], 'jobs': []})
        source['jobs'].append({'host': host, 'label': label, **fields})

    index = route_index(manifest())
    owners = set()
    if TRIAL_TRANSFER.is_file() and json.loads(TRIAL_TRANSFER.read_text()).get('phase') == 'active':
        owners.update(TRIAL_SOURCES)
    if owns_opendart(OPENDART_OWNER):
        owners.add(OPENDART)
    owned_finlight = transferred()
    for key, rows in index.items():
        for row in rows:
            unit = row['unit']
            history = ledger.get('legacy:'+unit, {})
            if not row['execution_enabled'] and not history:
                continue
            on_arm = row['route_kind'] == 'independent_specialist_historical' and key in owners
            specialist = (specialists.get(key) or {}) if row['route_kind'] == 'independent_specialist_historical' else {}
            fields = source_pass_state(row, history, specialist, now, on_arm)
            if is_paused(key):
                fields['state'] = 'held'
            add(key, ARM if on_arm else WORKER, unit, **fields)
    for key, history in ledger.items():
        if not key.startswith('legacy:') and key in directory:
            latest = max(history.values(), key=lambda job: job['updated_at'])
            state = ('held' if is_paused(key) else 'running' if history.get('running', {}).get('live')
                     else 'failed' if latest['status'] in {'blocked', 'retryable_failed', 'permanently_unavailable'}
                     else 'queued' if history.get('pending') else 'checkpoint')
            add(key, WORKER, 'Native historical queue', state=state, observed_at=timestamp(latest['updated_at']),
                groups={'RDS jobs': {status: value['n'] for status, value in history.items()}})

    for key, scopes in checkpoints.items():
        for name, cp in scopes.items():
            if not cp.get('updated_at') and not cp.get('next_date'):
                continue
            host = ARM if key == 'finlight' and owned_finlight else CONTROLLER
            group = {'Completed windows': {'complete': cp['completed_windows']}} if isinstance(cp.get('completed_windows'), int) else {}
            add(key, host, name.capitalize()+' capture checkpoint', state='checkpoint',
                observed_at=timestamp(cp.get('updated_at')), cursor=cp.get('next_date'), groups=group)
    for key, lane in [('openalex_scholarly_graph', 'snapshot'), ('openalex_scholarly_graph', 'bridge'),
                      ('japan_kaken_funded_research', 'historical')]:
        cp = research.get(key+'_'+lane)
        if cp:
            add(key, WORKER, lane.capitalize()+' checkpoint', state='checkpoint',
                observed_at=timestamp(cp.get('updated_at')),
                cursor=cp.get('next') or cp.get('next_part'),
                groups={'Latest checkpoint': {k: cp[k] for k in ('retained', 'records', 'pages') if isinstance(cp.get(k), int)}})
    for unit, (key, label) in CONTROLLER_JOBS.items():
        props = local.get(unit, {})
        add(key, CONTROLLER, label, state=service_state(props, instances.get(CONTROLLER)),
            observed_at=service_time(props.get('ExecMainExitTimestamp') or props.get('ExecMainStartTimestamp')))
    for unit, keys in ARM_JOBS.items():
        for key in keys:
            if key not in owners and not (key == 'finlight' and owned_finlight):
                continue
            props = remote.get(unit, {})
            add(key, ARM, unit, state=service_state(props, instances.get(ARM)),
                observed_at=service_time(props.get('ExecMainExitTimestamp') or props.get('ExecMainStartTimestamp')))

    pending, retained = archive_gaps()
    for key in set(pending) | set(retained):
        queued = pending[key]
        archived = [r for r in retained[key] if r.get('verified_checksum') is True]
        if not queued and not archived:
            continue
        state = 'held' if is_paused(key) else 'failed' if any(r.get('attempts',0) >= 3 for r in queued) else 'queued' if queued else 'review'
        add(key, CONTROLLER, 'Owner-supplied archive', state=state,
            observed_at=max(filter(None, (timestamp(r.get('submitted_at')) for r in queued+archived)), default=None),
            groups={'Originals': {'queued': len(queued), 'archived for review': len(archived)}})
    return {
        'schema_version': 1, 'checked_at': checked_at, 'attempted_at': checked_at,
        'instances': list(authorities.values()), 'issues': issues,
        'sources': sorted((v for v in directory.values() if v['jobs']), key=lambda v: (v['name'].casefold(), v['key'])),
    }


def write_snapshot(path, value):
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
        staging = Path(file.name)
        json.dump(value, file, allow_nan=False, ensure_ascii=False, separators=(',', ':'))
    staging.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args()
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip() != CONTROLLER:
        raise SystemExit('Run the historical collection check on the controller.')
    now = int(time.time())
    try:
        snapshot = collect(now)
    except Exception as exc:
        snapshot = {'schema_version': 1, 'checked_at': None, 'instances': [], 'sources': []}
        if args.output.is_file():
            snapshot = json.loads(args.output.read_text())
        snapshot.update(attempted_at=iso(now), issues=['Daily collection check failed ('+type(exc).__name__+'). Showing the last saved check when available.'])
        write_snapshot(args.output, snapshot)
        raise
    write_snapshot(args.output, snapshot)
    states = Counter(job['state'] for source in snapshot['sources'] for job in source['jobs'])
    print(json.dumps({'checked_at': snapshot['checked_at'], 'sources': len(snapshot['sources']),
                      'job_states': states, 'issues': snapshot['issues']}), flush=True)


if __name__ == '__main__':
    main()
