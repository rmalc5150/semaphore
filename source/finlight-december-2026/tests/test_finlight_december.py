from datetime import date, timedelta
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from collection_storage import LocalStore, write_json
import finlight_december as fin

class DecemberTests(TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.work=patch.object(fin,'WORK',self.root/'work')
        self.work.start(); self.addCleanup(self.work.stop)
        fin.WORK.mkdir()
        self.rt=fin.Runtime.__new__(fin.Runtime)
        self.rt.store=LocalStore(self.root/'store')
        self.rt.today=date(2026,12,2)
        self.rt.start=self.rt.today
        self.rt.end=date(2027,1,1)
        self.rt.policy=fin.load_json(fin.POLICY)
        self.rt.campaign=True
        self.rt.ranges={
         'early':({'start':'2016-08-28','end_exclusive':'2021-01-01'},None,'early'),
         'recent':({'start':'2024-01-19','end_exclusive':'2026-10-11'},None,'recent'),
        }
        self.rt.live_cursor=Mock(return_value=self.rt.today)
        self.rt.runner=SimpleNamespace(window=Mock(return_value={'status':'complete'}))
        self.rt.key=Mock(return_value='fake')
    def test_shared_campaign_limit_and_live_priority(self):
        self.assertEqual(self.rt.caps()['cap'],1500)
        self.assertEqual(self.rt.caps()['archive'],1350)
        write_json(self.rt.store,'operations/news/budgets/finlight/2026-12-02.json',
                   {'requests_reserved':1500})
        self.rt.today+=timedelta(days=1)
        self.assertEqual(self.rt.caps()['prior'],1500)
        self.assertEqual(self.rt.caps()['cap'],1500)
        self.rt.today=date(2027,1,1)
        self.rt.campaign=False
        self.assertEqual(self.rt.caps()['archive'],0)
    def test_behind_live_preempts_archive(self):
        self.rt.live_cursor.return_value=self.rt.today-timedelta(days=1)
        self.assertEqual(fin.archive(self.rt)['status'],'live_priority')
        self.rt.key.assert_not_called()
    def test_weighted_schedule_preserves_both_cursors(self):
        with patch.object(fin,'CampaignClient'):
            first=fin.archive(self.rt)
            self.assertEqual(first['dates_today'],{'early':3,'recent':2})
            for i in range(24):
                latest=fin.archive(self.rt)
            self.assertEqual(latest['dates_today'],{'early':63,'recent':42})
            self.assertEqual(self.rt.runner.window.call_count,105)
            self.assertEqual(self.rt.cursor(self.rt.ranges['early']),date(2016,10,30))
    def test_partial_date_never_advances(self):
        self.rt.runner.window.return_value={'status':'partial','reason':'run_request_budget_reached'}
        with patch.object(fin,'CampaignClient'):
            first=fin.archive(self.rt)
        self.assertEqual(first['dates_today'],{'early':0,'recent':0})
        self.assertEqual(self.rt.cursor(self.rt.ranges['early']),date(2016,8,28))
        self.assertEqual(self.rt.runner.window.call_count,2)
