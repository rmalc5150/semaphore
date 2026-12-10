"""Register the verified 2015 and 2016 Open Medic complete-base rows in Athena."""

import argparse
from collections import Counter
import csv
from datetime import datetime
import fcntl
import hashlib
import io
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import boto3
import pyarrow as pa
import pyarrow.parquet as pq

from committed_data_athena import DB, query
from constellation.s3_integrity import verify_readback
from metadata_engine.temporary_archives import check_object
from research_contract import canonical_json, digest
from temporary_archive_intake import ROW_SCHEMA, exact_bytes, put_checked, put_json
from temporary_archive_publish import columns, destination, partition, value
from temporary_archive_stage import ACCOUNT, BUCKET, EXPORTS, REGION

SOURCE = 'france_assurance_maladie_open_medic'
DATASET = 'historical_complete_zip_observations'
TABLE = 'archive_native_rows'
VIEW = 'open_medic_historical_dispensing'
PARTS = ('source_key', 'dataset_key', 'archive_sha256')
PERIOD_BASIS = 'reference_year'
PUBLICATION_BASIS = 'catalog_resource_registration'
VERSION = 'open-medic-native-v1'
PREFIX = f'{EXPORTS}/{SOURCE}/{VERSION}'
ORIGINAL_PREFIX = f'research-data/constellation-backfill/public-capture/objects/{SOURCE}'
YEARS = ('2015', '2016')
# The 2016 labels contain byte 0x92 between letters, the CP1252 apostrophe.
# The 2015 file contains no C1-range bytes.
ENCODINGS = {'2015': 'iso-8859-1', '2016': 'cp1252'}


def sha256(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def read_inputs(batch):
    validation = json.loads((batch / 'validated.json').read_text())
    repair = json.loads((batch / 'open-medic-repair-receipt.json').read_text())
    evidence = json.loads((batch / 'open-medic-provenance/evidence-addendum.json').read_text())
    inputs = {}
    for row in validation['sources']['090']['rows']:
        year = row['period']
        raw = repair[year]
        verified = validation['artifacts'][row['file']]
        counts = evidence['dictionary_evidence']['historical_top_gen']['observed_native_row_counts'][year]
        if (year in inputs or year not in YEARS or raw['source'] != SOURCE
                or raw['reference_year'] != int(year) or row['period_basis'] != PERIOD_BASIS
                or raw['native_member'] != row['zip_member']
                or raw['sha256'] != verified['sha256'] or raw['bytes'] != verified['bytes']
                or not re.fullmatch(r'[0-9a-f]{64}', raw['sha256'])
                or raw['artifact_uri'] != f's3://{BUCKET}/{ORIGINAL_PREFIX}/{raw["sha256"]}'
                or row['original_file_first_public_at'] is not None or raw['source_published_at'] is not None):
            raise ValueError('Original Open Medic receipts disagree')
        if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+\+00:00',
                            row['portal_resource_registered_at']):
            raise ValueError('Open Medic catalog registration timestamp is missing or invalid')
        datetime.fromisoformat(row['portal_resource_registered_at'])
        inputs[year] = (row, raw, counts)
    if set(inputs) != set(YEARS) or inputs['2015'][1]['sha256'] != evidence['retained_archive']['sha256']:
        raise ValueError('Unexpected Open Medic evidence scope')
    return inputs, evidence


def iter_rows(stream, fields, year, member):
    reader = csv.reader(stream, delimiter=';', strict=True)
    header = next(reader, None)
    if (header != fields or len({field.lower() for field in fields}) != len(fields)
            or not {'CIP13', 'TOP_GEN'} <= set(fields)
            or not all(re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', field) for field in fields)):
        raise ValueError('Open Medic header differs from the verified edition')
    for ordinal, values in enumerate(reader, 1):
        if len(values) != len(fields):
            raise ValueError(f'Invalid Open Medic field count in {member} row {ordinal}')
        native = dict(zip(fields, values))
        # CIP13 identifies a presentation, not a unique aggregate observation.
        yield native['TOP_GEN'], {'source_member': member, 'native_row': ordinal, 'native_id': None,
                                 'period': year, 'period_basis': PERIOD_BASIS,
                                 'native_json': canonical_json(native).decode('utf-8')}


def build(batch, year, row, raw, expected, target):
    path = batch / 'originals' / row['file']
    if path.stat().st_size != raw['bytes'] or sha256(path) != raw['sha256']:
        raise ValueError('Local ZIP does not match the retained original')
    member = row['zip_member']
    if member != f'OPEN_MEDIC_{year}.CSV':
        raise ValueError('Unexpected Open Medic member name')
    counts, pending = Counter(), []
    with ZipFile(path) as archive:
        if archive.namelist() != [member] or archive.getinfo(member).file_size != row['uncompressed_bytes']:
            raise ValueError('Unexpected Open Medic ZIP contents')
        # Reading to EOF verifies the ZIP member CRC. Preserve the native strings,
        # including code padding, accented labels and decimal commas.
        with archive.open(member) as binary, io.TextIOWrapper(binary, encoding=ENCODINGS[year], newline='') as stream:
            with pq.ParquetWriter(target, ROW_SCHEMA, compression='zstd') as writer:
                for code, record in iter_rows(stream, row['schema'], year, member):
                    counts[code] += 1
                    pending.append(record)
                    if len(pending) == 8192:
                        writer.write_table(pa.Table.from_pylist(pending, schema=ROW_SCHEMA))
                        pending.clear()
                if pending:
                    writer.write_table(pa.Table.from_pylist(pending, schema=ROW_SCHEMA))
    total = sum(expected.values())
    if counts != Counter(expected) or pq.ParquetFile(target).metadata.num_rows != total:
        raise ValueError('Open Medic Parquet does not reconcile to the archive evidence')
    return total


def verify_original(s3, raw):
    key = raw['artifact_uri'].removeprefix(f's3://{BUCKET}/')
    try:
        check_object(s3, BUCKET, key, raw['sha256'], raw['bytes'])
    except ValueError:
        # Older capture objects need not have an S3 full-object SHA-256 header.
        head = s3.head_object(Bucket=BUCKET, Key=key, ExpectedBucketOwner=ACCOUNT)
        if head['ContentLength'] != raw['bytes']:
            raise ValueError('Stored Open Medic ZIP length mismatch')
        verify_readback(s3, BUCKET, key, raw['sha256'])


def verify_athena(athena, relation, inputs):
    check = query(athena, f"""SELECT period, archive_sha256, min(source_member), max(source_member),
        min(period_basis), max(period_basis), count(*), count(DISTINCT native_row), min(native_row),
        max(native_row), count_if(native_id IS NOT NULL), count_if(top_gen = '0'), count_if(top_gen = '9'),
        count_if(top_gen = 'G'), count_if(top_gen = 'R'), count_if(top_gen = 'S'),
        min(CAST(source_published_at AS date)), max(CAST(source_published_at AS date)),
        min(publication_date_basis), max(publication_date_basis),
        count_if(source_published_at IS NULL OR validation_status IS DISTINCT FROM 'valid'
            OR publication_date_basis IS DISTINCT FROM '{PUBLICATION_BASIS}'
            OR exact_archive_first_public_at IS NOT NULL)
        FROM ({relation}) q GROUP BY 1, 2 ORDER BY 1, 2""")
    expected = []
    for year in YEARS:
        row, raw, counts = inputs[year]
        total = str(sum(counts.values()))
        member = row['zip_member']
        day = row['portal_resource_registered_at'][:10]
        expected.append([year, raw['sha256'], member, member, PERIOD_BASIS, PERIOD_BASIS,
                         total, total, '1', total, '0', *(str(counts[c]) for c in '09GRS'),
                         day, day, PUBLICATION_BASIS, PUBLICATION_BASIS, '0'])
    if check['rows'] != expected:
        raise ValueError(f'Athena Open Medic row reconciliation failed for query {check["query_id"]}')
    return check


def publish(session, inputs, evidence, paths, previous=None):
    s3, glue, athena = (session.client(service) for service in ('s3', 'glue', 'athena'))
    for _, raw, _ in inputs.values():
        verify_original(s3, raw)
    supplement_key = f'{PREFIX}/provenance/{digest(evidence)}.json'
    supplement = put_json(s3, supplement_key, evidence)
    if json.loads(exact_bytes(s3, supplement_key, supplement['sha256'])) != evidence:
        raise ValueError('Open Medic evidence readback does not match')
    schema = columns([[field.name, str(field.type)] for field in ROW_SCHEMA])
    destination(glue, TABLE, schema, PARTS)
    records = {}
    for year, (row, raw, counts) in inputs.items():
        if previous is None:
            path = paths[year]
            sha = sha256(path)
            with path.open('rb') as stream:
                parquet = put_checked(s3, f'{PREFIX}/{year}/{raw["sha256"]}/{sha}/data.parquet',
                                      stream, sha, path.stat().st_size, 'application/vnd.apache.parquet')
        else:
            prior = previous['years'][year]
            parquet = prior['parquet']
            key = f'{PREFIX}/{year}/{raw["sha256"]}/{parquet["sha256"]}/data.parquet'
            if (prior['raw']['sha256'] != raw['sha256'] or prior['rows'] != sum(counts.values())
                    or prior['native_top_gen_counts'] != counts or prior['member_encoding'] != ENCODINGS[year]
                    or parquet['s3_uri'] != f's3://{BUCKET}/{key}'):
                raise ValueError('Previously registered Parquet does not match the verified input')
            check_object(s3, BUCKET, key, parquet['sha256'], parquet['bytes'])
        partition(glue, TABLE, schema, (SOURCE, DATASET, raw['sha256']), parquet['s3_uri'], parquet['sha256'])
        manifest = {'source': SOURCE, 'dataset': DATASET, 'version': VERSION, 'reference_year': int(year),
                    'validation_status': 'valid', 'source_published_at': row['portal_resource_registered_at'],
                    'publication_date_basis': PUBLICATION_BASIS, 'resource_id': row['resource_id'],
                    'exact_archive_first_public_at': None, 'original_dictionary': None,
                    'raw': raw, 'native_schema': row['schema'], 'member_encoding': ENCODINGS[year],
                    'rows': sum(counts.values()), 'native_top_gen_counts': counts, 'parquet': parquet,
                    'provenance_evidence': supplement}
        records[year] = {**manifest, 'manifest': put_json(s3, f'{PREFIX}/{year}/manifests/{digest(manifest)}.json', manifest)}

    group = ', '.join(value(inputs[year][1]['sha256']) for year in YEARS)
    where = f'source_key = {value(SOURCE)} AND dataset_key = {value(DATASET)} AND archive_sha256 IN ({group})'
    # Expose the owner-selected catalog date without conflating it with the
    # unverified first release of these exact archive bytes.
    dates = ' '.join(f"WHEN {value(year)} THEN DATE '{inputs[year][0]['portal_resource_registered_at'][:10]}'"
                     for year in YEARS)
    base = ('source_key, dataset_key, archive_sha256, source_member, native_row, native_id, period, period_basis, '
            "CAST(period AS integer) AS reference_year, 'valid' AS validation_status, "
            f'CASE period {dates} END AS source_published_at, '
            f"'{PUBLICATION_BASIS}' AS publication_date_basis, "
            'CAST(NULL AS date) AS exact_archive_first_public_at')
    top_gen = "json_extract_scalar(native_json, '$.TOP_GEN') AS top_gen"
    verified_base = verify_athena(athena, f'SELECT {base}, {top_gen} FROM {DB}.{TABLE} WHERE {where}', inputs)
    fields = {}
    for row, _, _ in inputs.values():
        for field in row['schema']:
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', field):
                raise ValueError('Unsafe Open Medic field')
            fields.setdefault(field.lower(), field)
    fields_sql = ', '.join(f"""json_extract_scalar(native_json, '$.{name}') AS "{alias}" """
                           for alias, name in fields.items())
    view_body = f'{DB}.{VIEW} AS SELECT {base}, {fields_sql} FROM {DB}.{TABLE} WHERE {where}'
    try:
        existing = glue.get_table(DatabaseName=DB, Name=VIEW)['Table']
    except glue.exceptions.EntityNotFoundException:
        ddl = query(athena, f'CREATE VIEW {view_body}')
    else:
        if existing['TableType'] != 'VIRTUAL_VIEW':
            raise ValueError('Open Medic Athena view name is already occupied')
        ddl = query(athena, f'SHOW CREATE VIEW {DB}.{VIEW}')
        description = '\n'.join(row[0] for row in ddl['rows'])
        if not all(item in description for item in (SOURCE, DATASET, TABLE, *(inputs[y][1]['sha256'] for y in YEARS))):
            raise ValueError('Open Medic Athena view already points to a different scope')
        if not all(item in description for item in (PUBLICATION_BASIS, 'exact_archive_first_public_at',
                                                   *(inputs[y][0]['portal_resource_registered_at'][:10] for y in YEARS))):
            ddl = query(athena, f'CREATE OR REPLACE VIEW {view_body}')
    verified_view = verify_athena(athena, f'SELECT * FROM {DB}.{VIEW}', inputs)
    report = {'table': f'{DB}.{TABLE}', 'view': f'{DB}.{VIEW}', 'provenance_evidence': supplement,
              'source': SOURCE, 'dataset': DATASET, 'years': records, 'native_query': verified_base,
              'view_ddl_query_id': ddl['query_id'], 'view_query': verified_view,
              'rows': sum(record['rows'] for record in records.values())}
    report['receipt'] = put_json(s3, f'{PREFIX}/receipts/{digest(report)}.json', report)
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('batch', type=Path)
    cli.add_argument('--apply', action='store_true')
    cli.add_argument('--reuse-verified-parquet', action='store_true')
    args = cli.parse_args()
    if args.reuse_verified_parquet and not args.apply:
        cli.error('--reuse-verified-parquet requires --apply')
    batch = args.batch.resolve()
    inputs, evidence = read_inputs(batch)
    with (batch / '.open-medic-import.lock').open('a') as lock, TemporaryDirectory(dir=batch) as scratch:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receipt = batch / 'open-medic-native-athena-receipt.json'
        previous = json.loads(receipt.read_text()) if args.reuse_verified_parquet else None
        paths = {}
        if previous is None:
            for year in YEARS:
                paths[year] = Path(scratch) / f'{year}.parquet'
                total = build(batch, year, *inputs[year], paths[year])
                print(f'{year}: validated {total:,} source rows', flush=True)
        if args.apply:
            report = publish(boto3.Session(region_name=REGION), inputs, evidence, paths, previous)
            receipt.write_text(json.dumps(report, indent=2) + '\n')
            print(f'Athena verified {report["rows"]:,} rows in {report["view"]}', flush=True)


if __name__ == '__main__':
    main()
