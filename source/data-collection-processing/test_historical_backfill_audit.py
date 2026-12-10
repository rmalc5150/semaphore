import unittest
from unittest.mock import patch

from constellation.historical_backfill_audit import exact_key, native_status, route_index


class HistoricalBackfillAuditTests(unittest.TestCase):
    def test_console_and_s3_object_references_are_exact_and_bucket_scoped(self):
        self.assertEqual(exact_key('s3://test-bucket/research-data/a', 'test-bucket'), 'research-data/a')
        self.assertEqual(exact_key('https://s3.console.aws.amazon.com/s3/object/test-bucket'
                                   '?prefix=research-data%2Fa%20b (caption)', 'test-bucket'), 'research-data/a b')
        self.assertIsNone(exact_key('s3://other-bucket/research-data/a', 'test-bucket'))
        self.assertIsNone(exact_key('s3://test-bucket/research-data/a/', 'test-bucket'))

    def test_only_registered_historical_routes_map_to_sources(self):
        rows = [{'unit':'constellation-public-abc.service', 'route_kind':'independent_public_historical'},
                {'unit':'constellation-public-abc.service', 'route_kind':'independent_public_daily'},
                {'unit':'constellation-specialist-test.service', 'specialist_source':'other'},
                {'unit':'constellation-core-japan-historical.service'}]
        self.assertEqual(dict(route_index({'routes':rows})),
                         {'abc':[rows[0]],'other':[rows[2]],'japan_pmda':[rows[3]]})

    @patch('constellation.historical_backfill_audit.is_paused', return_value=False)
    def test_hold_cooldown_and_scope_are_not_mistaken_for_failures_or_coverage(self, _):
        def status(held='', jobs=(), specialist=None, has_route=True, drained=False):
            return native_status('test',held,has_route,jobs,specialist,True,0,1800000000,drained)
        self.assertEqual(status('Hold',jobs=[{'running':{'live':1}}]),'held')
        self.assertEqual(status(specialist={'source_retry':'2028-01-01T00:00:00Z'}),'provider_cooldown')
        self.assertEqual(status(jobs=[{'succeeded':{'result':{'route_drained':True}}}]),'route_check_needed')
        self.assertEqual(status(drained=True),'route_reported_drained')
        self.assertEqual(status(has_route=False),'archive_sample_only')


if __name__=='__main__':
    unittest.main()
