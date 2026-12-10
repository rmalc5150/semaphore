"""Exercise scope boundaries, checked staging and specialist wake admission."""

from datetime import date
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from constellation.gap_worker_inventory import build
from constellation.owner_gap_worker import archive, enqueue, run, validate_url
from constellation.specialist_wake_work import runnable


class HistoricalGapTests(unittest.TestCase):
    def test_audited_gaps_remain_separate_from_dates_and_accepted_absence(self):
        text = ('Overview\n\n001 Example [example]\n    First raw publication  2016-01-14\n'
                '    Historical  Official archive\n\n059 Reddit (paused) [reddit]\n'
                '    First raw publication  2018-01-01\n')
        gaps = {'gaps': [{'scope': 'example|data|national', 'start': '2016-02-01',
                          'end': '2016-02-25', 'reasons': ['time_out'], 'evidence': []},
                         {'scope': 'example|data|national', 'start': '2016-03-01',
                          'end': '2016-03-11', 'reasons': ['time_out'], 'evidence': []}],
                'accepted_unavailable': [{'scope': 'example|data|national', 'start': '2016-02-12',
                                          'end': '2016-02-25'}]}
        updated, rows, jobs, unmapped = build(text, {}, gaps, date(2026,11,27))
        self.assertIn('Latest raw publication 2016-01-14 (only one verified', updated)
        self.assertEqual(rows[0]['first'],rows[0]['latest'])
        attempted = [x for x in jobs if x['category']=='recorded_gap_recheck']
        self.assertEqual([(x['start'],x['end_exclusive'],x['days']) for x in attempted],
                         [('2016-02-01','2016-02-12',11)])
        self.assertTrue(any(x['category']=='coverage_check' for x in jobs))
        self.assertFalse(any(x['source']=='reddit' for x in jobs))
        self.assertFalse(unmapped)

    def test_manual_original_is_idempotent_and_confined_to_its_window(self):
        job = {'job_id':'a'*20,'source':'example','id':'001','scope':'example|data|national',
               'start':'2016-01-01','end_exclusive':'2016-02-01'}
        with TemporaryDirectory() as folder:
            root=Path(folder)
            original = root/'report.csv'
            original.write_bytes(b'date,value\n2016-01-01,2\n')
            url='https://example.org/data/2016.csv'
            args=(root,job,original,url,date(2016,1,1),date(2016,2,1),None,'Official publisher archive')
            sid=enqueue(*args)
            self.assertEqual(enqueue(*args),sid)
            info=json.loads((root/'inbox'/f'{sid}.json').read_text())
            self.assertEqual(info['sha256'],hashlib.sha256(original.read_bytes()).hexdigest())
            with self.assertRaises(ValueError):
                enqueue(root,job,original,url,date(2015,1,1),date(2016,2,1),None,'wrong period')
            with self.assertRaises(ValueError):
                validate_url(url+'?api_key=example')
            (root/'queue.json').write_text(json.dumps({'jobs':[job]}))
            fake=Mock()
            fake.config={'bucket':'test','prefix':'research-data/collection'}
            fake.s3.put_object.side_effect=lambda **x: {'ChecksumSHA256':x['ChecksumSHA256']}
            with patch('constellation.control.Control',return_value=fake), \
                 patch('constellation.worker.put_verified',return_value={'uri':'s3://test/receipt'}):
                self.assertEqual(run(root),1)
            receipt=json.loads((root/'receipts'/f'{sid}.json').read_text())
            self.assertTrue(receipt['verified_checksum'])
            self.assertFalse(receipt['scope_complete'])
            self.assertFalse(receipt['metadata_published'])
            self.assertFalse((root/'inbox'/f'{sid}.json').exists())

    def test_specialist_demand_excludes_cooldowns_and_provider_delays(self):
        stamp='2026-11-27T12:00:00Z'
        rows={'a':{'source':'example','status':'partial','reason':'page_budget'},
              'b':{'source':'example','status':'partial','reason':'eia_report_not_published'},
              'c':{'source':'example','status':'failed','reason':'collection_checkpoint_conflict'},
              'd':{'source':'example','status':'partial','retry_after':'2026-11-28T12:00:00Z'}}
        self.assertEqual(runnable(10,{'jobs':rows},'example',stamp),(7,'checkpoint_and_plan'))
        self.assertEqual(runnable(10,{'jobs':rows,'source_retries':{'example':'2026-11-28T12:00:00Z'}},
                                  'example',stamp),(0,'source_cooldown'))
        rows['c'].update(reason='source_http_400',last_attempt=stamp)
        self.assertEqual(runnable(10,{'jobs':rows},'example',stamp),(0,'provider_or_request_repair'))


if __name__=='__main__':
    unittest.main()
