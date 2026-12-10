"""Register the verified 2016 OECD CRS archive in Athena and run native-row metadata."""

import argparse
import csv
import fcntl
import hashlib
import io
import json
from pathlib import Path
import re
import tempfile
import time
from zipfile import ZipFile

import boto3
import pyarrow as pa
import pyarrow.parquet as pq

from committed_data_athena import DB, query
from metadata_engine import archive_native_rows as row_engine
from metadata_engine.controller import publish, register_contract
from metadata_engine.runtime_db import Database, fingerprint
from metadata_engine.temporary_archives import check_object
from research_contract import canonical_json
from temporary_archive_intake import ROW_SCHEMA, exact_bytes, put_checked, put_json
from temporary_archive_publish import columns, destination, partition, metadata_publications
from temporary_archive_stage import BUCKET, EXPORTS, REGION

ROOT = Path(__file__).resolve().parent
SOURCE = 'market_source_222'
DATASET = 'provider_data'
YEAR = '2016'
MEMBER = 'CRS 2016 data.txt'
VERSION = 'crs-native-v1'
TABLE = 'archive_native_rows'
VIEW = 'oecd_crs_activities_2016'
PARTS = ('source_key', 'dataset_key', 'archive_sha256')
SOURCE_URL = ('https://data-explorer.oecd.org/vis?df%5Bag%5D=OECD.DCD.FSD'
              '&df%5Bid%5D=DSD_CRS%40DF_CRS&lc=en')
REQUIRED = {'Year', 'DonorCode', 'AgencyCode', 'CrsID', 'ProjectNumber', 'PurposeCode',
            'RecipientCode', 'CurrencyCode', 'USD_Commitment', 'USD_Disbursement', 'USD_Received'}


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def same_bucket_key(uri):
    prefix = f's3://{BUCKET}/'
    if not uri.startswith(prefix + 'research-data/'):
        raise ValueError('CRS object is outside the project archive')
    return uri[len(prefix):]


def read_attachment_receipt(path):
    receipt = json.loads(path.read_text())
    audit = receipt.pop('audit')
    receipt.pop('s3_status', None)
    receipt.pop('local_archive', None)
    receipt['reference_codebook'].pop('local_copy', None)
    raw = receipt['native_archive']
    rows = receipt['validation']['rows']
    if (receipt['source_key'] != SOURCE or receipt['member_filename'] != MEMBER
            or receipt['archive_sha256'] != raw['sha256'] or receipt['archive_bytes'] != raw['bytes']
            or not re.fullmatch('[a-f0-9]{64}', raw['sha256']) or not receipt['archive_crc_verified']
            or type(rows) is not int or rows <= 0 or receipt['validation']['rows_by_observation_year'] != {YEAR: rows}):
        raise ValueError('Invalid verified CRS receipt')
    return receipt, audit


def iter_rows(stream, names):
    reader = csv.reader(stream, delimiter='|', strict=True)
    header = next(reader)
    if (header != names or len(set(name.casefold() for name in header)) != len(header)
            or not REQUIRED <= set(header) or any(not re.fullmatch('[A-Za-z][A-Za-z0-9_]*', n) for n in header)):
        raise ValueError('The archive header differs from the verified CRS schema')
    for ordinal, values in enumerate(reader, 1):
        if len(values) != len(header):
            raise ValueError(f'CRS row {ordinal} has an invalid field count')
        native = dict(zip(header, values))
        if native['Year'] != YEAR or not native['DonorCode'] or not native['AgencyCode']:
            raise ValueError(f'CRS row {ordinal} has an invalid reporting year or donor/agency code')
        yield {'source_member': MEMBER, 'native_row': ordinal, 'native_id': native['CrsID'] or None,
               'period': native['Year'], 'period_basis': 'reporting_year',
               'native_json': canonical_json(native).decode('utf-8')}


def build(archive_path, parquet_path, receipt):
    raw = receipt['native_archive']
    if archive_path.stat().st_size != raw['bytes'] or sha256(archive_path) != raw['sha256']:
        raise ValueError('Local ZIP does not match the retained original')
    validation = receipt['validation']
    rows, without_id, pending = 0, 0, []
    with ZipFile(archive_path) as archive:
        if archive.namelist() != [MEMBER]:
            raise ValueError('Unexpected ZIP members')
        member = archive.getinfo(MEMBER)
        if (member.file_size != receipt['member_bytes'] or member.file_size > 512 * 1024**2
                or f'{member.CRC:08x}' != receipt['member_crc32']):
            raise ValueError('ZIP member length or CRC identity differs from verification')
        with archive.open(member) as binary, io.TextIOWrapper(binary, encoding=validation['encoding'], newline='') as stream:
            with pq.ParquetWriter(parquet_path, ROW_SCHEMA, compression='zstd') as writer:
                for row in iter_rows(stream, validation['columns']):
                    rows += 1
                    without_id += row['native_id'] is None
                    pending.append(row)
                    if len(pending) == 4096:
                        writer.write_table(pa.Table.from_pylist(pending, schema=ROW_SCHEMA))
                        pending.clear()
                if pending:
                    writer.write_table(pa.Table.from_pylist(pending, schema=ROW_SCHEMA))
    if (rows != validation['rows'] or without_id != validation['missing_keys']['CrsID']
            or pq.ParquetFile(parquet_path).metadata.num_rows != rows):
        raise ValueError('Built Parquet does not reconcile to the verified row counts')
    return rows


def verify_upstream(s3, receipt, audit):
    reference = receipt['reference_codebook']['archive']
    for obj in (receipt['native_archive'], reference, audit):
        check_object(s3, BUCKET, same_bucket_key(obj['uri']), obj['sha256'], obj['bytes'])
    if json.loads(exact_bytes(s3, same_bucket_key(audit['uri']), audit['sha256'])) != receipt:
        raise ValueError('The local CRS audit does not match the verified S3 audit')


def native_athena(session, receipt, parquet):
    glue, athena = session.client('glue'), session.client('athena')
    sha = receipt['archive_sha256']
    schema = columns([[field.name, str(field.type)] for field in ROW_SCHEMA])
    destination(glue, TABLE, schema, PARTS)
    partition(glue, TABLE, schema, (SOURCE, DATASET, sha), parquet['s3_uri'], parquet['sha256'])
    predicate = f"source_key = '{SOURCE}' AND dataset_key = '{DATASET}' AND archive_sha256 = '{sha}'"
    native_count = query(athena, f'SELECT count(*), count(DISTINCT native_row), min(native_row), '
                               f'max(native_row), count_if(native_id IS NULL), min(period), max(period) '
                               f'FROM {DB}.{TABLE} WHERE {predicate}')
    row_count = str(receipt['validation']['rows'])
    expected = [[row_count, row_count, '1', row_count, str(receipt['validation']['missing_keys']['CrsID']), YEAR, YEAR]]
    if native_count['rows'] != expected:
        raise ValueError('Athena native CRS partition does not reconcile to the source receipt')

    fields = ['source_key', 'dataset_key', 'archive_sha256', 'source_member', 'native_row', 'native_id',
              'CAST(period AS integer) AS reporting_year']
    for name in receipt['validation']['columns']:
        if not re.fullmatch('[A-Za-z][A-Za-z0-9_]*', name):
            raise ValueError('Unsafe native CRS field name')
        fields.append(f'''json_extract_scalar(native_json, '$.{name}') AS "{name.lower()}"''')
    ddl_query_id = None
    try:
        view = glue.get_table(DatabaseName=DB, Name=VIEW)['Table']
    except glue.exceptions.EntityNotFoundException:
        ddl = query(athena, f'CREATE VIEW {DB}.{VIEW} AS SELECT {", ".join(fields)} FROM {DB}.{TABLE} WHERE {predicate}')
        ddl_query_id = ddl['query_id']
    else:
        if view['TableType'] != 'VIRTUAL_VIEW':
            raise ValueError('Source-specific Athena view name is already occupied')
        view_sql = query(athena, f'SHOW CREATE VIEW {DB}.{VIEW}')
        text = '\n'.join(row[0] for row in view_sql['rows'])
        if not all(value in text for value in (sha, SOURCE, TABLE)):
            raise ValueError('Existing source-specific Athena view points to a different input')
    selected = query(athena, f"SELECT count(*), min(reporting_year), max(reporting_year), "
                             f"count_if(crsid <> ''), count(DISTINCT donorcode), "
                             f"count_if(usd_commitment <> ''), count_if(usd_disbursement <> ''), "
                             f"count_if(usd_received <> '') FROM {DB}.{VIEW}")
    stats = receipt['validation']
    expected = [[row_count, YEAR, YEAR, str(stats['rows'] - stats['missing_keys']['CrsID']),
                 str(stats['distinct_nonempty_ids']['donor']),
                 *(str(stats['nonempty_financial_fields'][field]) for field in (
                     'USD_Commitment', 'USD_Disbursement', 'USD_Received'))]]
    if selected['rows'] != expected:
        raise ValueError('Athena source view does not reconcile to the source receipt')
    return {'table': f'{DB}.{TABLE}', 'partition_count_query': native_count, 'view': f'{DB}.{VIEW}',
            'create_view_query_id': ddl_query_id, 'view_count_query': selected}


def run_metadata(session, job, scratch):
    config = json.loads((ROOT / 'config/metadata-engine.json').read_text())
    db = Database(config, session)
    policy = row_engine.contract(SOURCE)
    with db.tx() as cursor:
        cursor.execute('SELECT state,contract_version FROM engine_sources WHERE source_key=%s FOR UPDATE', (SOURCE,))
        current = cursor.fetchone()
        if current and (current['state'] != 'enabled' or current['contract_version'] != policy['contract_version']):
            raise ValueError('CRS already has a different or paused metadata policy')
        register_contract(db, policy, cursor)
    s3 = session.client('s3')
    outcome = row_engine.process(s3, db, job, scratch)
    print(f'Accepted metadata for {job["rows"]:,} rows. Verifying publication.', flush=True)
    deadline = time.monotonic() + 120
    while not (published := metadata_publications(db, [job['job_id']])):
        if time.monotonic() >= deadline:
            raise RuntimeError('Accepted metadata is awaiting a publication slot')
        publish(db, source_key=SOURCE, job_ids=[job['job_id']])
        time.sleep(2)
    entry, = published
    if entry['state'] != 'accepted' or entry['output_rows'] != job['rows'] or entry['output_uri'] != outcome['output']:
        raise ValueError('CRS metadata job published an unexpected record count or output')
    publication = json.loads(exact_bytes(s3, same_bucket_key(entry['s3_uri'])))
    if (fingerprint(publication) != entry['manifest_sha256'] or publication['rows'] != job['rows']
            or publication['output_uri'] != entry['output_uri'] or publication['job_id'] != job['job_id']):
        raise ValueError('CRS metadata publication receipt mismatch')
    db_name = config['athena_database']
    selected = query(session.client('athena'), f'''SELECT count(*), count(DISTINCT record_id),
        count_if(source_key = '{SOURCE}' AND raw_completeness_status = 'complete'),
        count_if(raw_sha256 = '{job['raw']['sha256']}'),
        count_if(coalesce(json_format(json_extract(labelled_json, '$.available_at')), 'null') <> 'null'
            OR coalesce(json_format(json_extract(labelled_json, '$.source_published_at')), 'null') <> 'null')
        FROM {db_name}.source_observations WHERE job_id = '{job['job_id']}' ''')
    if selected['rows'] != [[str(job['rows'])] * 4 + ['0']]:
        raise ValueError('Published CRS metadata failed Athena identity, lineage, or date reconciliation')
    return {'job_id': job['job_id'], 'contract': policy['contract_version'], 'rows': job['rows'],
            'table': f'{db_name}.source_observations', 'publication_receipt': entry['s3_uri'],
            'verification': selected, 'graph_write': 'omitted_for_bulk_archive_rows'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    scratch = args.receipt.resolve().parent
    receipt, audit = read_attachment_receipt(args.receipt)
    with (scratch / '.crs-2016-athena.lock').open('a') as lock, tempfile.TemporaryDirectory(dir=scratch) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = Path(tmp) / 'native.parquet'
        count = build(args.archive, path, receipt)
        print(f'Parsed and verified {count:,} native rows from the original ZIP.', flush=True)
        if not args.apply:
            return
        session = boto3.Session(region_name=REGION)
        s3 = session.client('s3')
        verify_upstream(s3, receipt, audit)
        raw = {**receipt['native_archive'], 's3_uri': receipt['native_archive']['uri'],
               'retrieved_at': receipt['verified_at_utc'], 'source_url': SOURCE_URL,
               'acquisition_method': 'provider_reply_attachment_supplied_by_owner',
               'source_published_at': receipt['original_publication_date']}
        prefix = f"{EXPORTS}/{SOURCE}/oecd-crs/{YEAR}/{raw['sha256']}/{VERSION}"
        parquet_sha = sha256(path)
        with path.open('rb') as stream:
            parquet = put_checked(s3, f'{prefix}/tables/{DATASET}/{parquet_sha}/data.parquet', stream,
                                  parquet_sha, path.stat().st_size, 'application/vnd.apache.parquet')
        manifest_key = f'{prefix}/manifests/{parquet_sha}.json'
        scope = {'reporting_year': YEAR, 'source_published_at': None, 'release_edition': None,
                 'state': 'edition_unconfirmed'}
        manifest = put_json(s3, manifest_key, {'source': SOURCE, 'dataset': DATASET, 'scope': scope, 'raw': raw,
                                               'local_attachment_audit': audit, 'codebook': receipt['reference_codebook'],
                                               'parquet': parquet, 'rows': count, 'version': VERSION})
        athena = native_athena(session, receipt, parquet)
        print(f'Athena verified {count:,} native records. Running the row metadata processor.', flush=True)
        job = {'job_id': fingerprint([manifest_key, DATASET, parquet_sha, row_engine.VERSION]),
               'source': SOURCE, 'dataset': DATASET, 'raw': raw, 'input': parquet, 'rows': count,
               'ferc': None, 'periods': {'reporting_year': [YEAR, YEAR]}}
        metadata = run_metadata(session, job, scratch)
        report = {'source': SOURCE, 'rows': count, 'scope': scope, 'manifest': manifest,
                  'athena': athena, 'metadata': metadata}
        report['receipt'] = put_json(s3, f'{prefix}/verification/{fingerprint(report)}.json', report)
        (scratch / 'crs-2016-athena-receipt.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n')
        print(json.dumps({'athena_view': athena['view'], 'metadata_job_id': metadata['job_id'],
                          'rows': count, 'verification': report['receipt']['s3_uri']}), flush=True)


if __name__ == '__main__':
    main()
