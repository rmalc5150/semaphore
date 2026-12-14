"""Read committed production batches through the controller's AWS role."""
import argparse
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from itertools import islice
import json
from pathlib import Path
import re
from threading import BoundedSemaphore
from urllib.parse import parse_qs, unquote, urlsplit
from zipfile import ZipFile

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from pymysql import MySQLError

from daily_athena_routes import plan_routes, verified_publisher
from metadata_publication_report import write_atomic
from forecast_bridge_worker import MAX_ORIGINAL, ref_tuple, walk

INVENTORY = Path(__file__).resolve().parents[1] / 'state/forecast-dashboard/datapoints.json'
PORT = 8797
PREFIX = 'research-data/athena-committed/'
MAX_MANIFEST = 32 * 1024 * 1024
PAGE_BYTES = 1024 * 1024
PAGE_RECORDS = 20
ORIGINAL_BUDGET = 16 * 1024 * 1024


def settings():
    from constellation.control import settings as control_settings
    return control_settings()['bucket']


def client():
    return boto3.client('s3', region_name='us-east-1', config=Config(
        connect_timeout=4, read_timeout=8, retries={'total_max_attempts': 2}))


def refresh_inventory(s3, bucket):
    with s3.get_object(Bucket=bucket, Key=PREFIX+'latest-report.json')['Body'] as body:
        report = verified_publisher(s3, bucket, json.load(body))
    proofs = plan_routes(report, {}, report['finished_at'][:10])[0]
    sources = defaultdict(list)
    for proof in proofs.values():
        if proof['status'] == 'verified':
            source, dataset, digest = (proof[key] for key in ('source', 'dataset', 'manifest_sha256'))
            sources[source].append({'dataset': dataset, 'rows': proof['records'], 'sha256': digest,
                                    'manifest_key': f'{PREFIX}manifests/{source}/{dataset}/{digest}/files.txt'})
    catalogue = {'bucket': bucket, 'verified_at': report['finished_at'], 'sources': dict(sources),
                 'rows': sum(p['rows'] for datasets in sources.values() for p in datasets),
                 'partitions': sum(map(len, sources.values()))}
    if not catalogue['partitions']:
        raise ValueError('No committed dataset manifests were verified')
    write_atomic(INVENTORY, json.dumps(catalogue, separators=(',', ':'))+'\n')
    return catalogue


class Archive:
    def __init__(self, s3, bucket):
        self.s3, self.bucket = s3, bucket

    @lru_cache(maxsize=4)
    def manifests(self, source, dataset, key, digest):
        with self.s3.get_object(Bucket=self.bucket, Key=key)['Body'] as body:
            content = body.read(MAX_MANIFEST + 1)
        if len(content) > MAX_MANIFEST or sha256(content).hexdigest() != digest:
            raise ValueError('The batch manifest could not be verified.')
        stem = f's3://{self.bucket}/research-data/raw/source={source}/dataset={dataset}/'
        targets = content.decode('utf-8').splitlines()
        if any(not item.startswith(stem) or not item.endswith('.jsonl') for item in targets):
            raise ValueError('The manifest contains an unsupported batch format.')
        return [item.removeprefix(f's3://{self.bucket}/') for item in targets]

    def page(self, source, dataset, digest, batch, offset):
        catalogue = json.loads(INVENTORY.read_text())
        match = next((part for part in catalogue['sources'].get(source, [])
                      if part['dataset'] == dataset and part['sha256'] == digest), None)
        if match is None:
            raise ValueError('Select a verified dataset from the current inventory.')
        files = self.manifests(source, dataset, match['manifest_key'], digest)
        if not 1 <= batch <= len(files) or offset < 0:
            raise ValueError('The batch number or record offset is outside the dataset.')
        key = files[batch-1]
        result = self.s3.get_object(Bucket=self.bucket, Key=key, Range=f'bytes={offset}-{offset+PAGE_BYTES-1}')
        with result['Body'] as body:
            chunk = body.read(PAGE_BYTES+1)
        total = int(result['ContentRange'].rsplit('/', 1)[1])
        lines = chunk.splitlines(keepends=True)
        if offset+len(chunk)<total and lines and not lines[-1].endswith(b'\n'):
            lines.pop()
        if not lines:
            raise ValueError('This record exceeds the preview size. Open its batch in S3.')
        return match, key, len(files), total, lines[:PAGE_RECORDS]

    def records(self, source, dataset, digest, batch, offset):
        _, key, batch_count, total, lines = self.page(source, dataset, digest, batch, offset)
        records = []
        position = offset
        for line in lines:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError('Unsupported record format.')
            preview = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            records.append({'id': str(row.get('source_record_id') or row.get('observation_id') or row.get('record_id') or '')[:300],
                            'date': str(row.get('source_published_at') or row.get('event_at') or row.get('ingested_at') or '')[:100],
                            'preview': preview[:16000], 'truncated': len(preview)>16000,
                            'offset':position, 'row_sha256':sha256(line).hexdigest()})
            position += len(line)
        return {'records':records, 'next_offset':position if position<total else None, 'batch_count':batch_count,
                'batch_key':key, 'bucket':self.bucket}

    def metadata_input(self, source, dataset, digest, batch, offset, row_sha256):
        manifest, key, _, _, lines = self.page(source, dataset, digest, batch, offset)
        if sha256(lines[0]).hexdigest() != row_sha256:
            raise ValueError('The selected datapoint changed. Browse the stored batch again.')
        row = json.loads(lines[0])
        if row.get('source', row.get('source_key')) != source or row.get('dataset') != dataset:
            raise ValueError('Selected datapoint does not belong to the requested source and dataset.')
        contract = source_contract(source, dataset)
        bundle, refs, fetched, notes = BytesIO(), [], set(), []
        remaining = ORIGINAL_BUDGET
        with ZipFile(bundle, 'w') as archive:
            for ref in islice(walk(row), 8):
                binding = ref_tuple(ref)
                if not binding or ref.get('representation'):
                    continue
                checksum, uri = binding
                path = unquote(urlsplit(uri).path.lstrip('/'))
                if urlsplit(uri).netloc != self.bucket or '..' in path.split('/'):
                    continue
                if checksum not in fetched:
                    try:
                        response = self.s3.get_object(Bucket=self.bucket, Key=path)
                        with response['Body'] as body:
                            limit = min(MAX_ORIGINAL, remaining)
                            if response['ContentLength'] > limit:
                                notes.append('original_exceeds_batch_byte_limit')
                                continue
                            raw = body.read(limit+1)
                    except ClientError as error:
                        code = error.response['Error']['Code']
                        notes.append('archive_object_missing' if code in {'NoSuchKey','404','NotFound'} else 'archive_read_failed')
                        continue
                    if len(raw) > limit:
                        notes.append('original_exceeds_batch_byte_limit')
                        continue
                    if sha256(raw).hexdigest() != checksum:
                        notes.append('archive_checksum_mismatch')
                        continue
                    archive.writestr(checksum,raw)
                    remaining -= len(raw)
                    fetched.add(checksum)
                safe = {**ref, 'key':path, 's3_uri':uri, 'sha256':checksum}
                if safe not in refs:
                    refs.append(safe)
            receipt = {'collector_object':f's3://{self.bucket}/{key}', 'row_sha256':row_sha256,
                       'manifest_uri':f's3://{self.bucket}/{manifest["manifest_key"]}', 'manifest_sha256':digest}
            archive.writestr('selection.json',json.dumps({'record':row,'contract':contract,'refs':refs,
                                                         'notes':sorted(set(notes)), 'receipt':receipt}))
        return bundle.getvalue()


@lru_cache(maxsize=96)
def registered_contract(source, window):
    from metadata_engine.runtime_db import Database, fingerprint

    config = json.loads((INVENTORY.parents[2]/'config/metadata-engine.json').read_text())
    with Database(config).tx() as cursor:
        cursor.execute('START TRANSACTION READ ONLY')
        cursor.execute('''SELECT s.contract_json,s.contract_sha256 FROM engine_sources e
                          JOIN source_contracts s ON s.source_key=e.source_key AND s.contract_version=e.contract_version
                          WHERE e.source_key=%s''',(source,))
        proof=cursor.fetchone()
    if not proof:
        return None
    contract=json.loads(proof['contract_json'])
    if fingerprint(contract)!=proof['contract_sha256']:
        raise ValueError('Registered source contract checksum mismatch.')
    return contract


def source_contract(source, dataset):
    from time import time

    contract = registered_contract(source, int(time()//300))
    if not contract or dataset not in contract.get('datasets',[]):
        raise ValueError('This source and dataset have no registered original-evidence contract.')
    return contract


def serve():
    archive = Archive(client(), settings())
    slots = BoundedSemaphore(3)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            status = 200
            mime = 'application/json; charset=utf-8'
            if url.path not in {'/records','/metadata-input'} or len(self.path)>1000:
                status, result = 404, {'error':'Unknown record request.'}
            elif not slots.acquire(blocking=False):
                status, result = 503, {'error':'The record reader is busy. Try again shortly.'}
            else:
                try:
                    p = parse_qs(url.query)
                    args=(p['source'][0],p['dataset'][0],p['digest'][0],
                          int(p.get('batch',['1'])[0]),int(p.get('offset',['0'])[0]))
                    if url.path == '/records':
                        result = archive.records(*args)
                    else:
                        digest=p['row_sha256'][0]
                        if not re.fullmatch('[a-f0-9]{64}',digest):
                            raise ValueError('A verified datapoint checksum is required.')
                        result=archive.metadata_input(*args,digest)
                        mime='application/zip'
                except (KeyError, ValueError, UnicodeError) as error:
                    status, result = 400, {'error':str(error)[:200]}
                except (ClientError, MySQLError, OSError):
                    status, result = 503, {'error':'The archived batch could not be read.'}
                finally:
                    slots.release()
            response = result if isinstance(result,bytes) else json.dumps(result, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_):
            pass

    ThreadingHTTPServer(('127.0.0.1',PORT),Handler).serve_forever()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--refresh',action='store_true')
    if parser.parse_args().refresh:
        result=refresh_inventory(client(),settings())
        print(json.dumps({key:result[key] for key in ('rows','partitions','verified_at')}))
    else:
        serve()
