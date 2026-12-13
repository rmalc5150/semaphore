"""Run the forecast workflow on m7i using verified publication receipts."""
import argparse
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from hashlib import sha256
from pathlib import Path
import json
import subprocess
from tempfile import TemporaryDirectory

from forecast30_controller import DEST, OUT, ROOT, RUNTIME, put, remote, worker_connection
from forecast_configurations import TEST, select_configuration
from forecast_workflow import EXECUTION_ID, SPEC, Workflow, clock, now, write


def mirror_status(ssh, execution):
    path = f'workflow-executions/{execution}/status.json'
    reply = remote(ssh, ['cat', f'{DEST}/{path}'], capture_output=True, check=False, timeout=10)
    if reply.returncode:
        return None
    status = json.loads(reply.stdout)
    if status['manifest']['execution'] != execution:
        raise ValueError('Worker returned a different execution ID')
    local = OUT / path
    local.parent.mkdir(parents=True, exist_ok=True)
    write(local, status)
    return status


def mirror_evaluation(ssh, execution, status):
    job = status['jobs'].get('R', {})
    evaluation = job.get('artifacts', {}).get('evaluation')
    if job.get('state') != 'succeeded' or not evaluation:
        return
    if evaluation['path'] != 'R/evaluation.json':
        raise ValueError('Stage R must publish the evaluation at R/evaluation.json')
    file = f'{DEST}/workflow-executions/{execution}/{evaluation["path"]}'
    size = remote(ssh, ['stat', '-c', '%s', file], capture_output=True, check=True, timeout=10)
    if int(size.stdout) > 512 * 1024:
        raise ValueError('Evaluation artifact exceeds the dashboard report size limit')
    body = remote(ssh, ['cat', file], capture_output=True, check=True, timeout=10).stdout
    if sha256(body).hexdigest() != evaluation['sha256']:
        raise ValueError('Evaluation artifact hash does not match the workflow receipt')
    json.loads(body)
    path = OUT / 'workflow-executions' / execution / 'R' / 'evaluation.json'
    path.parent.mkdir(exist_ok=True)
    draft = path.with_suffix('.part')
    draft.write_bytes(body)
    draft.replace(path)


def launch(args, configuration):
    with worker_connection() as ssh:
        for name in (SPEC.name, 'forecast_workflow.py', 'forecast_configurations.py'):
            put(ssh, ROOT / name)
        config_name = f'workflow-configuration-{args.execution}.json'
        with TemporaryDirectory(prefix='forecast-configuration-') as scratch:
            config_path = Path(scratch) / config_name
            write(config_path, {'default': configuration['key'], 'configurations': [configuration]})
            put(ssh, config_path)
        for receipt in sorted((OUT / 'publication').glob('fresh-*-committed.json')):
            put(ssh, receipt, f'publication/{receipt.name}')
        cmd = [*RUNTIME, f'{DEST}/forecast_workflow.py', DEST, '--execution', args.execution, '--cutoff', args.cutoff,
               '--configuration', configuration['key'], '--expect-configuration-sha256', configuration['fingerprint'],
               '--configuration-registry', f'{DEST}/{config_name}', '--test', args.test]
        for target in args.target or []:
            cmd.extend(['--target', target])
        if args.prior:
            cmd.extend(['--prior', args.prior])
        if args.conditional_input:
            name = f'workflow-input-{args.execution}.json'
            put(ssh, args.conditional_input, name)
            cmd.extend(['--conditional-input', f'{DEST}/{name}'])
        if args.adapter:
            module = args.adapter.stem
            if not module.isidentifier() or args.adapter.suffix != '.py' or module == 'forecast_workflow':
                raise ValueError('Provide a Python adapter file with a distinct module name')
            name = f'workflow_adapter_{args.execution.replace("-", "_")}.py'
            put(ssh, args.adapter, name)
            cmd.extend(['--adapter-module', Path(name).stem])
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(remote, ssh, cmd, stdout=subprocess.DEVNULL, check=False)
            while True:
                try:
                    result = worker.result(timeout=4)
                except TimeoutError:
                    mirror_status(ssh, args.execution)
                    continue
                status = mirror_status(ssh, args.execution)
                if status:
                    print(json.dumps({k: {'state': j['state'], 'metrics': j['metrics'], 'reason': j.get('reason')}
                                      for k, j in status['jobs'].items()}, indent=2), flush=True)
                if result.returncode:
                    raise SystemExit(result.returncode)
                if not status:
                    raise RuntimeError('Worker finished without publishing job status')
                mirror_evaluation(ssh, args.execution, status)
                return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execution', required=True)
    parser.add_argument('--cutoff', default=now())
    parser.add_argument('--configuration', help='Configuration number or number@revision')
    parser.add_argument('--test', default='A')
    parser.add_argument('--target', action='append')
    parser.add_argument('--prior')
    parser.add_argument('--conditional-input', type=Path)
    parser.add_argument('--adapter', type=Path)
    args = parser.parse_args()
    if not EXECUTION_ID.fullmatch(args.execution) or (args.prior and not EXECUTION_ID.fullmatch(args.prior)):
        parser.error('Invalid workflow execution ID')
    configuration = select_configuration(args.configuration)
    workflow = Workflow(configuration['workflow'])
    if set(args.target or []) - workflow.stages.keys() or not TEST.fullmatch(args.test):
        parser.error('Invalid test or target for this configuration')
    clock(args.cutoff)
    launch(args, configuration)


if __name__ == '__main__':
    main()
