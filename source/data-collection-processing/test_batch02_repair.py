"""Offline tests for CNINFO's pinned historical pages and PDF reuse."""
import hashlib
import json
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from filing_originals_capture import fetch
from regulatory_collection import SourceIssue
from specialist_inputs import item


class CNINFORepairTests(unittest.TestCase):
    source = 'cninfo_mainland_china_company_disclosures'
    base = 'https://www.cninfo.com.cn/new/hisAnnouncement/query'
    rid = 1200000000

    def setUp(self):
        self.job = {'source': self.source, 'adapter': 'additional_cninfo', 'mode': 'historical',
                    'start': '2016-01-01', 'end': '2016-02-01', 'parameters': {}}
        self.client = SimpleNamespace(evidence=[], provider_ids=set(), provider_order=[], store=Mock())
        self.client.store.get.return_value = None

    def filing(self, i):
        rid = self.rid+i
        return {'announcementId': str(rid), 'adjunctUrl': f'finalpage/2016-01-04/{rid}.PDF',
                'announcementTime': int(datetime(2016, 1, 4, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()*1000)}

    def response(self, ids, total, pages, number, size=30):
        data = json.dumps({'announcements': [self.filing(i) for i in ids], 'totalRecordNum': total,
                           'totalpages': pages}).encode()
        ref = {'key': 'source_documents/page', 'sha256': hashlib.sha256(data).hexdigest(),
               'source_url': f'{self.base}?pageNum={number}&pageSize={size}'}
        return data,ref

    def remember(self, ids):
        self.client.provider_order = [str(self.rid+i) for i in ids]
        self.client.provider_ids = set(self.client.provider_order)

    def test_requests_30_and_uses_saved_pdf_by_receipt(self):
        entry = self.filing(0)
        url = 'https://static.cninfo.com.cn/' + entry['adjunctUrl']
        artifact = {'key': 'source_documents/retained-pdf', 'sha256': 'f'*64, 'source_url': url}
        existing = SimpleNamespace(body=json.dumps({'source_record_id': entry['announcementId'],
                                                    'source_url': url, 'artifact': artifact}).encode())
        self.client.store.get.return_value = existing
        self.client.get = Mock(side_effect=AssertionError)
        with patch('filing_originals_capture.request', return_value=self.response(range(30),31,2,1)) as listing:
            rows,cursor = fetch(self.client,self.job,None,item)
        self.assertEqual(listing.call_args.args[2]['pageSize'],30)
        self.assertEqual(json.loads(cursor)['page_size'],30)
        self.assertEqual(rows[0]['data']['primary_document'],artifact)
        self.client.get.assert_not_called()

    def test_repeated_page_is_rejected_before_a_pdf_request(self):
        self.remember(range(30))
        state = json.dumps({'page':2,'offset':0,'total':60,'page_size':30})
        with patch('filing_originals_capture.request',return_value=self.response(range(30),60,2,2)), \
             patch('filing_originals_capture.original') as pdf:
            with self.assertRaisesRegex(SourceIssue,'cninfo_repeated_filing_id'):
                fetch(self.client,self.job,state,item)
        pdf.assert_not_called()

    def test_retained_30_row_cursor_resumes_by_overlap(self):
        self.remember(range(72))
        raw,ref=self.response(range(60,90),100,4,3)
        self.client.store.get.return_value=SimpleNamespace(body=raw)
        head={'page':3,'offset':12,'total':100,'index_evidence':ref}
        with patch('filing_originals_capture.request') as listing, \
             patch('filing_originals_capture.original',return_value=(None,{'reason':'pending'})):
            rows,new=fetch(self.client,self.job,json.dumps(head),item)
        self.assertEqual(rows[0]['id'],str(self.rid+72));self.assertEqual(json.loads(new)['offset'],13)
        listing.assert_not_called()

    def test_legacy_cursor_converts_only_if_overlap_matches(self):
        self.remember(range(100))
        state=json.dumps({'page':2,'offset':0,'total':121,'page_size':100})
        with patch('filing_originals_capture.request',return_value=self.response(range(90,120),121,5,4)) as listing, \
             patch('filing_originals_capture.original',return_value=(None,{'reason':'pending'})):
            rows,next_state=fetch(self.client,self.job,state,item)
        self.assertEqual(listing.call_args.args[2]['pageNum'],4)
        self.assertEqual(rows[0]['id'],str(self.rid+100))
        self.assertEqual(json.loads(next_state)['page_size'],30)

    def test_declared_page_count_mismatch_is_not_complete(self):
        with patch('filing_originals_capture.request',return_value=self.response(range(30),61,1,1)), \
             patch('filing_originals_capture.original') as pdf:
            with self.assertRaisesRegex(SourceIssue,'cninfo_page_count_mismatch'):
                fetch(self.client,self.job,None,item)
        pdf.assert_not_called()

    def test_silently_clamped_retained_request_resumes_by_actual_stride(self):
        self.remember(range(72))
        _,old_ref=self.response(range(60,90),26080,869,3,100)
        historical_head={'page':3,'offset':12,'total':26080,'index_evidence':old_ref}
        with patch('filing_originals_capture.request',return_value=self.response(range(60,90),26080,869,3)) as listing, \
             patch('filing_originals_capture.original',return_value=(None,{'reason':'pending'})):
            rows,new=fetch(self.client,self.job,json.dumps(historical_head),item)
        self.assertEqual(listing.call_args.args[2]['pageSize'],30)
        self.assertEqual(rows[0]['id'],str(self.rid+72));self.assertEqual(json.loads(new)['page_size'],30)

    def test_provider_floor_still_requests_the_remainder_page(self):
        self.remember(range(29))
        head=json.dumps({'page':1,'offset':29,'total':31,'page_size':30})
        with patch('filing_originals_capture.request',return_value=self.response(range(30),31,1,1)), \
             patch('filing_originals_capture.original',return_value=(None,{'reason':'pending'})):
            rows,cursor=fetch(self.client,self.job,head,item)
        self.assertEqual(json.loads(cursor)['page'],2)
        self.remember(range(30))
        with patch('filing_originals_capture.request',return_value=self.response([30],31,1,2)), \
             patch('filing_originals_capture.original',return_value=(None,{'reason':'pending'})):
            rows,done=fetch(self.client,self.job,cursor,item)
        self.assertIsNone(done)


if __name__ == '__main__':
    unittest.main()
