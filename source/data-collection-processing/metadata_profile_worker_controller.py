"""Run a v1.1 sandbox job on the semiotic EC2 worker and import owner skips here."""
from argparse import ArgumentParser, REMAINDER
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
from tempfile import TemporaryDirectory, TemporaryFile

from metadata_original_review import CONTROLLER_ID, CONTROLLER_QUEUE, resolve_archive_checks, update_queue

WORKER_ID = 'i-0bc32e0dd5683f801'
WORKER_HOST = 'ec2-user@172.31.44.203'
WORKER_AZ = 'us-east-1d'
REMOTE_ROOT = '/home/ec2-user/semiotic-run/v11-replay-2026-12-02'
REMOTE_CODE = REMOTE_ROOT + '/data-collection-processing'
REMOTE_RUNS = REMOTE_ROOT + '/controller-runs'
RUNTIME = '/home/ec2-user/semiotic-run/runtime'
HOST_KEYS = CONTROLLER_QUEUE / 'semiotic-worker-known-hosts'
BOARD = '/sys/devices/virtual/dmi/id/board_asset_tag'


@contextmanager
def worker_connection():
    base = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-o', 'StrictHostKeyChecking=yes',
            '-o', f'UserKnownHostsFile={HOST_KEYS}']
    if control := os.environ.get('OPTIMA_SEMIOTIC_SSH_CONTROL_PATH'):
        yield [*base, '-S', control, WORKER_HOST]
        return
    with TemporaryDirectory(prefix='optima-semiotic-ssh-') as name:
        root = Path(name)
        identity, socket = root/'worker-key', root/'worker-control'
        sp.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(identity)], check=True)
        sp.run(['aws','ec2-instance-connect','send-ssh-public-key','--region','us-east-1',
                '--availability-zone',WORKER_AZ,'--instance-id',WORKER_ID,'--instance-os-user','ec2-user',
                '--ssh-public-key',f'file://{identity}.pub'], check=True, stdout=sp.DEVNULL)
        sp.run([*base,'-i',str(identity),'-o','IdentitiesOnly=yes','-M','-S',str(socket),'-fN',WORKER_HOST], check=True)
        try:
            yield [*base,'-S',str(socket),WORKER_HOST]
        finally:
            sp.run([*base,'-S',str(socket),'-O','exit',WORKER_HOST], check=False, stderr=sp.DEVNULL)


def remote(ssh, argv, **kwargs):
    prefix = f'test "$(cat {BOARD})" = {WORKER_ID} && '
    return sp.run([*ssh, prefix + shlex.join(argv)], **kwargs)


def import_remote_outbox(ssh, outbox):
    # Read a complete successful SSH transfer before committing anything to the canonical queue.
    with TemporaryFile(mode='w+', encoding='utf-8') as stream:
        remote(ssh, ['cat','--',outbox], stdout=stream, check=True)
        stream.seek(0)
        entries = list(resolve_archive_checks(json.loads(line) for line in stream if line.strip()))
        return update_queue(CONTROLLER_QUEUE, entries)


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['run','sync'])
    p.add_argument('mode', choices=['committed','audit'])
    p.add_argument('run_id')
    p.add_argument('worker_args', nargs=REMAINDER)
    a = p.parse_args()
    if Path(BOARD).read_text().strip()!=CONTROLLER_ID:
        p.error('launch this command on the controller')
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}', a.run_id):
        p.error('invalid run ID')
    if a.action=='sync' and a.worker_args:
        p.error('sync does not take worker arguments')
    if a.action=='run' and a.mode=='committed' and not any(
            x=='--committed-handoff' or x.startswith('--committed-handoff=') for x in a.worker_args):
        p.error('committed mode requires --committed-handoff')
    if any(x.split('=',1)[0] in {'--output','--original-review-outbox','--manifest'} for x in a.worker_args):
        p.error('the controller manages worker output paths')
    name = a.mode + '-' + a.run_id
    parent = f'{REMOTE_RUNS}/{name}'
    if a.mode=='committed':
        script, output, outbox = 'metadata_profile_runner.py', f'{parent}/output.json', f'{parent}/original-review.jsonl'
        args = ['--output',output,'--original-review-outbox',outbox]
    else:
        script, output, outbox = 'metadata_profile_sample_audit.py', f'{parent}/output', f'{parent}/output/original-review.jsonl'
        args = ['--output',output]
    with worker_connection() as ssh:
        status = 0
        if a.action=='run':
            remote(ssh, ['mkdir','-p',REMOTE_RUNS], check=True)
            remote(ssh, ['mkdir',parent], check=True)
            command = ['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64', 'OPTIMA_SANDBOX_ORIGINAL_MIB=64',
                       f'PYTHONPATH={REMOTE_ROOT}/ilostat-rdata-packages:{REMOTE_ROOT}/parser-packages:{RUNTIME}/packages',
                       f'{RUNTIME}/bin/python3.12',f'{REMOTE_CODE}/{script}', *args, *a.worker_args]
            status = remote(ssh,['bash','-c',f'cd {shlex.quote(REMOTE_CODE)} && exec {shlex.join(command)}']).returncode
        # Import even after a failed job if it had already emitted owner skips.
        counts = import_remote_outbox(ssh, outbox)
    print(json.dumps({'worker_output':output,'controller_queue':str(CONTROLLER_QUEUE/'owner-review.tsv'),
                      'owner_status_counts':counts,'worker_exit_status':status}))
    return status


if __name__=='__main__':
    raise SystemExit(main())
