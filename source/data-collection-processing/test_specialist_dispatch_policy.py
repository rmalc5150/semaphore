from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from contextlib import contextmanager

from constellation.control import Control, PRIORITY_SOURCE_KEYS, worker_memory_at_limit
from constellation.specialist_dispatch_policy import next_gate


class DispatchPolicyTests(TestCase):
    def test_source_cooldown_takes_precedence_and_expires(self):
        state = {'source_retries': {'test': '1970-01-01T00:03:00Z'}}
        self.assertEqual(next_gate(state, 'test', 90), ('source_cooldown', 180))
        self.assertIsNone(next_gate(state, 'test', 180))

    def test_only_proven_all_window_wait_can_skip_a_source(self):
        state = {'jobs': {'a': {'source':'test','status':'failed','retry_after':'1970-01-01T00:02:00Z'},
                          'b': {'source':'test','status':'partial','retry_after':'1970-01-01T00:04:00Z'}}}
        self.assertIsNone(next_gate(state, 'test', 90, remaining=3))
        self.assertEqual(next_gate(state, 'test', 90, remaining=2), ('all_windows_in_retry_wait', 120))
        self.assertIsNone(next_gate(state, 'test', 120, remaining=2))

    def test_memory_reads_nested_shared_slice(self):
        with TemporaryDirectory() as d:
            root=Path(d); membership=root/'self.cgroup'
            memory=root/'constellation.slice'/'constellation-workers.slice'/'memory.current'
            memory.parent.mkdir(parents=True)
            membership.write_text('0::/constellation.slice/constellation-workers.slice/constellation-legacy-worker@1.service\n')
            memory.write_text(str(2*1024**3))
            self.assertFalse(worker_memory_at_limit(4.5,membership,root))
            memory.write_text(str(5*1024**3))
            self.assertTrue(worker_memory_at_limit(4.5,membership,root))
            memory.unlink()
            self.assertTrue(worker_memory_at_limit(4.5,membership,root))

    def test_priority_is_bounded_and_does_not_change_per_source_leases(self):
        cursor=Mock(); cursor.fetchone.return_value=None
        @contextmanager
        def db():
            yield cursor
        c=Control.__new__(Control);c.config={};c.db=db
        c.get=lambda key:{'enabled':True,'stop_after_epoch':9999999999}
        with patch.dict('os.environ',{'CONSTELLATION_ROLE':'worker'}),patch.object(Path,'is_file',return_value=True):
            c.claim_next('example',kind='legacy')
        sql,args=cursor.execute.call_args.args
        self.assertIn('updated_at <= UNIX_TIMESTAMP()-180 THEN 0',sql)
        self.assertIn('ELSE 1 END',sql)
        self.assertEqual(tuple(args[-2:]),PRIORITY_SOURCE_KEYS)
