"""Controller-owned queue for committed observations waiting for original evidence."""
from argparse import ArgumentParser
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit, urlunsplit

CONTROLLER_ID = 'i-070bab0b09f794629'
CONTROLLER_QUEUE = Path(__file__).resolve().parent / 'state/semiotic-original-review'
SKIPPED = 'skipped_original_review'
CHECK_ARCHIVE = 'check_linked_archive_availability'
ARCHIVE_BUCKET = 'data-collection-059416028963-us-east-1-an'
ACTIONS = {
    'original_not_linked': 'Locate the exact source original and link it to this committed observation.',
    'linked_archive_object_missing': 'Restore the exact original or capture it again from the source.',
    'discovery_or_excerpt_only': 'Retrieve the full publisher article, post, document, or native record. Do not use a summary.',
    'retrieval_receipt_only': 'Retrieve and link the native data for the original request and release.',
    'image_attachment_only': 'Retrieve the full publication that the image accompanied.',
    'wrong_original_format': 'Link the native evidence for this record and retain the other file separately.',
    'original_identity_unverified': 'Verify that the original matches this record and record the binding.',
    'ambiguous_original_binding': 'Link the exact primary original and identify any supporting attachments.',
    'original_checksum_conflict': 'Reacquire the exact original and verify both the archive checksum and any source identifier.',
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def public_reference(value):
    """Save navigable references without URL credentials, query tokens or fragments."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme in {'http', 'https', 's3'} and parts.hostname:
            return urlunsplit((parts.scheme, parts.hostname, parts.path, '', ''))
    except ValueError:
        pass
    return None


def original_refs(obs):
    return [a for a in obs.get('raw_artifacts', []) if a.get('origin') == 'first_party_source'
            and not a.get('representation')]


def preferred_original_refs(refs, profile):
    # A feed/discovery record may remain linked after the full original is recovered.
    substantive = [a for a in refs if a.get('artifact_kind') in {'full_text','primary_document','publisher_document'}]
    return substantive if substantive and profile not in {4, 19} else refs


def exact_committed_original_refs(obs, profile):
    refs=original_refs(obs)
    original=obs.get('original_url')
    if original and public_reference(original) and obs.get('raw_completeness_status')=='complete':
        matches=[a for a in refs if a.get('source_url')==original]
        unique={(a.get('sha256'),a.get('s3_uri')):a for a in matches}
        if len(unique)==1:
            return list(unique.values()), True
    return preferred_original_refs(refs,profile),False


def review_item(obs, *, catalog_id, profile_id, job_id, reason, detail):
    record_id = obs.get('source_record_id') or obs.get('provider_record_id')
    refs = original_refs(obs)
    source = next((link for link in [public_reference(obs.get('original_url')),
                    public_reference(obs.get('source_url')), public_reference(record_id),
                    *(public_reference(x.get('source_url')) for x in refs)] if link), None)
    archive_refs = sorted({link for link in (public_reference(a.get('s3_uri')) for a in refs) if link})
    return {
        'observation_id': obs['observation_id'], 'catalog_id': catalog_id, 'source_key': obs['source_key'],
        'dataset': obs.get('dataset') or obs.get('dataset_key'),
        'provider_record_id': public_reference(record_id) or record_id,
        'metadata_profile_id': profile_id, 'committed_job_id': job_id,
        'source_url': source, 'archive_refs': archive_refs,
        'processing_status': SKIPPED, 'reason': reason, 'detail': detail, 'found_at': now(),
    }


def archive_check_item(obs, *, refs, **identity):
    if not refs:
        return None
    links = []
    for artifact in refs:
        link = public_reference(artifact.get('s3_uri'))
        if not link or not link.startswith(f's3://{ARCHIVE_BUCKET}/research-data/'):
            return None
        if '..' in urlsplit(link).path.split('/'):
            return None
        links.append(link)
    item = review_item(obs, **identity, reason='linked_archive_object_missing',
                       detail='all_selected_original_archive_objects_returned_not_found')
    return {**item,'archive_refs':sorted(set(links)), 'processing_status':CHECK_ARCHIVE}


def resolve_archive_checks(entries, *, s3=None):
    """Promote only confirmed S3 404s. A staging gap or 403 is not owner work."""
    from urllib.parse import unquote
    known = {}
    for item in entries:
        if item.get('processing_status') != CHECK_ARCHIVE:
            yield item
            continue
        pending = {**item, 'processing_status':SKIPPED}
        validate(pending)
        refs = item['archive_refs']
        for ref in refs:
            if not ref.startswith(f's3://{ARCHIVE_BUCKET}/research-data/') or '..' in unquote(urlsplit(ref).path).split('/'):
                raise ValueError('archive availability check outside the project archive')
        if not refs:
            continue
        if s3 is None:
            import boto3
            from botocore.config import Config
            s3 = boto3.client('s3',region_name='us-east-1',config=Config(
                connect_timeout=3,read_timeout=5,retries={'total_max_attempts':2}))
        from botocore.exceptions import BotoCoreError, ClientError
        for ref in refs:
            if ref not in known:
                try:
                    s3.head_object(Bucket=ARCHIVE_BUCKET,Key=unquote(urlsplit(ref).path[1:]))
                    known[ref] = False
                except ClientError as exc:
                    known[ref] = exc.response.get('Error',{}).get('Code') in {'404','NoSuchKey','NotFound'}
                except BotoCoreError:
                    known[ref] = False
        if all(known[ref] for ref in refs):
            yield pending


def blocked_reason(flags):
    for flag, reason in (
        ('original_unavailable', 'original_identity_unverified'),
        ('index_only', 'discovery_or_excerpt_only'),
        ('original_package_member_not_unique', 'ambiguous_original_binding'),
        ('native_repository_blob_hash_mismatch', 'original_checksum_conflict'),
        ('publisher_canonical_article_mismatch_or_missing', 'original_identity_unverified'),
        ('publisher_article_access_gate', 'discovery_or_excerpt_only'),
    ):
        if flag in flags:
            return reason, flag
    return None


def evidence_replacement_reason(source, profile, raw, fmt, artifact):
    """Only known wrong inputs belong here. Unsupported-but-real files stay parser work."""
    if profile not in {4, 19} and artifact.get('artifact_kind') in {'snippet', 'discovery', 'abstract'}:
        return 'discovery_or_excerpt_only'
    if source == 'finlight' and fmt == 'json' and profile == 1:
        return 'discovery_or_excerpt_only'
    if source == 'market_source_167' and fmt == 'json' and profile == 22:
        try:
            obj = json.loads(raw)
        except (ValueError, UnicodeError):
            return None
        if isinstance(obj, dict) and isinstance(obj.get('items'), list) and obj['items'] and not any(
                isinstance(x, dict) and x.get('body') for x in obj['items']):
            return 'discovery_or_excerpt_only'
    if source == 'copernicus_era5_era5_land' and profile == 18 and fmt == 'json':
        try:
            obj = json.loads(raw)
        except (ValueError, UnicodeError):
            return None
        if isinstance(obj, dict) and obj.get('type') not in {'Feature', 'FeatureCollection'}:
            return 'retrieval_receipt_only'
    if source == 'international_federation_of_robotics_world_robotics' and raw.startswith(
            (b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF87a', b'GIF89a')):
        return 'image_attachment_only'
    if source == 'eurostat_comext_goods_trade' and profile == 13 and fmt == 'pdf':
        return 'wrong_original_format'
    return None


def append_outbox(path, item):
    # One writer per run. Flush each complete line before moving to the next observation.
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(item, ensure_ascii=False, allow_nan=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


FIELDS = ('observation_id', 'catalog_id', 'source_key', 'dataset', 'provider_record_id', 'metadata_profile_id',
          'committed_job_id', 'source_url', 'archive_refs', 'processing_status', 'reason', 'detail', 'found_at')


def validate(item):
    if set(item) != set(FIELDS) or item.get('processing_status') != SKIPPED or item.get('reason') not in ACTIONS:
        raise ValueError('invalid original-evidence review event')
    for name in ('observation_id', 'catalog_id', 'source_key', 'dataset', 'provider_record_id',
                 'metadata_profile_id', 'committed_job_id', 'detail'):
        if not isinstance(item[name], str) or not item[name] or len(item[name]) > 4096:
            raise ValueError(f'invalid review field {name}')
    for link in [item['source_url'], *item['archive_refs']]:
        if link is not None and (not isinstance(link, str) or public_reference(link) != link):
            raise ValueError('invalid review reference')
    if not isinstance(item['archive_refs'], list) or any(not isinstance(x, str) for x in item['archive_refs']):
        raise ValueError('invalid archive reference list')
    if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00', item['found_at']):
        raise ValueError('invalid review timestamp')
    datetime.fromisoformat(item['found_at'])


def export(db, directory):
    columns = ('owner_status', 'responsible_party', 'reason', 'next_action', 'source_key', 'catalog_id',
               'observation_id', 'provider_record_id', 'dataset', 'metadata_profile_id', 'source_url',
               'archive_refs', 'committed_job_id', 'detail', 'processing_status', 'first_seen', 'last_seen',
               'owner_note', 'repair_reference')
    rows = db.execute('SELECT * FROM review ORDER BY source_key, first_seen, observation_id').fetchall()
    with NamedTemporaryFile('w', dir=directory, encoding='utf-8', newline='', delete=False) as stream:
        temp = Path(stream.name)
        writer = csv.writer(stream, delimiter='\t')
        writer.writerow(columns)
        for row in rows:
            cells = dict(row, responsible_party='source_owner', next_action=ACTIONS[row['reason']])
            writer.writerow(['\''+x if isinstance(x := cells[k], str) and x.startswith(('=', '+', '-', '@'))
                             else x for k in columns])
    temp.replace(directory / 'owner-review.tsv')
    return dict(sorted({status: sum(r['owner_status'] == status for r in rows)
                        for status in {r['owner_status'] for r in rows}}.items()))


def update_queue(directory, entries=(), *, staged=None, verified=()):
    if directory.resolve() == CONTROLLER_QUEUE.resolve():
        host = Path('/sys/devices/virtual/dmi/id/board_asset_tag')
        if not host.is_file() or host.read_text().strip() != CONTROLLER_ID:
            raise ValueError('the canonical queue can only be written on the controller')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(directory / 'owner-review.sqlite3', timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE IF NOT EXISTS review (
             observation_id TEXT PRIMARY KEY, catalog_id TEXT NOT NULL, source_key TEXT NOT NULL,
             dataset TEXT NOT NULL, provider_record_id TEXT NOT NULL, metadata_profile_id TEXT NOT NULL,
             committed_job_id TEXT NOT NULL, source_url TEXT, archive_refs TEXT NOT NULL,
             processing_status TEXT NOT NULL, reason TEXT NOT NULL, detail TEXT NOT NULL, found_at TEXT NOT NULL,
             first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, owner_status TEXT NOT NULL DEFAULT 'pending_owner',
             owner_note TEXT, repair_reference TEXT)''')
        for item in entries:
            validate(item)
            values = {**item, 'archive_refs': json.dumps(item['archive_refs'], ensure_ascii=False)}
            db.execute(f'''INSERT INTO review ({','.join(FIELDS)}, first_seen,last_seen)
                 VALUES ({','.join(':'+k for k in FIELDS)},:found_at,:found_at)
                 ON CONFLICT(observation_id) DO UPDATE SET
                   first_seen=min(review.first_seen,excluded.first_seen), last_seen=max(review.last_seen,excluded.last_seen),
                   {','.join(f'{k}=CASE WHEN excluded.found_at >= review.found_at THEN excluded.{k} ELSE review.{k} END' for k in FIELDS[1:])}''', values)
        if staged:
            observation_id, reference, note = staged
            if not public_reference(reference) or not note.strip():
                raise ValueError('a source or archive URL and repair note are required')
            if db.execute('''UPDATE review SET owner_status='ready_for_replay', owner_note=?, repair_reference=?
                           WHERE observation_id=?''', (note, public_reference(reference), observation_id)).rowcount != 1:
                raise ValueError('unknown observation ID')
        db.executemany('''UPDATE review SET owner_status='resolved_by_verified_replay'
                          WHERE observation_id=? AND owner_status IN ('pending_owner','ready_for_replay')''',
                       ((oid,) for oid in verified))
        # Hold the writer lock through the atomic TSV refresh so concurrent imports cannot replace it out of order.
        counts = export(db, directory)
        db.execute('COMMIT')
        return counts
    finally:
        db.close()


def main():
    p = ArgumentParser(description=__doc__)
    actions = p.add_subparsers(dest='action', required=True)
    ingest = actions.add_parser('import-outbox')
    ingest.add_argument('file', nargs='?', default='-')
    staged = actions.add_parser('mark-staged')
    staged.add_argument('observation_id')
    staged.add_argument('--reference', required=True)
    staged.add_argument('--note', required=True)
    actions.add_parser('export')
    a = p.parse_args()
    if a.action == 'import-outbox':
        stream = sys.stdin if a.file == '-' else Path(a.file).open(encoding='utf-8')
        try:
            entries = list(resolve_archive_checks(json.loads(line) for line in stream if line.strip()))
            counts = update_queue(CONTROLLER_QUEUE, entries)
        finally:
            if stream is not sys.stdin:
                stream.close()
    elif a.action == 'mark-staged':
        counts = update_queue(CONTROLLER_QUEUE, staged=(a.observation_id, a.reference, a.note))
    else:
        counts = update_queue(CONTROLLER_QUEUE)
    print(json.dumps(counts))


if __name__ == '__main__':
    main()
