"""Offline regressions for bounded Batch 01 recovery."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from constellation import research_feeds as feeds
from additional_source_apis import get_json
from collection_storage import LocalStore, write_json
from filing_originals_capture import original
from regulatory_collection import EvidenceClient, SourceIssue
from specialist_inputs import specialist_retry


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 4, tzinfo=timezone.utc)
        self.state = {'source_retries': {}, 'jobs': {}}
        self.source = 'wto_timeseries_api'

    def classify(self, job='one', reason='additional_request_failed', **diagnostics):
        row = {'job_id': job, 'source': self.source, 'reason': reason,
               'last_attempt': '2026-12-04T00:00:00.000000Z', 'retry_diagnostics': diagnostics}
        specialist_retry(row, self.state, self.at)
        self.state['jobs'][job] = row
        return row

    def test_timeout_or_500_retries_exact_window_with_bounded_backoff(self):
        row = self.classify(stage='http_request', exception_type='ReadTimeout')
        self.assertEqual((row['retry_scope'], row['retry_after']), ('window', '2026-12-04T00:05:00.000000Z'))
        row = self.classify(reason='source_http_500')
        self.assertEqual(row['retry_after'], '2026-12-04T00:15:00.000000Z')
        for _ in range(7):
            row = self.classify(reason='source_http_502')
        self.assertEqual(row['retry_after'], '2026-12-04T02:00:00.000000Z')
        self.assertEqual(self.state['source_retries'], {})

    def test_cross_window_failure_burst_is_short_source_breaker(self):
        for job in ('one', 'two', 'three'):
            self.classify(job, reason='source_http_500')
        self.assertEqual(self.state['source_retries'][self.source], '2026-12-04T00:15:00.000000Z')

    def test_rate_limits_and_explicit_provider_holds_remain_source_wide(self):
        for reason, detail in (('source_retries_exhausted', {'last_http_status': 429}),
                               ('source_http_503', {'retry_after_seconds': 90000}),
                               ('source_http_401', {})):
            with self.subTest(reason=reason):
                row = self.classify(reason=reason, **detail)
                self.assertNotIn('retry_scope', row)
                self.assertEqual(self.state['source_retries'][self.source], row['retry_after'])
        self.assertEqual(self.classify(reason='source_http_503', retry_after_seconds=90000)['retry_after'],
                         '2026-12-05T01:00:00.000000Z')

    def test_unclassified_archive_error_does_not_get_transport_retry(self):
        row = self.classify(stage='archive_response', exception_type='ReadTimeout')
        self.assertNotIn('retry_scope', row)

    def test_retry_after_is_retained_from_source_http_response(self):
        response = Mock(status_code=429, headers={'Retry-After': '180'},
                        iter_content=Mock(return_value=[b'{}']))
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        client = Mock(window_stop=None)
        with patch('additional_source_apis.requests.get', return_value=context), \
             patch('constellation.shared_limits.admit'):
            with self.assertRaisesRegex(SourceIssue, 'source_http_429') as error:
                get_json(client, 'https://zenodo.org/api/records', {})
        self.assertEqual(error.exception.diagnostics, {'http_status': 429, 'retry_after_seconds': 180})


class MemoryEvidence:
    bucket = 'test-bucket'
    prefix = 'test'

    def __init__(self):
        self.states, self.objects, self.publications = {}, {}, []
        self.s3 = Mock()
        self.s3.get_object.side_effect = lambda *, Bucket, Key: {'Body': io.BytesIO(self.objects[Key])}

    def state(self, key):
        value, version = self.states.get(key, (None, None))
        return deepcopy(value), version

    def save(self, key, value, version):
        assert self.state(key)[1] == version
        version = (version or 0) + 1
        self.states[key] = deepcopy(value), version
        return version

    def uri(self, path):
        return f's3://{self.bucket}/{self.prefix}/{path}'

    def immutable(self, key, body, media):
        self.objects[f'{self.prefix}/{key}'] = body
        return {'uri': self.uri(key), 'sha256': hashlib.sha256(body).hexdigest()}

    def publish(self, source, mode, namespace, objects):
        if objects:
            self.publications.append((namespace, objects))


class BridgeTests(unittest.TestCase):
    day = '2026-10-29'
    today = date(2026, 12, 4)

    def setUp(self):
        self.e = MemoryEvidence()
        self.key = f'checkpoints/{feeds.OPENALEX}/historical/{self.day}.json'
        self.original = self.checkpoint(['https://openalex.org/W1'], complete=False)
        self.e.save(self.key, self.original, None)

    def checkpoint(self, ids, *, complete, records=()):
        body = gzip.compress(('\n'.join(ids) + '\n').encode(), mtime=0)
        ref = self.e.immutable('test-index/' + hashlib.sha256(body).hexdigest(), body, 'gzip')
        return {'records': len(ids), 'pages': 1, 'unique_records': len(ids), 'exhausted': True,
                'total_min': len(ids), 'total_max': len(ids) + (not complete),
                'coverage_status': 'complete' if complete else 'partial',
                'batches': [{'id_index': ref, 'records': list(records)}]}

    def test_new_gap_is_durable_before_main_cursor_moves(self):
        key = f'progress/{feeds.OPENALEX}/bridge.json'
        self.e.save(key, {'next': self.day}, None)
        self.e.save(f'progress/{feeds.OPENALEX}/daily.json', {'next': '2026-12-03'}, None)
        with patch.object(feeds, 'api_window', return_value=self.original), \
             patch.object(feeds, 'repair_openalex_bridge'):
            feeds.run_openalex_api(self.e, self.today, 20, None, 'key')
        self.assertEqual(self.e.state(key)[0]['next'], '2026-10-30')
        self.assertEqual(self.e.state(feeds.BRIDGE_REPAIR_KEY)[0]['windows'][self.day]['status'], 'pending')

    def test_old_partial_is_discovered_and_never_resets_original(self):
        self.e.save(feeds.BRIDGE_REPAIR_KEY, {'scanned_to': self.day, 'windows': {}}, None)
        with patch.object(feeds, 'api_window', return_value={'records': 20, 'exhausted': False}) as replay:
            feeds.repair_openalex_bridge(self.e, self.today, date(2026, 10, 30), None, 'key')
        self.assertEqual(replay.call_args.kwargs['repair_name'], self.day + '-bridge-repair-01')
        self.assertEqual(self.e.state(self.key)[0], self.original)
        self.assertEqual(self.e.state(feeds.BRIDGE_REPAIR_KEY)[0]['scanned_to'], '2026-10-30')

    def test_repair_caps_are_shared_and_reserved_across_primary_calls(self):
        normal = feeds.openalex_budget(self.e, feeds.OPENALEX, self.today, 'bridge')
        repair = feeds.openalex_budget(self.e, feeds.OPENALEX, self.today, 'bridge', repair=True)
        self.assertTrue(repair(400))
        self.assertTrue(normal(1700))
        self.assertFalse(repair(20))
        self.assertFalse(normal(20))
        saved, _ = self.e.state(f'quotas/{feeds.OPENALEX}/{self.today}-bridge.json')
        self.assertEqual(saved, {'used': 2100, 'repair_used': 400})

    def test_stable_replay_publishes_only_new_ids_in_original_reader_format(self):
        from metadata_engine.research_feeds import NAMESPACE
        name = self.day + '-bridge-repair-01'
        ids = ['https://openalex.org/W1', 'https://openalex.org/W2']
        lines = [(json.dumps({'source_record_id': i, 'event_date': self.day, 'window_id': self.day})+'\n').encode() for i in ids]
        staged = feeds.store_records(self.e, feeds.OPENALEX, 'historical', name + '-000000', lines)
        replay = self.checkpoint(ids, complete=True, records=staged)
        result = feeds.reconcile_bridge_replay(self.e, self.day, name, replay)
        self.assertEqual(result, {'status': 'reconciled', 'added_ids': 1, 'stable_total': 2})
        (namespace, recovered), = self.e.publications
        self.assertRegex(namespace, r'^'+NAMESPACE+r'$')
        self.assertEqual(namespace, self.day + '-000001')
        (uri,) = recovered
        self.assertIn('/' + namespace + '/', uri)
        self.assertEqual(gzip.decompress(self.e.objects[uri.split('/', 3)[3]]), lines[1])
        self.assertEqual(self.e.state(self.key)[0], self.original)

    def test_stable_replay_missing_archived_ids_never_deletes_or_publishes(self):
        replay = self.checkpoint(['https://openalex.org/W3'], complete=True)
        result = feeds.reconcile_bridge_replay(self.e, self.day, 'repair', replay)
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(self.e.publications, [])

    def test_unstable_replay_is_bounded_and_stays_pending(self):
        feeds.record_bridge_gap(self.e, self.day, self.original)
        stop = date(2026, 10, 30)
        with patch.object(feeds, 'api_window', return_value=self.original) as run:
            first = feeds.repair_openalex_bridge(self.e, self.today, stop, None, 'key')
            self.assertEqual((first['status'], first['attempt']), ('pending', 2))
            self.assertIsNone(feeds.repair_openalex_bridge(self.e, self.today, stop, None, 'key'))
            second = feeds.repair_openalex_bridge(self.e, self.today+timedelta(days=1), stop, None, 'key')
            self.assertEqual(second['status'], 'needs_review')
        self.assertEqual(run.call_count, 2)


class DartTests(unittest.TestCase):
    rid = '20160113000338'
    source = 'south_korea_fss_opendart'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = LocalStore(Path(temp.name))
        self.client = EvidenceClient(self.store, self.source)
        self.url = 'https://opendart.fss.or.kr/api/document.xml?rcept_no=' + self.rid
        self.cache = 'operations/specialists/filing-documents/' + self.source + '/' + self.rid + '.json'

    def archive(self, xml, rid=None):
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, 'w') as z:
            z.writestr((rid or self.rid) + '.xml', xml)
        return raw.getvalue()

    def test_cached_corrupt_xml_is_kept_out_of_originals_without_new_provider_call(self):
        raw = self.archive(b'<document>')
        self.client.save(raw, self.url, 'application/zip')
        ref = self.client.evidence[-1]
        write_json(self.store, self.cache, {'source_record_id': self.rid, 'source_url': self.url, 'artifact': ref})
        with patch('filing_originals_capture.request', side_effect=AssertionError):
            doc, error = original(self.client, self.source, {'rcept_no': self.rid})
        self.assertIsNone(doc)
        receipt = json.loads(self.store.get(error['repair_receipt']).body)
        self.assertEqual((receipt['status'], receipt['reason']), ('repair_required', 'dart_original_xml_invalid'))
        self.assertEqual(receipt['response_evidence'], ref)
        self.assertEqual(self.store.get(ref['key']).body, raw)

    def test_valid_original_is_cached_with_xml_proof(self):
        raw = self.archive(b'<document>' + b'a'*100 + b'</document>')
        self.client.save(raw, self.url, 'application/zip')
        ref = self.client.evidence[-1]
        with patch('filing_originals_capture.request', return_value=(raw, ref)):
            doc, error = original(self.client, self.source, {'rcept_no': self.rid})
        self.assertIsNone(error)
        self.assertEqual(doc, ref)
        receipt = json.loads(self.store.get(self.cache).body)
        self.assertEqual(receipt['validation'], 'verified_receipt_xml_v1')
        self.assertEqual(self.store.get(doc['key']).body, raw)


if __name__ == '__main__':
    unittest.main()
