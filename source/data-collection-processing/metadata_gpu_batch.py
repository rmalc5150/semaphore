"""Run an ad hoc parsed metadata job from Semaphore via a private GPU tunnel."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from urllib.request import urlopen

SEMAPHORE = 'i-0bc32e0dd5683f801'
HOME = Path('/home/ec2-user/semiotic-run')
SSH_CONFIG = HOME / 'gpu-metadata' / 'ssh.conf'
PORT = 18087
MODEL = 'optima-isic-qwen35-4b'
WEIGHTS = 'b252c5610a42ca82d20fe2a12813e9d069eed89292907e26c783eeb0bc961bc7'


def digest(path):
    checksum = sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


def gpu_ready():
    with urlopen(f'http://127.0.0.1:{PORT}/health', timeout=5) as reply:
        if json.load(reply).get('status')!='ok':
            return False
    with urlopen(f'http://127.0.0.1:{PORT}/v1/models', timeout=5) as reply:
        return any(item['id'] == MODEL for item in json.load(reply)['data'])


@contextmanager
def tunnel():
    if not SSH_CONFIG.is_file():
        raise ValueError('The private GPU worker has not been provisioned')
    command = ['ssh', '-F', str(SSH_CONFIG), '-NT', '-L', f'127.0.0.1:{PORT}:127.0.0.1:{PORT}', 'metadata-gpu']
    with SSH_CONFIG.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with subprocess.Popen(command) as ssh:
            try:
                ready = False
                deadline = time.monotonic() + 480
                while time.monotonic() < deadline:
                    try:
                        if ssh.poll() is not None:
                            break
                        if gpu_ready():
                            ready = True
                            break
                    except OSError:
                        pass
                    time.sleep(1)
                if ssh.poll() is not None or not ready:
                    raise ValueError('The private GPU model could not be reached. Start the Spot worker and retry this job.')
                yield
            finally:
                if ssh.poll() is None:
                    ssh.terminate()
                    ssh.wait(timeout=10)


def prepare(profile):
    from news_isic_benchmark import local_request, taxonomy
    from jsonschema import ValidationError

    if profile == 'news':
        import news_isic_benchmark
        import news_joint_model
        from news_shared_entity_model import inspect_shared
        from semiotic_specialists import Language

        categories, guide, taxonomy_sha = taxonomy()
        assets = HOME / 'hybrid/assets'
        language_score = Language(assets).language_score

        def tag(row):
            return inspect_shared(row, MODEL, PORT, categories, guide, language_score)

        return tag, {'taxonomy':taxonomy_sha, 'language_detector':digest(assets/'lid.176.ftz'),
                     'code':[digest(Path(path)) for path in (news_isic_benchmark.__file__,news_joint_model.__file__,
                                                              inspect_shared.__code__.co_filename)]}

    from semiotic_language import PROMPT, PROMPT_VERSION, analyze_chunk

    def tag(row):
        tokens = local_request('/tokenize', {'content': PROMPT + '\n' + row['text']}, PORT)['tokens']
        if len(tokens) > 10000:
            return {'status':'not_run_passage_exceeds_context', 'prefill_tokens_estimate':len(tokens)}
        try:
            return analyze_chunk(row, MODEL, PORT, record_invalid=True, timeout=145)
        except (ValidationError, ValueError) as error:
            return {'status':'model_response_rejected', 'error_type':type(error).__name__}

    return tag, {'prompt':PROMPT_VERSION,'code':digest(Path(analyze_chunk.__code__.co_filename))}


def read_rows(path):
    with path.open(encoding='utf-8') as stream:
        for number,line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get('observation_id'), str) or not row['observation_id']:
                    raise ValueError('observation_id must be a nonempty string')
            except ValueError as error:
                raise ValueError(f'{path.name}, line {number}: {error}') from error
            yield number,row


def execute(path, directory, profile, parallel, tag, basis, check_connection):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    checkpoint = sqlite3.connect(directory / 'checkpoint.sqlite')
    try:
        with checkpoint:
            checkpoint.execute('CREATE TABLE IF NOT EXISTS manifest (id INTEGER PRIMARY KEY CHECK (id = 1), spec TEXT NOT NULL)')
            checkpoint.execute('CREATE TABLE IF NOT EXISTS result (line INTEGER PRIMARY KEY, body TEXT NOT NULL)')
            spec = json.dumps({'input_sha256':digest(path), 'profile':profile, 'model':MODEL,
                               'weights_sha256':WEIGHTS, 'basis':basis},sort_keys=True)
            checkpoint.execute('INSERT OR IGNORE INTO manifest VALUES (1, ?)', (spec,))
            if checkpoint.execute('SELECT spec FROM manifest').fetchone()[0] != spec:
                raise ValueError('This job directory belongs to a different input or model configuration.')
        pending = ((number,row) for number,row in read_rows(path)
                   if not checkpoint.execute('SELECT 1 FROM result WHERE line=?',(number,)).fetchone())
        done = checkpoint.execute('SELECT COUNT(*) FROM result').fetchone()[0]
        print(f'Resuming with {done} checkpointed rows', flush=True)
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            while group := list(islice(pending, parallel)):
                outcomes = [pool.submit(tag, row) for _,row in group]
                for (number,row),future in zip(group,outcomes):
                    result = future.result()
                    statuses = {result.get(field) for field in ('status','semiotic_call_status','isic_call_status') if field in result}
                    failed = {'rejected_or_failed','model_response_rejected','no_validated_model_fields'}
                    if (not statuses or statuses & failed) and not check_connection():
                        raise OSError('GPU worker interrupted. Retry this job with the same directory.')
                    record = {'input_line':number,'observation_id':row['observation_id'],'source_key':row.get('source_key'),
                              'artifact_sha256':row.get('artifact_sha256'),'input_chunk_id':row.get('id') if profile=='passage' else None,
                              'profile':profile,'model':MODEL,'weights_sha256':WEIGHTS,'result':result}
                    with checkpoint:
                        checkpoint.execute('INSERT INTO result VALUES (?, ?)', (number,json.dumps(record,ensure_ascii=False)))
                    done += 1
                print(f'Checkpointed {done} rows', flush=True)
        partial = directory / '.results.jsonl.part'
        with partial.open('w',encoding='utf-8') as out:
            for body, in checkpoint.execute('SELECT body FROM result ORDER BY line'):
                out.write(body+'\n')
        partial.replace(directory / 'results.jsonl')
    finally:
        checkpoint.close()


def main():
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip() != SEMAPHORE:
        raise SystemExit('Submit GPU metadata jobs from Semaphore.')
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input',type=Path,help='UTF-8 JSONL containing admitted articles or parsed passages')
    parser.add_argument('job_directory',type=Path)
    parser.add_argument('--profile',choices=['news','passage'],required=True)
    parser.add_argument('--parallel',choices=[1,2],type=int,default=2)
    args = parser.parse_args()
    try:
        if not args.input.is_file():
            raise ValueError('The parsed input file is missing.')
        tag,basis = prepare(args.profile)
        with tunnel():
            execute(args.input,args.job_directory,args.profile,args.parallel,tag,basis,gpu_ready)
    except (ValueError,OSError) as error:
        raise SystemExit(str(error)) from error


if __name__ == '__main__':
    main()
