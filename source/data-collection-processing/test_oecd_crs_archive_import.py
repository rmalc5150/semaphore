import csv
import io
import json
import unittest

from metadata_engine.archive_native_rows import contract, row_record
from metadata_engine.labelling import label_observation
from oecd_crs_archive_import import DATASET, REQUIRED, SOURCE, iter_rows


class CRSNativeArchiveTests(unittest.TestCase):
    def setUp(self):
        self.names = sorted(REQUIRED | {'LongDescription'})
        self.base = dict.fromkeys(self.names, '') | {'Year': '2016', 'DonorCode': '01', 'AgencyCode': '004',
            'CrsID': 'shared', 'LongDescription': 'Uses an embedded | and\na second line.',
            'USD_Commitment': '1.0000', 'USD_Disbursement': '0.0004', 'USD_Received': ''}

    def read(self, *rows):
        stream = io.StringIO(newline='')
        writer = csv.DictWriter(stream, fieldnames=self.names, delimiter='|')
        writer.writeheader()
        writer.writerows(rows)
        stream.seek(0)
        return list(iter_rows(stream, self.names))

    def test_preserves_native_text_and_distinct_measures(self):
        row, = self.read(self.base)
        self.assertEqual(json.loads(row['native_json']), self.base)
        self.assertEqual((row['period'], row['period_basis'], row['native_id']), ('2016', 'reporting_year', 'shared'))

    def test_unknown_and_repeated_native_ids_never_collapse(self):
        rows = self.read(self.base, self.base, self.base | {'CrsID': ''})
        self.assertEqual([row['native_id'] for row in rows], ['shared', 'shared', None])
        raw = {'s3_uri': 's3://bucket/zip', 'sha256': 'a' * 64,
               'artifact_kind': 'dataset_file', 'origin': 'first_party_source'}
        job = {'source': SOURCE, 'dataset': DATASET, 'input': {'sha256': 'b' * 64}, 'raw': {
            'source_url': 'https://data-explorer.oecd.org/', 'retrieved_at': '2026-12-05T00:00:00+00:00'}}
        observations = [row_record(job, row, json.loads(row['native_json']), raw) for row in rows]
        self.assertEqual(len({row['source_record_id'] for row in observations}), 3)
        labelled = [label_observation(row, contract(SOURCE), labelled_at=row['ingested_at']) for row in observations]
        self.assertEqual(len({row['record_id'] for row in labelled}), 3)
        for row in labelled:
            self.assertIsNone(row['event_at'])
            self.assertIsNone(row['source_published_at'])
            self.assertIsNone(row['available_at'])

    def test_wrong_reporting_year_fails(self):
        with self.assertRaisesRegex(ValueError, 'invalid reporting year'):
            self.read(self.base | {'Year': '2017'})


if __name__ == '__main__':
    unittest.main()
