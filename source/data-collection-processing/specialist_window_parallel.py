"""A two-window historical Zenodo canary, under its existing route lease."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import math
import os
from pathlib import Path
from threading import Event
import time


SOURCE = 'zenodo_research_artifacts_and_usage'
ROOT = Path('/opt/constellation')
MARKER = ROOT / 'tmp/zenodo-window-canary.json'
SCHEDULER = 'constellation-backfill/specialist-schedulers/constellation-specialist-' + SOURCE + '.service'


def phase_for(mode, sources, scope, at=None):
    if (mode != 'historical' or sources != [SOURCE] or scope != SCHEDULER
            or os.environ.get('CONSTELLATION_ROLE') != 'worker'
            or os.environ.get('CONSTELLATION_SHARED_HTTP_LIMITS') != '1'
            or not (ROOT / 'historical-only').is_file()
            or (ROOT / 'batch-paused').exists()):
        return None
    try:
        data = json.loads(MARKER.read_text())
        at = time.time() if at is None else at
        start, seconds = data['start'], data['phase_seconds']
        if not (math.isfinite(start) and type(seconds) is int and 120 <= seconds <= 900):
            return None
        index = math.floor((at - start) / seconds)
        widths = (1, 2, 2, 1)
        if 0 <= index < len(widths):
            return {'phase': index + 1, 'width': widths[index],
                    'ends_at': start + (index + 1) * seconds}
    except (OSError, ValueError, TypeError, KeyError):
        pass  # If the marker is absent, invalid or expired, retain serial capture.
    return None


def independent(a, b):
    return (a[1] != b[1] and a[2]['source'] == b[2]['source'] == SOURCE
            and (a[2]['end'] <= b[2]['start'] or b[2]['end'] <= a[2]['start']))


def pressure(membership=Path('/proc/self/cgroup'), root=Path('/sys/fs/cgroup')):
    # Check the current legacy worker unit and the shared pool. The unit has
    # a smaller ceiling than the pool, and they account for separate pressure.
    try:
        for line in membership.read_text().splitlines():
            if not line.startswith('0::'):
                continue
            parts = Path(line[3:].lstrip('/')).parts
            if 'constellation-workers.slice' not in parts:
                return True
            index = parts.index('constellation-workers.slice') + 1
            unit = root.joinpath(*parts[:index + 1])
            if unit == root.joinpath(*parts[:index]) or not unit.name.startswith('constellation-legacy-worker'):
                return True
            for path, cap in ((unit, 768 * 1024**2), (root.joinpath(*parts[:index]), 3.5 * 1024**3)):
                if int((path / 'memory.current').read_text()) >= cap:
                    return True
            return False
    except (OSError, ValueError):
        return True
    return True


def execute(ordered, phase, run, eligible, *, at=time.time, memory_busy=pressure):
    """Yield finished outcomes to the sole scheduler writer, never allow two writers for a date."""
    pending = list(ordered)
    stop = Event()
    with ThreadPoolExecutor(max_workers=phase['width']) as pool:
        try:
            while pending and not stop.is_set() and at() < phase['ends_at']:
                first = pending.pop(0)
                if not eligible(first):
                    continue
                paired = None
                if phase['width'] == 2 and not memory_busy():
                    paired = next((i for i, second in enumerate(pending)
                                   if independent(first, second) and eligible(second)), None)
                wave = [first] if paired is None else [first, pending.pop(paired)]
                futures = {pool.submit(run, row, stop): row for row in wave}
                while futures:
                    done, _ = wait(futures, return_when=FIRST_COMPLETED)
                    for future in done:
                        row = futures.pop(future)
                        yield row, future.result(), len(wave)
        finally:
            # On SIGINT or a scheduler error, stop issuing pages and let an
            # in-flight result finish its conditional S3 checkpoint normally.
            stop.set()
