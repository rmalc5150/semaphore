import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from additional_source_apis import get_json
from collection_storage import StorageSettings
from regulatory_collection import SourceIssue
from research_contract import ROOT, load_json
from specialist_inputs import collect, item
import specialist_window_parallel as trial
from constellation.shared_limits import INTERVALS, provider


def window(identity, start, end, source=trial.SOURCE):
    return None, identity, {'source': source, 'start': start, 'end': end}


class TestSpecialistWindowParallel(unittest.TestCase):
    def setUp(self):
        self.a = window('a', '2024-02-13', '2024-02-14')
        self.b = window('b', '2024-02-14', '2024-02-15')
        self.overlap = window('c', '2024-02-10', '2024-02-15')

    def test_actual_parallel_callback_for_independent_dates(self):
        barrier = Barrier(2, timeout=2)

        def run(row, _):
            barrier.wait()
            return row[1]

        result = list(trial.execute([self.a, self.b], {'width': 2, 'ends_at': 60},
                                    run, lambda _: True, at=lambda: 0, memory_busy=lambda: False))
        self.assertEqual({(r, w) for _, r, w in result}, {('a', 2), ('b', 2)})

    def test_overlapping_or_pressure_serialises(self):
        for second, busy in ((self.overlap, False), (self.b, True), (self.a, False)):
            result = list(trial.execute([self.a, second], {'width': 2, 'ends_at': 60},
                                        lambda r, _: r[1], lambda _: True,
                                        at=lambda: 0, memory_busy=lambda: busy))
            self.assertEqual([w for _, _, w in result], [1, 1])

    def test_stops_refilling_after_stop_and_does_not_cross_phase(self):
        phase = {'width': 1, 'ends_at': 60}
        self.assertEqual(list(trial.execute([self.a], phase, self.fail, lambda _: True,
                                           at=lambda: 60)), [])

        def throttled(_, stop):
            stop.set()
            return 'throttled'

        self.assertEqual([r for _, r, _ in trial.execute([self.a, self.b], phase, throttled,
                         lambda _: True, at=lambda: 0)], ['throttled'])

    def test_two_windows_commit_distinct_real_checkpoints(self):
        universe = load_json(ROOT / 'examples/research-contract/universe.json')
        taxonomy = load_json(ROOT / 'config/sectors.v1.json')
        windows = []
        for prior, identity, job in (self.a, self.b):
            windows.append((prior, identity, {**job, 'source_id': 'C147', 'mode': 'historical',
                'adapter': 'additional_zenodo', 'parameters': {}, 'coverage_note': 'fixture'}))
        barrier = Barrier(2, timeout=2)

        def fetch(client, job, _):
            barrier.wait()
            client.expected_records = 1
            uri = 'https://zenodo.org/records/1'
            client.save(b'{}', uri)
            return [item('1', {'fixture': True}, uri, job['start'])], None

        with TemporaryDirectory() as directory, patch('specialist_inputs.time.sleep'), patch('specialist_inputs.fetch_page', side_effect=fetch):
            settings = StorageSettings(local_root=directory)
            store = settings.store()
            run = lambda row, flag: collect(row[2], store, settings, universe, taxonomy, 1, window_stop=flag)
            output = list(trial.execute(windows, {'width': 2, 'ends_at': 60}, run, lambda _: True,
                                       at=lambda: 0, memory_busy=lambda: False))
            self.assertEqual([result['status'] for _, result, _ in output], ['complete', 'complete'])
            manifests = [json.loads(store.get(result['manifest']).body) for _, result, _ in output]
            self.assertEqual(len({m['task_id'] for m in manifests}), 2)
            self.assertTrue(all(m['exhausted'] and m['record_count'] == 1 for m in manifests))

    def test_memory_pressure_checks_nested_unit_and_shared_slice(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            membership = root / 'membership'
            group = Path('constellation.slice/constellation-workers.slice/constellation-legacy-worker@1.service')
            membership.write_text(f'0::/{group}\n')
            unit = root / group
            unit.mkdir(parents=True)
            (unit / 'memory.current').write_text('1000')
            (unit.parent / 'memory.current').write_text('2000')
            self.assertFalse(trial.pressure(membership, root))
            (unit / 'memory.current').write_text(str(768 * 1024**2))
            self.assertTrue(trial.pressure(membership, root))
            (unit / 'memory.current').write_text('1000')
            (unit.parent / 'memory.current').write_text(str(4 * 1024**3))
            self.assertTrue(trial.pressure(membership, root))
            (unit / 'memory.current').unlink()
            self.assertTrue(trial.pressure(membership, root))

    def test_file_canary_is_expiring_and_historical_only(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / 'historical-only').touch()
            marker = root / 'canary.json'
            marker.write_text('{"start": 1000, "phase_seconds": 120}')
            with patch.object(trial, 'ROOT', root), patch.object(trial, 'MARKER', marker), patch.dict('os.environ', {
                    'CONSTELLATION_ROLE': 'worker', 'CONSTELLATION_SHARED_HTTP_LIMITS': '1'}):
                args = ('historical', [trial.SOURCE], trial.SCHEDULER)
                self.assertEqual([trial.phase_for(*args, at=t)['width'] for t in (1000,1120,1240,1360)], [1,2,2,1])
                self.assertIsNone(trial.phase_for(*args, at=1480))
                self.assertIsNone(trial.phase_for('daily', *args[1:], at=1200))
                (root / 'batch-paused').touch()
                self.assertIsNone(trial.phase_for(*args, at=1200))

    def test_zenodo_throttle_stops_new_calls_without_discarding_error_evidence(self):
        stop = Event()
        client = SimpleNamespace(window_stop=stop, zenodo_requests=0, zenodo_min_remaining=None, save=MagicMock())
        response = MagicMock(status_code=429, headers={'X-RateLimit-Remaining': '0'}, links={})
        response.__enter__.return_value = response
        response.iter_content.return_value = [b'{}']
        url = 'https://zenodo.org/api/records'
        self.assertEqual(INTERVALS[provider(url)], 3)
        with patch('constellation.shared_limits.admit') as admit, patch('additional_source_apis.requests.get', return_value=response) as get:
            with self.assertRaisesRegex(SourceIssue, 'source_http_429'):
                get_json(client, url)
            with self.assertRaisesRegex(SourceIssue, 'zenodo_canary_yield'):
                get_json(client, url)
        admit.assert_called_once_with(url)
        get.assert_called_once()
        client.save.assert_called_once()
        self.assertEqual((client.zenodo_requests, client.zenodo_min_remaining), (1, 0))
