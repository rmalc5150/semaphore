"""Replay committed publisher originals through a loopback model on the EC2 worker."""
import argparse
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
import tarfile

import boto3
from botocore.config import Config

from metadata_profile_worker_controller import BOARD, CONTROLLER_ID, REMOTE_CODE, RUNTIME, remote, worker_connection, WORKER_ID
from metadata_sample50_controller import relay
from news_isic_benchmark import EXPECTED_WEIGHT_SHA, read
from semiotic_sandbox import encoded, sha

ROOT = Path(__file__).resolve().parent
BASE = ROOT/'sandbox/semiotic/news-multipass-2026-12-07'
REMOTE = '/home/ec2-user/semiotic-run/isic-news-benchmark'
WORKER_CMD = ['env', f'LD_LIBRARY_PATH={RUNTIME}/lib64',
              f'PYTHONPATH=/home/ec2-user/semiotic-run/hybrid/packages:{RUNTIME}/packages',
              f'{RUNTIME}/bin/python3.12', f'{REMOTE_CODE}/news_isic_benchmark.py']


def frozen_sources():
    return (BASE/'translation-budget-replay/handoffs/011.json', BASE/'final-replay/handoffs/013.json')


def upload(ssh, path, dest):
    temp = dest + '.staged'
    with path.open('rb') as source:
        digest = sha256(source.read()).hexdigest()
        source.seek(0)
        remote(ssh, ['tee',temp], stdin=source, stdout=sp.DEVNULL, check=True)
    remote(ssh,['bash','-c','set -e; test "$(sha256sum "$1" | cut -d" " -f1)" = "$3"; mv -- "$1" "$2"',
                'bash',temp,dest,digest], check=True)


def stage(ssh, handoff, source, s3, bucket, path):
    doc = json.loads(handoff.read_text())
    doc['entry'] = source
    doc['multipass'] = True
    ids = {row['observation_id'] for batch in doc['frozen']['batches'] for row in batch['observations']}
    if len(ids) != doc['summary']['selected']:
        raise ValueError('non_unique_or_incomplete_handoff')
    job_ids={r['job_id'] for r in doc['frozen']['files']}
    for batch in doc['frozen']['batches']:
        if (len(batch['jobs'])!=1 or batch['jobs'][0] not in job_ids or
                sha(encoded(batch['observations']))!=batch['observations_sha256'] or
                any(r.get('quality_status')!='accepted' for r in batch['observations'])):
            raise ValueError('unverified_committed_handoff')
    partial = path.with_suffix('.partial')
    command = f'test "$(cat {BOARD})" = {WORKER_ID} && exec '+shlex.join([*WORKER_CMD, 'prepare'])
    with partial.open('wb') as output:
        child = sp.Popen([*ssh,command],stdin=sp.PIPE,stdout=output)
        try:
            with tarfile.open(mode='w|',fileobj=child.stdin) as bundle:
                stats = relay(bundle,doc,bucket,s3)
        finally:
            child.stdin.close()
            code = child.wait()
        if code:
            raise RuntimeError('worker extraction failed')
    rows = read(partial)
    if len(rows) != len(ids) or {r['observation_id'] for r in rows} != ids:
        raise ValueError('worker_extraction_id_mismatch')
    partial.replace(path)
    print(source['id'],len(rows),stats,flush=True)
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('output',type=Path)
    p.add_argument('--handoffs', type=Path,nargs=2, default=frozen_sources(), metavar=('FINLIGHT','PEOPLE_RSS'))
    p.add_argument('--prepare-only',action='store_true')
    a = p.parse_args()
    out = a.output.resolve()
    if Path(BOARD).read_text().strip()!=CONTROLLER_ID or not re.fullmatch('[a-z0-9-]+',out.name):
        p.error('use the controller and a lowercase run directory')
    out.mkdir(parents=True, exist_ok=True)
    corpus = out/'verified-article-review.jsonl'
    results = out/'worker-candidates.jsonl'
    target = f'{REMOTE}/{out.name}'
    config = json.loads((ROOT/'config/metadata-engine.json').read_text())
    os.environ.setdefault('AWS_DEFAULT_REGION',config['region'])
    with worker_connection() as ssh:
        remote(ssh,['bash','-c','test "$(cut -d" " -f1 "$1")" = "$2";', 'bash',
                    f'{REMOTE}/model-sha256.txt', EXPECTED_WEIGHT_SHA],check=True)
        upload(ssh,ROOT/'news_isic_benchmark.py',f'{REMOTE_CODE}/news_isic_benchmark.py')
        if not corpus.is_file():
            upload(ssh,ROOT/'config/semiotic-isic-rev5.csv',f'{REMOTE_CODE}/config/semiotic-isic-rev5.csv')
            s3 = boto3.client('s3',region_name=config['region'],config=Config(connect_timeout=5,read_timeout=20))
            rows = []
            entries = ({'id':'011','key':'finlight','profile':1},{'id':'013','key':'people_rss','profile':1})
            for handoff, entry in zip(a.handoffs,entries,strict=True):
                rows.extend(stage(ssh,handoff,entry,s3,config['bucket'],out/f"articles-{entry['id']}.jsonl"))
            if len({r['observation_id'] for r in rows}) != len(rows):
                raise ValueError('duplicated IDs across handoffs')
            with corpus.open('x',encoding='utf-8') as f:
                for row in rows:
                    print(json.dumps(row,ensure_ascii=False),file=f)
        if a.prepare_only:
            return
        remote(ssh,['mkdir','-p',target],check=True)
        upload(ssh,corpus,f'{target}/verified-article-review.jsonl')
        remote(ssh,[*WORKER_CMD,'infer',f'{target}/verified-article-review.jsonl',f'{target}/worker-candidates.jsonl'],check=True)
        partial = results.with_suffix('.partial')
        with partial.open('wb') as f:
            remote(ssh,['cat',f'{target}/worker-candidates.jsonl'],stdout=f,check=True)
        expected = {x['observation_id'] for x in read(corpus)}
        actual = read(partial)
        if len(actual)!=len(expected) or {x['observation_id'] for x in actual}!=expected:
            raise ValueError('inference_result_IDs_mismatch')
        partial.replace(results)


if __name__=='__main__':
    main()
