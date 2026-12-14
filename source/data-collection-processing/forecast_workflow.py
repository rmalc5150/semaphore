"""Execute the forecasting workflow in cutoff order and publish per-stage receipts."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

SPEC = Path(__file__).with_suffix('.json')
WORKER = 'i-0bc32e0dd5683f801'
BATCH_ID = re.compile(r'fresh-(?:\d+|bridge-\d+)\Z')
EXECUTION_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\Z')


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    temp = path.with_name(f'.{path.name}.{uuid4().hex}.tmp')
    try:
        temp.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as body:
        for block in iter(lambda: body.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def clock(value):
    if not isinstance(value, str):
        raise ValueError('Expected an ISO timestamp with timezone')
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('Timestamp must specify its timezone')
    return dt.astimezone(timezone.utc)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


class Blocked(Exception):
    """The job lacks a required input or qualified adapter."""


class Workflow:
    def __init__(self, spec):
        self.spec = spec
        self.stages = spec['stages']
        self.required = {stage: [] for stage in self.stages}
        self.feedback = {stage: [] for stage in self.stages}
        self.conditional = {stage: [] for stage in self.stages}
        seen = set()
        for edge in spec['connections']:
            source, target = edge[:2]
            if source not in self.stages or target not in self.stages or (source, target) in seen:
                raise ValueError(f'Invalid connection {edge}')
            seen.add((source, target))
            kinds = {'feedback': self.feedback, 'conditional': self.conditional, 'required': self.required}
            kind = edge[3] if len(edge) == 4 else 'required'
            kinds[kind][target].append(source)
        self.order(list(self.stages), conditioned=True)

    def order(self, targets, conditioned):
        result, visiting = [], set()

        def visit(stage):
            if stage in result:
                return
            if stage in visiting:
                raise ValueError(f'Same-cutoff cycle at {stage}')
            visiting.add(stage)
            for parent in self.parents(stage, conditioned):
                visit(parent)
            visiting.remove(stage)
            result.append(stage)

        for stage in targets:
            visit(stage)
        return result

    def parents(self, stage, conditioned):
        return self.required[stage] + (self.conditional[stage] if conditioned else [])


@dataclass(frozen=True)
class StageContext:
    run: Path
    output: Path
    cutoff: datetime
    inputs: dict
    feedback: dict
    conditional_input: dict
    model_plan: tuple = ()

    def artifact(self, stage, name):
        source = (self.inputs | self.feedback)[stage]
        artifact = source['receipt']['artifacts'][name]
        path = (source['directory'] / artifact['path']).resolve(strict=True)
        if not path.is_relative_to(source['directory'] / stage) or sha256(path) != artifact['sha256']:
            raise ValueError(f'Artifact checksum mismatch for {stage}/{name}')
        return path


def verified_releases(run, batches=None):
    receipts = []
    for receipt in sorted((run / 'publication').glob('fresh-*-committed.json')):
        info = read(receipt)
        batch = info['batch_id']
        if not BATCH_ID.fullmatch(batch) or receipt.name != f'{batch}-committed.json':
            raise ValueError('Publication receipt and batch ID mismatch')
        if batches is not None and batch not in batches:
            continue
        if info.get('status') != 'committed' or info.get('diagnostic_replay') or not info.get('athena_query_id'):
            continue
        if info['run_id'] != run.name:
            raise ValueError(f'Unexpected run ID in {receipt.name}')
        data = receipt.with_name(f'{batch}.parquet')
        if sha256(data) != info['parquet_sha256']:
            raise ValueError(f'Publication checksum mismatch for {batch}')
        receipts.append({key: info[key] for key in ('batch_id', 'observations', 'athena_query_id', 'parquet_sha256', 'sources')})
    return receipts


def admit_sources(ctx, sample=None):
    assignment = sample['assignment'] if sample is not None else None
    receipts = verified_releases(ctx.run, assignment)
    if not receipts:
        raise Blocked('Waiting for verified publication receipts and matching source Parquet.')
    manifest = {'cutoff': ctx.cutoff.isoformat(), 'releases': receipts}
    if assignment is not None:
        hashes = {r['batch_id']: r['parquet_sha256'] for r in receipts}
        if hashes != {key: batch['parquet_sha256'] for key,batch in assignment.items()}:
            raise ValueError('A release in the saved sample is missing or changed. Assign a new sample.')
        manifest['assignment'] = assignment
        observations = sum(len(batch['observations']) for batch in assignment.values())
        sources = len({source for batch in assignment.values() for source in batch['observations'].values()})
    else:
        observations = sum(r['observations'] for r in receipts)
        sources = len({key for r in receipts for key in r['sources']})
    output = ctx.output / 'source-manifest.json'
    write(output, manifest)
    return {'source_manifest': output}, {'observations': observations, 'sources': sources, 'batches': len(receipts)}


def qualified_availability(row):
    if row['as_of_projection_eligible'] is True and row['clock_basis']:
        try:
            return clock(row['evidence_known_at_utc'])
        except ValueError:
            pass
    return None


def store_point_in_time_evidence(ctx):
    import pyarrow as pa
    import pyarrow.parquet as pq

    manifest = read(ctx.artifact('A', 'source_manifest'))
    assignment = manifest.get('assignment')
    path = ctx.output / 'point-in-time-evidence.parquet'
    temp_path = path.with_suffix('.tmp')
    # The existing output JSON contains assertions generated by earlier jobs.
    # C and later stages own their derived representations under this contract.
    names = ('observation_id', 'source_key', 'batch_id', 'evidence_known_at_utc', 'clock_basis',
             'original_sha256', 'original_uri', 'original_committed_receipt', 'event_group')
    schema = pa.schema([(name, pa.string()) for name in names])
    metrics = {'eligible': 0, 'after_cutoff': 0, 'availability_unverified': 0}
    seen = set()
    try:
        with pq.ParquetWriter(temp_path, schema, compression='snappy') as writer:
            for release in manifest['releases']:
                batch_id = release['batch_id']
                selected = assignment[batch_id]['observations'].copy() if assignment is not None else None
                source = ctx.run / 'publication' / f'{batch_id}.parquet'
                if sha256(source) != release['parquet_sha256']:
                    raise ValueError(f'Source Parquet changed for {batch_id}')
                parquet = pq.ParquetFile(source)
                if parquet.metadata.num_rows != release['observations']:
                    raise ValueError(f'Unexpected row count for {batch_id}')
                for batch in parquet.iter_batches(batch_size=2048, columns=[*names, 'as_of_projection_eligible']):
                    rows = []
                    for row in batch.to_pylist():
                        obs = row['observation_id']
                        if not obs or obs in seen or row['batch_id'] != batch_id:
                            raise ValueError(f'Duplicate or invalid observation in {batch_id}')
                        seen.add(obs)
                        if selected is not None:
                            if obs not in selected:
                                continue
                            if selected.pop(obs) != row['source_key']:
                                raise ValueError(f'Saved sample source differs for {obs}')
                        known = qualified_availability(row)
                        if not known:
                            metrics['availability_unverified'] += 1
                        elif known > ctx.cutoff:
                            metrics['after_cutoff'] += 1
                        else:
                            rows.append({**row, 'evidence_known_at_utc': known.isoformat()})
                    if rows:
                        writer.write_table(pa.Table.from_pylist(rows, schema=schema))
                        metrics['eligible'] += len(rows)
                if selected:
                    raise ValueError(f'Saved sample observations are missing in {batch_id}')
        if assignment is not None and (metrics['availability_unverified'] or metrics['after_cutoff']):
            raise ValueError('A saved sample observation is ineligible at this cutoff')
        if not metrics['eligible']:
            raise Blocked('No observation has a qualified availability timestamp at the requested cutoff.')
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
    return {'evidence': path}, metrics


def load_condition(path, cutoff):
    if path is None:
        return {}
    value = read(path)
    if value.get('kind') not in {'observed', 'hypothetical'} or not value.get('input_id') or 'payload' not in value:
        raise ValueError('Conditional input requires kind, input_id and payload')
    if value['kind'] == 'observed' and clock(value.get('known_at')) > cutoff:
        raise ValueError('Observed input became available after this cutoff')
    if value['kind'] == 'hypothetical' and not value.get('scenario_id'):
        raise ValueError('Hypothetical input requires a scenario ID')
    return value


def next_input(ctx):
    if not ctx.conditional_input:
        raise Blocked('Supply an observed or hypothetical input for this branch.')
    path = ctx.output / 'next-input.json'
    write(path, ctx.conditional_input)
    return {'next_input': path}, {'input_kind': ctx.conditional_input['kind']}


BUILTINS = {'A': admit_sources, 'B': store_point_in_time_evidence, 'N': next_input}


def feedback_for(workflow, run_id, prior, cutoff, scenario, configuration=None, test='A'):
    if not prior:
        return {}
    former = read(prior / 'manifest.json')
    if configuration:
        matches = former.get('configuration_sha256') == configuration['fingerprint'] and former.get('test') == test
        if 'configuration_sha256' not in former:
            matches = any(t.get('execution') == former['execution'] and t.get('test') == test
                          and t.get('workflow_sha256') == former['workflow_sha256']
                          and t.get('configuration_sha256') == configuration['fingerprint']
                          for t in configuration.get('archived_tests', []))
    else:
        matches = former['workflow_sha256'] == sha256(SPEC)
    if (former['run_id'] != run_id or not matches or clock(former['cutoff']) >= cutoff or former['scenario'] != scenario):
        raise ValueError('Feedback requires the same workflow and scenario at a strictly earlier cutoff')
    return {stage: {'receipt': r, 'directory': prior}
            for stage in {source for inputs in workflow.feedback.values() for source in inputs}
            if (p := prior / stage / 'receipt.json').is_file()
            and (r := read(p))['state'] == 'succeeded'
            and r['execution'] == former['execution'] and r['cutoff'] == former['cutoff'] and r['stage'] == stage}


def execute(workflow, run, execution, cutoff, targets, handlers, prior=None, condition=None, runner_version=None,
            configuration=None, test='A', sample_sha256=None):
    if configuration:
        from forecast_configurations import digest
        workflow_hash = digest(workflow.spec)
    else:
        workflow_hash = sha256(SPEC)
    run, execution = run.resolve(), execution.resolve()
    prior = prior.resolve() if prior else None
    condition = condition or {}
    scenario = condition.get('scenario_id') if condition.get('kind') == 'hypothetical' else None
    feedback = feedback_for(workflow, run.name, prior, cutoff, scenario, configuration, test)
    order = workflow.order(targets, conditioned=bool(condition))
    execution.mkdir(parents=True, exist_ok=True)
    with (execution / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest_path = execution / 'manifest.json'
        manifest = {'schema_version': 1, 'run_id': run.name, 'execution': execution.name, 'cutoff': cutoff.isoformat(),
                    'workflow_sha256': workflow_hash, 'runner_sha256': sha256(Path(__file__)),
                    'adapter_sha256': runner_version, 'scenario': scenario, 'order': order,
                    'prior_execution': prior.name if prior else None,
                    'conditional_input_sha256': hashlib.sha256(json.dumps(condition, sort_keys=True).encode()).hexdigest() if condition else None}
        if configuration:
            manifest.update(configuration=configuration['key'], configuration_sha256=configuration['fingerprint'], test=test)
        if sample_sha256 is not None:
            manifest['sample_sha256'] = sample_sha256
        if manifest_path.exists() and read(manifest_path) != manifest:
            raise ValueError('Execution already exists with different parameters. Use a new execution ID.')
        write(manifest_path, manifest)
        results = {}
        for stage in order:
            folder = execution / stage
            folder.mkdir(exist_ok=True)
            path = folder / 'receipt.json'
            parents = workflow.parents(stage, bool(condition))
            earlier = {key: feedback[key] for key in workflow.feedback[stage] if key in feedback}
            previous = read(path) if path.is_file() else {}
            if previous.get('state') == 'succeeded':
                if any(sha256(execution / artifact['path']) != artifact['sha256'] for artifact in previous['artifacts'].values()):
                    raise ValueError(f'Existing output checksum mismatch for stage {stage}')
                results[stage] = previous
                continue
            receipt = {'stage': stage, 'state': 'running', 'execution': execution.name, 'cutoff': cutoff.isoformat(),
                       'inputs': parents, 'earlier_inputs': {key: item['receipt']['execution'] for key,item in earlier.items()},
                       'artifacts': {}, 'metrics': {}}
            parent_outputs = {key: {'receipt': results[key], 'directory': execution} for key in parents}
            try:
                missing = [key for key in parents if results[key]['state'] != 'succeeded']
                if missing:
                    raise Blocked('Waiting for stage ' + ', '.join(missing) + '.')
                if stage not in handlers:
                    raise Blocked('Implementation pending for this stage.')
                running = {**receipt, 'updated_at': now()}
                write(path, running)
                write(execution / 'status.json', {'manifest': manifest, 'jobs': {**results, stage: running}})
                model_plan = tuple((configuration or {}).get('model_plan', {}).get(stage, []))
                artifacts, metrics = handlers[stage](StageContext(run, folder, cutoff, parent_outputs, earlier, condition, model_plan))
                for name, file in artifacts.items():
                    file = file.resolve(strict=True)
                    if not file.is_relative_to(folder) or file == path.resolve():
                        raise ValueError('Output artifacts must be inside the stage directory')
                    receipt['artifacts'][name] = {'path': str(file.relative_to(execution)), 'sha256': sha256(file)}
                if not receipt['artifacts']:
                    raise ValueError('A successful stage requires an output artifact')
                receipt.update(state='succeeded', metrics=metrics)
            except Blocked as e:
                receipt.update(state='blocked', reason=str(e))
            except Exception as e:
                receipt.update(state='failed', reason=f'{type(e).__name__}: {e}')
            receipt['updated_at'] = now()
            write(path, receipt)
            results[stage] = receipt
            write(execution / 'status.json', {'manifest': manifest, 'jobs': results})
            print(json.dumps(receipt), flush=True)
    return results


def main():
    from forecast_configurations import REGISTRY, TEST, select_configuration

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--cutoff', required=True)
    parser.add_argument('--execution', required=True)
    parser.add_argument('--configuration', help='Configuration number or number@revision')
    parser.add_argument('--configuration-registry', type=Path, default=REGISTRY, help=argparse.SUPPRESS)
    parser.add_argument('--expect-configuration-sha256', help=argparse.SUPPRESS)
    parser.add_argument('--test', default='A')
    parser.add_argument('--target', action='append')
    parser.add_argument('--prior')
    parser.add_argument('--conditional-input', type=Path)
    parser.add_argument('--adapter-module')
    parser.add_argument('--plan', action='store_true')
    args = parser.parse_args()
    configuration = select_configuration(args.configuration, args.configuration_registry)
    if args.expect_configuration_sha256 and args.expect_configuration_sha256 != configuration['fingerprint']:
        parser.error('Configuration fingerprint changed before launch')
    workflow = Workflow(configuration['workflow'])
    cutoff = clock(args.cutoff)
    condition = load_condition(args.conditional_input, cutoff)
    targets = args.target or [stage for stage in workflow.stages if condition or stage not in {'N', 'O'}]
    if set(targets) - workflow.stages.keys() or not TEST.fullmatch(args.test):
        parser.error('Invalid test or stage for this configuration')
    if not EXECUTION_ID.fullmatch(args.execution) or (args.prior and not EXECUTION_ID.fullmatch(args.prior)):
        parser.error('Invalid workflow execution ID')
    if args.plan:
        print(json.dumps({'configuration': configuration['key'], 'test': args.test,
                          'order': workflow.order(targets, bool(condition)), 'cutoff': cutoff.isoformat(),
                          'prior_step_dependencies': workflow.feedback}, indent=2))
        return
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip() != WORKER:
        raise SystemExit('Execute workflow stages on m7i')
    handlers = BUILTINS.copy()
    version = None
    if args.adapter_module:
        module = importlib.import_module(args.adapter_module)
        if set(module.STAGES) - workflow.stages.keys() or set(module.STAGES) & BUILTINS.keys():
            parser.error('Adapters must implement known stages without overriding source, evidence or input checks')
        handlers.update(module.STAGES)
        version = sha256(Path(module.__file__))
    base = args.run / 'workflow-executions'
    jobs = execute(workflow, args.run, base / args.execution, cutoff, targets, handlers,
                   prior=base / args.prior if args.prior else None, condition=condition, runner_version=version,
                   configuration=configuration, test=args.test)
    if any(job['state'] == 'failed' for job in jobs.values()):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
