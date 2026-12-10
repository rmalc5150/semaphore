from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from collection_storage import StorageSettings
from people_social_collection import capture_publisher, collect_feed, collect_social, event_timestamp, outcomes_exit_code
from regulatory_collection import EvidenceClient, SourceIssue
from research_contract import ROOT, canonical_json, load_json
from source_observation_athena import prepare


class SourceTests(unittest.TestCase):
    def test_fractional_social_timestamp_keeps_matching_precision(self):
        result = event_timestamp('2026-10-11T12:30:00.123Z')
        self.assertEqual(result['precision'], 'microsecond')
        self.assertEqual(result['value'], '2026-10-11T12:30:00.123000Z')
        self.assertEqual(event_timestamp('2026-10-11T12:30:00Z')['precision'], 'second')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name); self.settings = StorageSettings(local_root=str(self.root / 'store'), s3_bucket='test')
        self.store = self.settings.store()
        self.u = load_json(ROOT / 'examples/sec-filings/universe.json'); self.t = load_json(ROOT / 'config/sectors.v1.json')
        self.day = datetime.now(timezone.utc).date()

    def feed(self, raw, day=None):
        client = EvidenceClient(self.store, 'people_rss')
        def get(url):
            return client.save(raw, url)
        with patch.object(client, 'get', side_effect=get):
            return collect_feed(self.store, self.settings, self.u, self.t, 'test', 'https://example.com/feed', day or self.day, client, capture_full_text=False)

    def test_feed_raw_verified_and_curated(self):
        result = self.feed(b'<rss><channel><item><title>Appointment</title><link>https://example.com/news</link><pubDate>Thu, 24 Sep 2026 12:00:00 GMT</pubDate></item></channel></rss>')
        self.assertEqual(result['status'], 'complete', result)
        config = load_json(ROOT / 'config/people-observations-athena.json')
        root = prepare(self.store, self.settings, {**config, 'source_manifests': [result['manifest']]}, self.root / 'build')
        self.assertEqual(load_json(root / 'release.json')['files']['source_observations']['rows'], 1)

    def test_html_error_is_not_empty_feed(self):
        self.assertEqual(self.feed(b'<html><body>Access denied</body></html>')['status'], 'failed')

    def test_publisher_403_defers_only_its_own_scope_until_retry(self):
        clock = Mock(return_value=datetime.now(timezone.utc))
        args = (self.store, self.settings, self.u, self.t)
        refused = {'status': 'failed', 'reason': 'source_http_403', 'manifest': '403.json',
                   'feed_access_denied': True}
        healthy = {'status': 'complete', 'manifest': 'feed.json'}
        with patch('people_social_collection.collect_feed', side_effect=[refused, healthy, healthy]) as collect:
            failed = capture_publisher(*args, 'Denied', 'https://example.com/denied', self.day, clock)
            wait = capture_publisher(*args, 'Denied', 'https://example.com/denied', self.day, clock)
            self.assertEqual(failed['status'], 'partial')
            self.assertTrue(wait['waiting_for_retry'])
            self.assertEqual(wait['manifest'], '403.json')
            self.assertEqual(collect.call_count, 1)
            other = capture_publisher(*args, 'Other', 'https://example.com/other', self.day, clock)
            self.assertEqual(outcomes_exit_code([wait, other]), 2)
            clock.return_value += timedelta(hours=25)
            recovered = capture_publisher(*args, 'Denied', 'https://example.com/denied', self.day, clock)
        self.assertEqual(outcomes_exit_code([recovered, other]), 0)

    def test_feed_fetch_denial_preserves_failed_manifest_but_other_403_is_not_downgraded(self):
        client = EvidenceClient(self.store, 'people_rss')
        with patch.object(client, 'get', side_effect=SourceIssue('source_http_403')):
            r = collect_feed(self.store, self.settings, self.u, self.t, 'test',
                             'https://example.com/feed', self.day, client, capture_full_text=False)
        self.assertTrue(r['feed_access_denied'])
        self.assertEqual(r['status'], 'failed')
        with patch('people_social_collection.collect_feed', return_value={'status': 'failed',
                   'reason': 'source_http_403', 'manifest': 'article-failure.json'}):
            result = capture_publisher(self.store, self.settings, self.u, self.t, 'test',
                                       'https://example.com/feed', self.day)
        self.assertEqual(outcomes_exit_code([result]), 1)

    def test_no_backdating(self):
        with self.assertRaises(Exception):
            self.feed(b'<rss/>', self.day - timedelta(days=1))
        self.assertIsNone(event_timestamp('2021-01-01T01:00:00'))

    def social(self, pages, max_pages=10):
        client = EvidenceClient(self.store, 'bluesky_search'); calls = []
        def get(url, params):
            calls.append(params)
            value=pages.pop(0)
            if isinstance(value,Exception):raise value
            return client.save(canonical_json(value), url)
        with patch.object(client, 'get', side_effect=get):
            result = collect_social(self.store, self.settings, self.u, self.t, 'robotics', 'robotics',
                self.day - timedelta(days=1), client, max_pages)
        return result, calls

    def post(self, key):
        return {'uri': 'at://did:plc:test/app.bsky.feed.post/' + key, 'author': {'did': 'did:plc:test'},
                'record': {'text': 'robotics news', 'createdAt': '2026-09-01T00:00:00Z'}}

    def test_social_cursor_cap_resumes_and_sortat_is_not_createdat(self):
        result, _ = self.social([{'posts': [self.post('a')], 'cursor': 'next'}], max_pages=1)
        self.assertEqual(result['status'], 'partial', result)
        result, calls = self.social([{'posts': [self.post('b')]}])
        self.assertEqual(result['status'], 'complete', result)
        self.assertEqual(result['records'], 2)
        self.assertEqual(calls[0]['cursor'], 'next')

    def test_social_duplicate_is_not_silently_counted(self):
        result, _ = self.social([{'posts': [self.post('a')], 'cursor': 'next'}, {'posts': [self.post('a')]}])
        self.assertEqual(result['status'], 'failed', result)

    def test_denied_cursor_restarts_bounded_partitions_and_resumes(self):
        from regulatory_collection import SourceIssue
        self.social([{'posts':[self.post('old')],'cursor':'denied'}],max_pages=1)
        result,calls=self.social([SourceIssue('source_http_403'),
            {'posts':[self.post('truncated')],'cursor':'more'},
            {'posts':[self.post('left')]}],max_pages=3)
        self.assertEqual(result['status'],'partial',result)
        self.assertIn('refreshed_from_manifest',result)
        self.assertNotIn('cursor',calls[-1])
        result,calls=self.social([{'posts':[self.post('right')]}],max_pages=1)
        self.assertEqual(result['status'],'complete',result)
        self.assertEqual(result['records'],2)
        self.assertNotIn('cursor',calls[0])


if __name__ == '__main__':
    unittest.main()
