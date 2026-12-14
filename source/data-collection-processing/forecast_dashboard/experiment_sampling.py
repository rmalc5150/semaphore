"""Freeze a reproducible cross-source sample of point-in-time evidence."""
from collections import defaultdict
from heapq import heapify, heappop, heappush
import math
from random import Random

from forecast_workflow import clock, qualified_availability, sha256, verified_releases, write


def allocate(capacities, size, weights, rng):
    """Maximize source breadth before distributing remaining draws by weight."""
    weight = {key: weights.get(key, 1) for key in capacities}
    priority = {key: -math.log1p(-rng.random()) / weight[key] for key in sorted(capacities)}
    order = sorted(priority, key=priority.get)
    counts = {key: 0 for key in order}
    for key in order[:size]:
        counts[key] = 1
    remaining = size - sum(counts.values())
    queue = [(1 / weight[key], priority[key], key) for key in order if capacities[key] > 1]
    heapify(queue)
    while remaining and queue:
        _, tie, key = heappop(queue)
        counts[key] += 1
        remaining -= 1
        if counts[key] < capacities[key]:
            heappush(queue, (counts[key] / weight[key], tie, key))
    return counts


def create_sample(run, request, output):
    import pyarrow.parquet as pq

    cutoff = clock(request['cutoff'])
    excluded = set(request['exclude'])
    weights = request['weights']
    releases = verified_releases(run)
    by_source = defaultdict(list)
    capacities = defaultdict(int)
    hashes, seen = {}, set()
    fields = ['observation_id', 'source_key', 'batch_id', 'as_of_projection_eligible',
              'evidence_known_at_utc', 'clock_basis']
    eligible = 0
    write(output / 'progress.json', {'message': 'Scanning verified releases', 'current': 0, 'total': len(releases)})
    for index, release in enumerate(releases, 1):
        batch_id = release['batch_id']
        path = run / 'publication' / f'{batch_id}.parquet'
        hashes[batch_id] = release['parquet_sha256']
        parquet = pq.ParquetFile(path)
        if parquet.metadata.num_rows != release['observations']:
            raise ValueError(f'Unexpected row count for {batch_id}')
        for batch in parquet.iter_batches(batch_size=4096, columns=fields):
            for row in batch.to_pylist():
                obs, key = row['observation_id'], row['source_key']
                if not (obs and key) or obs in seen or row['batch_id'] != batch_id:
                    raise ValueError(f'Duplicate or invalid observation in {batch_id}')
                seen.add(obs)
                available = qualified_availability(row)
                if available is None or available > cutoff:
                    continue
                eligible += 1
                if key in excluded:
                    continue
                capacities[key] += 1
                by_source[key].append((obs, batch_id))
        write(output / 'progress.json', {'message': 'Scanning verified releases', 'current': index,
                                          'total': len(releases), 'eligible': eligible})
    if not capacities:
        return {'state': 'blocked', 'message': 'No eligible observations match this cutoff and source policy.'}
    rng = Random(request['seed'])
    counts = allocate(capacities, request['size'], weights, rng)
    assignment = {}
    for key in sorted(counts):
        for obs, batch_id in rng.sample(sorted(by_source[key]), counts[key]):
            batch = assignment.setdefault(batch_id, {'parquet_sha256': hashes[batch_id], 'observations': {}})
            batch['observations'][obs] = key
    summary = {'requested': request['size'], 'selected': sum(counts.values()), 'eligible': sum(capacities.values()),
               'selected_sources': sum(n > 0 for n in counts.values()), 'seed': request['seed'],
               'cutoff': request['cutoff'], 'excluded': request['exclude'], 'weights': weights,
               'allocation': {key: {'available': capacities[key], 'selected': counts[key]} for key in sorted(counts)}}
    path = output / 'sample.json'
    write(path, {'schema_version': 1, 'configuration': request['configuration'], 'fingerprint': request['fingerprint'],
                 'summary': summary, 'assignment': assignment})
    return {'state': 'complete', 'sample_sha256': sha256(path), 'sample': summary,
            'message': 'Sample assigned' if summary['selected'] == summary['requested']
            else 'Sample assigned from all eligible observations. The requested size exceeded availability.'}
