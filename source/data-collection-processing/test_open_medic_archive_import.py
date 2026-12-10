import io
import json
import unittest

from open_medic_archive_import import ENCODINGS, iter_rows


class OpenMedicArchiveImportTest(unittest.TestCase):
    def test_preserves_native_codes_and_decimal_commas(self):
        fields = ['CIP13', 'TOP_GEN', 'REM']
        stream = io.StringIO('CIP13;TOP_GEN;REM\n000123;0;6,99\n000123;G;42,23\n')
        rows = list(iter_rows(stream, fields, '2015', 'OPEN_MEDIC_2015.CSV'))
        self.assertEqual([code for code, _ in rows], ['0', 'G'])
        self.assertEqual([row['native_row'] for _, row in rows], [1, 2])
        self.assertTrue(all(row['native_id'] is None for _, row in rows))
        self.assertEqual(rows[0][1]['period_basis'], 'reference_year')
        self.assertEqual(json.loads(rows[0][1]['native_json']), {
            'CIP13': '000123', 'TOP_GEN': '0', 'REM': '6,99',
        })

    def test_preserves_windows_1252_labels(self):
        fields = ['CIP13', 'L_ATC5', 'TOP_GEN']
        raw = b'CIP13;L_ATC5;TOP_GEN\r\n123;"ANALOGUES D\x92ACTION; RAPIDE";9\r\n'
        with io.TextIOWrapper(io.BytesIO(raw), encoding=ENCODINGS['2016'], newline='') as stream:
            (_, row), = iter_rows(stream, fields, '2016', 'OPEN_MEDIC_2016.CSV')
        self.assertEqual(json.loads(row['native_json'])['L_ATC5'], 'ANALOGUES D’ACTION; RAPIDE')

    def test_rejects_different_header_and_truncated_row(self):
        fields = ['CIP13', 'TOP_GEN', 'REM']
        for source in ('TOP_GEN;CIP13;REM\n', 'CIP13;TOP_GEN;REM\n123;0\n'):
            with self.assertRaises(ValueError):
                list(iter_rows(io.StringIO(source), fields, '2015', 'OPEN_MEDIC_2015.CSV'))


if __name__ == '__main__':
    unittest.main()
