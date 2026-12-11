"""Regression checks for the workbook gate, exact evidence and resumable windows."""
from datetime import date
import io
import json
import re
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import market_source_capture as capture
from market_source_register import MANIFEST
from metadata_engine.market_sources import evidence, from_receipt
from metadata_engine.evidence import RawFailure


class OriginalBody(io.BytesIO):
    def iter_chunks(self, chunk_size):
        return iter(lambda: self.read(chunk_size), b'')


class ObjectStore:
    def __init__(self, original):
        self.original=original

    def get_object(self, **request):
        return {'Body':OriginalBody(self.original)}


class MarketSourcesTests(unittest.TestCase):
    def test_13f_accepts_documented_release_size_and_requires_native_tables(self):
        r = next(p for p in capture.configuration()['routes'] if p['catalog_entry'] == 251)
        self.assertGreater(r['max_mb'], 100)
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / '13f.zip'
            rows = ['quarter/INFOTABLE.tsv', 'quarter/COVERPAGE.tsv', 'quarter/SUBMISSION.tsv']
            with ZipFile(z, 'w') as out:
                for name in rows[:-1]:
                    out.writestr(name, 'fixture')
            with self.assertRaisesRegex(ValueError, 'expected_archive_members_missing'):
                capture.validated(z, r, r['history'][0])
            with ZipFile(z, 'a') as out:
                out.writestr(rows[-1], 'fixture')
            self.assertEqual(capture.validated(z, r, r['history'][0])['native_members'], rows)

    def test_jmtba_current_archive_accepts_hyphens_and_underscores(self):
        r = next(p for p in capture.configuration()['routes'] if p['catalog_entry'] == 269)
        p = '/english/wjmtbap/wp-content/uploads/2025/02/'
        self.assertTrue(re.search(r['link'], p + 'JMTBA_NOTES_2025-02.pdf'))
        self.assertTrue(re.search(r['link'], p + 'JMTBA-NOTES-2025-02.pdf'))
        self.assertFalse(re.search(r['link'], p + 'INTERVIEW-2025-02.pdf'))

    def test_commons_csv_endpoint_is_a_zip_of_native_category_exports(self):
        r = next(p for p in capture.configuration()['routes']
                 if p['catalog_entry'] == 257 and p['dataset'] == 'current_register')
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / 'register'
            for name in ('PublishedInterest-Category_1.1.csv',
                         'PublishedInterest-Category_Commons_1.1_Employment and earnings.csv'):
                with ZipFile(z, 'w') as out:
                    out.writestr(name, 'ID,Category,Member\n')
                self.assertEqual(capture.validated(z, r, r['current'][0])['native_members'], [name])

    def test_a3_tombstone_is_not_an_original_and_blog_date_is_supported(self):
        from provider_publication import from_bytes
        r = next(p for p in capture.configuration()['routes'] if p['catalog_entry'] == 270)
        head = (b'<html><h1 class="title blogtitle">Robot orders</h1><div class="meta">'
                b'<div><i class="fa-regular fa-calendar"></i> 02/19/2019</div></div>'
                b'<div class="articleContent">')
        self.assertEqual(from_bytes(r['source'], head, 'html', as_of=date(2026, 12, 10))['value'], '2019-02-19')
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'article.html'
            f.write_bytes(head + b'this content from Association for Advancing Automation is no longer available')
            with self.assertRaisesRegex(ValueError, 'provider_document_unavailable'):
                capture.validated(f, r, r['history'][0])

    def test_uscs_checks_native_archive_members_independently_of_zip_order(self):
        r = next(p for p in capture.configuration()['routes'] if p['catalog_entry'] == 240)
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / 'uscs.zip'
            members = ['BYAREA.TXT', 'BYSITE.TXT', 'Data Dictionary USCS ASCII 1999-2016.xlsx',
                       'USCS_ascii_input_program_2019.sas']
            with ZipFile(z, 'w') as out:
                for name in members:
                    out.writestr(name, 'fixture')
            self.assertEqual(capture.validated(z, r, r['history'][0])['native_members'], members)
            with ZipFile(z, 'w') as out:
                for name in members[1:]:
                    out.writestr(name, 'fixture')
            with self.assertRaisesRegex(ValueError, 'expected_archive_members_missing'):
                capture.validated(z, r, r['history'][0])

    def test_html_bom_is_allowed_for_html_but_not_for_data(self):
        r = next(p for p in capture.configuration()['routes'] if p['catalog_entry'] == 241)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'mmwr.htm'
            f.write_bytes(b'\xef\xbb\xbf\r\n<!DOCTYPE html><html><body>' +
                          b'MMWR recommendation ' + (b'x' * 1200) + b'</body></html>')
            self.assertEqual(capture.validated(f, r, r['history'][0])['format'], 'html')
            with self.assertRaisesRegex(ValueError, 'provider_returned_html_instead_of_data'):
                capture.validated(f, {**r, 'format': 'json'}, r['history'][0])

    def test_world_bank_uses_catalogued_successor_and_provider_totals(self):
        route = next(r for r in capture.configuration()['routes'] if r['catalog_entry'] == 220)
        url = dict(capture.plan(route, 'historical', date(2026, 11, 28), date(2026, 12, 10)))['2026-01-01T0000'][0]
        self.assertIn('/api/v3/projects?', url)
        self.assertIn('rows=1000', url)
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / 'projects.json'
            raw.write_text(json.dumps({'total': '624', 'projects': {'P123456':
                {'id': 'P123456', 'project_name': 'Control', 'countryshortname': 'Peru'}}}))
            self.assertTrue(capture.validated(raw, route, url)['pagination_incomplete'])

    def test_npm_daily_requires_exact_package_window_and_unique_days(self):
        route = next(r for r in capture.configuration()['routes']
                     if r['catalog_entry'] == 229 and r['dataset'] == 'downloads')
        url = 'https://api.npmjs.org/downloads/range/2016-02-28:2016-02-29/express'
        body = {'package': 'express', 'start': '2016-02-28', 'end': '2016-02-29',
                'downloads': [{'day': f'2016-02-{d}', 'downloads': 0} for d in (28, 29)]}
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / 'npm.json'
            raw.write_text(json.dumps(body))
            self.assertEqual(capture.validated(raw, route, url)['records_in_response'], 2)
            body['downloads'][1]['day'] = '2016-02-28'
            raw.write_text(json.dumps(body))
            with self.assertRaisesRegex(ValueError, 'incomplete_or_duplicate'):
                capture.validated(raw, route, url)
            body['end'] = '2016-02-28'
            raw.write_text(json.dumps(body))
            with self.assertRaisesRegex(ValueError, 'window_mismatch'):
                capture.validated(raw, route, url)

    def test_ibge_switches_tables_at_january_2023_without_renumbering_months(self):
        route = next(r for r in capture.configuration()['routes'] if r['catalog_entry'] == 209)
        result = dict(capture.plan(route, 'historical', date(2023, 3, 1), date(2024, 1, 1)))
        self.assertEqual(len(result), 86)
        self.assertIn('/t/8159/', result['2022-12-01T0000'][0])
        self.assertIn('/t/8888/', result['2023-01-01T0000'][0])
        self.assertTrue(all('/t/8888/' in urls[0] for _, urls in capture.plan(
            route, 'daily', date(2026, 11, 28), date(2026, 12, 10))))

    def test_fdic_nested_total_detects_a_truncated_sod_response(self):
        route = next(r for r in capture.configuration()['routes'] if r['catalog_entry'] == 205
                     and r['dataset'] == 'deposits')
        url = dict(capture.plan(route, 'historical', date(2017, 1, 1), date(2020, 1, 1)))['2016-01-01T0000'][0]
        self.assertIn('limit=10000', url)
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / 'bank.json'
            payload = {'data': [{'data': {'CERT': 3510, 'YEAR': 2016, 'UNINUMBR': 12345, 'DEPSUMBR': 17}}],
                       'meta': {'total': 4753}}
            raw.write_text(json.dumps(payload))
            self.assertTrue(capture.validated(raw, route, url)['pagination_incomplete'])
            payload['meta']['total'] = 1
            raw.write_text(json.dumps(payload))
            self.assertFalse(capture.validated(raw, route, url)['pagination_incomplete'])

    def test_exact_success_clears_only_the_superseded_url_failure(self):
        url = 'https://gs.statcounter.com/download/browser-country/?year=2026&month=11'
        partition = '2026-11-01T0000'
        key = partition + ' ' + url
        next_key = '2026-12-01T0000 ' + url.replace('month=11', 'month=12')
        state = {'gaps': {key: 'expected_content_fields_missing',
                          next_key: 'expected_content_fields_missing',
                          partition: 'additional_provider_pages_required'}}
        receipt = {'partition': partition, 'resource_url': url,
                   'sha256': '8' * 64, 'artifact_uri': 's3://test/artifact',
                   'validation': {'format': 'csv'}}
        self.assertIsNone(capture.clear_superseded_url_gap(state, partition, url, {}))
        self.assertIsNone(capture.clear_superseded_url_gap(
            state, partition, url, {**receipt, 'resource_url': url + '&device=Desktop'}))
        self.assertIsNone(capture.clear_superseded_url_gap(
            state, partition, url, {**receipt, 'validation': {'pagination_incomplete': True}}))
        self.assertIn(key, state['gaps'])
        self.assertEqual(capture.clear_superseded_url_gap(state, partition, url, receipt),
                         'expected_content_fields_missing')
        self.assertEqual(set(state['gaps']), {next_key, partition})
        self.assertIsNone(capture.clear_superseded_url_gap(state, partition, url, receipt))

    def test_register_covers_every_active_workbook_id_once(self):
        entries=json.loads(MANIFEST.read_text())['sources']
        self.assertEqual([row['catalog_entry'] for row in entries],
                         [entry for entry in range(159,273) if entry != 191])
        self.assertEqual(sum(row['registration']=='conditional' for row in entries),11)
        known={(r['source_key'],d) for r in entries for d in r['datasets']}
        for r in capture.configuration()['routes']:
            self.assertIn((r['source'],r['dataset']),known)

    def test_month_backfill_retains_2016_and_leap_day(self):
        config=capture.configuration()
        profile=next(r for r in config['routes'] if r['catalog_entry']==162)
        parts=list(capture.plan(profile,'historical',date(2016,3,1),date(2017,1,1)))
        self.assertEqual([p[0] for p in parts],['2016-01-01T0000','2016-02-01T0000'])
        self.assertTrue(all(url.endswith('2016022900') for url in parts[-1][1]))

    def test_reviewed_doj_seed_and_cma_non_case_filter(self):
        profiles={p['catalog_entry']:p for p in capture.configuration()['routes'] if p['catalog_entry'] in (182,184)}
        plan=list(capture.plan(profiles[184], 'historical', date(2026, 11, 28), date(2026, 12, 10)))
        self.assertEqual(plan, [('release_index', [
            'https://www.justice.gov/d9/333615.pdf',
            'https://www.justice.gov/atr/case-document/file/910656/dl',
        ])])
        pattern=profiles[182]['link']
        self.assertIsNone(re.fullmatch(pattern, '/cma-cases/email-signup'))
        self.assertIsNotNone(re.fullmatch(pattern, '/cma-cases/ladbrokes-coral-group-merger-inquiry'))

    def test_native_response_requires_matching_rows(self):
        config=capture.configuration()
        profile=next(r for r in config['routes'] if r['catalog_entry']==162)
        original=b'{"items":[{"article":"Semiconductor","timestamp":"2016010100","views":8}]}'
        source=profile['source']
        sha=capture.hashlib.sha256(original).hexdigest()
        url='https://wikimedia.org/api/rest_v1/metrics/pageviews'
        with tempfile.NamedTemporaryFile() as raw:
            raw.write(original)
            raw.flush()
            proof=capture.validated(Path(raw.name),profile,url)
        self.assertEqual(proof['observed_from'],'2016-01-01')
        receipt={'source':source,'dataset':profile['dataset'],'sha256':sha,
                 'resource_url':url,'source_url':url,'retrieved_at':'2026-11-21T14:00:00Z',
                 'artifact_uri':f's3://test/{capture.MARKET}/objects/{source}/{sha}',
                 'bytes':len(original),'validation':proof,'partition':'2016-01','scope_note':'fixture'}
        record=from_receipt(receipt)
        contract={'market_routes':{profile['dataset']:profile}}
        self.assertEqual(evidence(record,contract,ObjectStore(original),'test')[0]['sha256'],sha)
        with self.assertRaisesRegex(RawFailure,'checksum'):
            evidence(record,contract,ObjectStore(b'{"items":[]}'),'test')
        with tempfile.NamedTemporaryFile() as raw:
            raw.write(b'<!doctype html><html><title>Sign in</title></html>')
            raw.flush()
            with self.assertRaises(ValueError):
                capture.validated(Path(raw.name),profile,url)


if __name__=='__main__':
    unittest.main()
