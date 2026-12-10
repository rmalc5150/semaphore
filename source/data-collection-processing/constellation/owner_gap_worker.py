"""Archive owner-supplied originals for specific historical gaps without publishing metadata."""
import argparse
import base64
from datetime import date, datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlsplit

from constellation.gap_worker_inventory import SHELVED
from source_pauses import is_paused

ROOT = Path('/home/ec2-user/historical-gap-worker')
BLOCK = 1024 * 1024
S3_SINGLE_PUT_MAX = 5 * 1024**3
HEX_ID = re.compile(r'[0-9a-f]{20}')
HEX_SHA = re.compile(r'[0-9a-f]{64}')
SECRET_PARAM = re.compile(
    r'(api.?key|access.?key|credential|password|secret|security.?token|token|signature|authorization|cookie|session|^code$)',
    re.I,
)


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile('w', dir=path.parent, delete=False) as handle:
        staging = Path(handle.name)
        json.dump(value, handle, sort_keys=True, indent=2)
        handle.write('\n')
    staging.replace(path)


def tasks(root):
    return {job['job_id']: job for job in json.loads((root/'queue.json').read_text())['jobs']}


def validate_url(value):
    u = urlsplit(value)
    if (u.scheme != 'https' or not u.hostname or u.username or u.password or u.port not in (None, 443)
            or u.fragment or len(value) > 2048
            or any(SECRET_PARAM.search(k) for k, _ in parse_qsl(u.query))):
        raise ValueError('Use a public HTTPS citation URL without credentials or signed parameters')
    return value


def hash_stream(handle, output=None):
    digest = hashlib.sha256()
    size = 0
    first = b''
    for block in iter(lambda: handle.read(BLOCK), b''):
        if not size:
            first = block[:16384].lower()
        size += len(block)
        if size > S3_SINGLE_PUT_MAX:
            raise ValueError('This exceeds the S3 single-request limit. Use the existing bulk archive intake for this file.')
        digest.update(block)
        if output:
            output.write(block)
    if not size or any(x in first for x in (b'<title>access denied', b'captcha challenge', b'cf-chl-')):
        raise ValueError('Expected original bytes, not an empty object or an access-block page')
    return digest.hexdigest(), size


def enqueue(root, job, file, source_url, start, end, publication_date, note):
    original = Path(file)
    if not original.is_file() or not note.strip():
        raise ValueError('Provide an original local file and a short provenance note')
    if job['source'] in SHELVED or is_paused(job['source']):
        raise ValueError('This provider is paused')
    if not (date.fromisoformat(job['start']) <= start < end <= date.fromisoformat(job['end_exclusive'])):
        raise ValueError('Declare only the portion of the gap this original is intended to cover')
    if publication_date and publication_date > datetime.now(timezone.utc).date():
        raise ValueError('Publication date is in the future')
    source_url = validate_url(source_url)
    (root/'inputs').mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = None
    try:
        with original.open('rb') as handle, NamedTemporaryFile('wb', dir=root/'inputs', delete=False) as out:
            tmp = Path(out.name)
            digest, size = hash_stream(handle, out)
        info = {'job_id': job['job_id'], 'source': job['source'], 'source_url': source_url,
                'source_inventory_id': job['id'], 'sha256': digest, 'bytes': size,
                'declared_start': str(start), 'declared_end_exclusive': str(end),
                'publisher_publication_date': str(publication_date) if publication_date else None,
                'owner_note': note.strip(), 'original_filename': original.name}
        identity = hashlib.sha256(json.dumps(info, sort_keys=True).encode()).hexdigest()
        info.update(submission_id=identity, submitted_at=now(), attempts=0)
        with (root/'submit.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if (root/'receipts'/f'{identity}.json').exists() or (root/'inbox'/f'{identity}.json').exists():
                return identity
            tmp.replace(root/'inputs'/f'{identity}.bin')
            write_json(root/'inbox'/f'{identity}.json', info)
        return identity
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def archive(control, path, info, job):
    from botocore.exceptions import ClientError
    from constellation.worker import put_verified

    bucket = control.config['bucket']
    prefix = control.config['prefix'] + '/owner-gap-worker/v1'
    raw_key = f"{prefix}/raw/{job['id']}/{info['sha256']}"
    wanted = base64.b64encode(bytes.fromhex(info['sha256'])).decode()
    with path.open('rb') as body:
        digest, size = hash_stream(body)
        if (digest, size) != (info['sha256'], info['bytes']):
            raise ValueError('Local original no longer matches the submitted checksum')
        body.seek(0)
        try:
            r = control.s3.put_object(Bucket=bucket, Key=raw_key, Body=body, ContentLength=size,
                                      ContentType='application/octet-stream', ServerSideEncryption='AES256',
                                      ChecksumSHA256=wanted, IfNoneMatch='*')
            confirmed = r.get('ChecksumSHA256')
        except ClientError as error:
            if error.response['Error']['Code'] not in ('412','PreconditionFailed'):
                raise
            confirmed = None
    if confirmed and confirmed != wanted:
        raise ValueError('Archive write checksum disagrees with the original')
    if not confirmed:
        r = control.s3.head_object(Bucket=bucket, Key=raw_key, ChecksumMode='ENABLED')
        if r.get('ContentLength') != size or r.get('ChecksumSHA256') != wanted:
            raise ValueError('Retained original could not be checksum-verified')
    fields = {k:v for k,v in info.items() if k not in ('attempts','retry_after','error')}
    receipt = {**fields,'gap_scope':job['scope'],'gap_start':job['start'],'gap_end_exclusive':job['end_exclusive'],
               'raw_s3_uri':'s3://'+bucket+'/'+raw_key,'status':'original_archived_coverage_review_required',
               'verified_checksum':True,'scope_complete':False,'metadata_published':False}
    receipt_key = f"{prefix}/receipts/{info['submission_id']}.json"
    wire = json.dumps(receipt, sort_keys=True).encode()
    ref = put_verified(control, receipt_key, wire, 'application/json')
    return {**receipt, 'receipt_uri':ref['uri']}


def run(root, limit=3):
    from constellation.control import Control

    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root/'worker.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        plan = tasks(root)
        count = 0
        control = None
        for inpath in sorted((root/'inbox').glob('*.json')):
            if count >= limit:
                break
            try:
                info = json.loads(inpath.read_text())
                job_id, identity = info['job_id'], info['submission_id']
                if (not HEX_ID.fullmatch(job_id) or not HEX_SHA.fullmatch(identity)
                        or not HEX_SHA.fullmatch(info['sha256']) or inpath.stem != identity):
                    raise ValueError('Malformed gap submission identity')
            except (KeyError, TypeError, ValueError, OSError) as err:
                print(json.dumps({'status':'invalid_submission','code':type(err).__name__}),flush=True)
                continue
            job = plan.get(job_id)
            if (not job or job['source'] != info['source'] or is_paused(info['source'])
                    or info['source'] in SHELVED or info.get('attempts',0) >= 3
                    or info.get('retry_after','') > now()):
                continue
            receipt_path = root/'receipts'/f'{identity}.json'
            path = root/'inputs'/f'{identity}.bin'
            if receipt_path.is_file():
                path.unlink(missing_ok=True)
                inpath.unlink(missing_ok=True)
                continue
            count += 1
            try:
                validate_url(info['source_url'])
                start = date.fromisoformat(info['declared_start'])
                end = date.fromisoformat(info['declared_end_exclusive'])
                if not date.fromisoformat(job['start']) <= start < end <= date.fromisoformat(job['end_exclusive']):
                    raise ValueError('Declared range is no longer in the current reviewed gap')
                if path.is_symlink():
                    raise ValueError('Expected an original file, not a symbolic link')
                control = control or Control()
                receipt = archive(control,path,info,job)
                write_json(receipt_path,receipt)
                inpath.unlink()
                path.unlink(missing_ok=True)
                print(json.dumps({'status':receipt['status'],'job_id':job_id,'receipt_uri':receipt['receipt_uri']}),flush=True)
            except Exception as err:
                info['attempts'] = info.get('attempts',0)+1
                info['retry_after'] = (datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()
                info['error'] = type(err).__name__
                write_json(inpath,info)
                print(json.dumps({'status':'repair_required' if info['attempts']>=3 else 'retry_pending',
                                  'job_id':job_id,'error':info['error']}),flush=True)
        return count


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=ROOT)
    sub = p.add_subparsers(dest='action',required=True)
    status=sub.add_parser('list')
    status.add_argument('--source')
    status.add_argument('--category',choices=('coverage_check','recorded_gap_recheck'))
    status.add_argument('--limit',type=int,default=20)
    show=sub.add_parser('show')
    show.add_argument('job_id')
    submit=sub.add_parser('submit')
    submit.add_argument('--job',required=True)
    submit.add_argument('--file',type=Path,required=True)
    submit.add_argument('--source-url',required=True)
    submit.add_argument('--start',type=date.fromisoformat,required=True)
    submit.add_argument('--end-exclusive',type=date.fromisoformat,required=True)
    submit.add_argument('--publication-date',type=date.fromisoformat)
    submit.add_argument('--note',required=True)
    execute=sub.add_parser('run')
    execute.add_argument('--limit',type=int,default=3)
    a=p.parse_args()
    if a.action=='run':
        run(a.root,a.limit)
    elif a.action=='list':
        selected=[x for x in tasks(a.root).values() if
                  (not a.source or a.source in (x['source'],x['id'])) and
                  (not a.category or a.category==x['category'])]
        for job in selected[:a.limit]:
            fields=('job_id','id','source','start','end_exclusive','days','category','reasons')
            print(json.dumps({k:job[k] for k in fields},ensure_ascii=False))
        print(json.dumps({'matching_jobs':len(selected),'shown':len(selected[:a.limit])}))
    elif a.action=='show':
        job=tasks(a.root).get(a.job_id)
        if not job:
            p.error('Unknown gap job')
        print(json.dumps(job,indent=2,ensure_ascii=False))
    else:
        job=tasks(a.root).get(a.job)
        if not job:
            p.error('Unknown gap job')
        print(enqueue(a.root,job,a.file,a.source_url,a.start,a.end_exclusive,a.publication_date,a.note))


if __name__=='__main__':
    main()
