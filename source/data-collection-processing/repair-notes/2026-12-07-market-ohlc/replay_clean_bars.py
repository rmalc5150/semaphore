"""Recover the valid prices from the three audited EODHD windows, not full coverage."""
import argparse
from datetime import date, datetime, timedelta, timezone
import fcntl
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from collection_operations import load_stored
from collection_storage import AlreadyComplete, CollectionRun, StorageSettings, now, write_json
from market_collection import OHLC_INCONSISTENT, enqueue, record, review_price_rows, spec
from market_operations import MarketOperations, defer_ohlc_window
from research_contract import ROOT, digest, load_json


def require(value, message):
    if not value:
        raise ValueError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    apply = parser.parse_args().apply
    folder = Path(__file__).parent
    inputs = load_json(folder / 'before.json')
    rechecked = {x['symbol']: x for x in load_json(folder / 'reprobe.json')}
    config = load_json(ROOT / 'config/market-operations.json')
    settings = StorageSettings.load(ROOT / config['storage_config'])
    store = settings.store()
    universe = load_json(ROOT / config['universe'])
    taxonomy = load_json(ROOT / config['taxonomy'])
    ops = MarketOperations(store, settings, config, universe, taxonomy)
    audit = []
    with (ROOT / '.market-collection.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state_key = ops.prefix + '/historical.json'
        state, token = load_stored(store, state_key)
        prepared = []
        for entry in inputs:
            symbol, begin, end = (entry[name] for name in ('symbol', 'start', 'end_exclusive'))
            start, stop = date.fromisoformat(begin), date.fromisoformat(end)
            item = state['symbols'][symbol]
            result = entry['result']
            require(entry['lane'] == 'historical' and len(entry['inputs']) == 1, 'Only audited historical price inputs')
            require(item['last_result'] == result and item['window_start'] == begin and
                    item['window_end_exclusive'] == end and result['reason'] == OHLC_INCONSISTENT,
                    f'{symbol} failure changed since audit, refusing rewrite')
            old, _ = load_stored(store, result['manifest'])
            task = old['task']
            logical = {'symbol': symbol, 'universe': digest(universe)}
            require(task == spec(universe, taxonomy, 'eodhd_market', start, stop, 'historical', {
                'symbol': symbol, 'kinds': ['prices', 'dividends', 'splits'],
                'candidate_listing_ids': ops.symbols[symbol], 'end_policy': 'exclusive'}), 'Source task mismatch')
            parent, _ = load_stored(store, 'checkpoints/' + old['task_id'] + '/head.json')
            require(parent['terminal_manifest'] == result['manifest'] and parent['status'] == 'failed', 'Not current failed scope')
            proof = entry['inputs'][0]['evidence']
            sha = proof['sha256']
            raw = store.get(proof['key']).body
            url = urlsplit(proof['source_url'])
            require(proof['key'] == 'source_documents/eodhd_market/' + sha and
                    hashlib.sha256(raw).hexdigest() == sha == rechecked[symbol]['sha256'] and
                    url.scheme == 'https' and url.hostname == 'eodhd.com' and url.path == '/api/eod/' + symbol and
                    parse_qs(url.query) == {'fmt': ['json'], 'from': [begin],
                                           'to': [str(stop - timedelta(days=1))], 'order': ['a']},
                    'Provider evidence does not match the exact rechecked scope')
            rows, invalid, _ = review_price_rows(json.loads(raw), start, stop)
            days = sorted(r['date'] for r in invalid)
            require(bool(rows and days) and days == sorted(r['date'] for r in rechecked[symbol]['invalid_rows']),
                    'Invalid rows changed since audit')
            wid = digest({'source': 'eodhd_market', 'start': begin, 'end': end, 'mode': 'historical', 'scope': logical})
            subset = spec(universe, taxonomy, 'eodhd_market', start, stop, 'historical', {
                'symbol': symbol, 'kinds': ['prices'], 'candidate_listing_ids': ops.symbols[symbol], 'end_policy': 'exclusive',
                'coverage_selection': 'ohlc_valid_price_subset', 'quarantined_dates': days,
                'original_response_sha256': sha, 'original_failed_manifest': result['manifest']})
            queued, _ = load_stored(store, 'operations/market/publication-queue/' + wid + '.json')
            prior_receipt, _ = load_stored(store, 'operations/market/publication-receipts/' + wid + '.json')
            if queued or prior_receipt:
                head, _ = load_stored(store, f'checkpoints/task_{digest(subset)}/head.json')
                require(head and head['status'] == 'complete' and head['task'] == subset and queued and
                        queued['manifests'] == [head['terminal_manifest']],
                        f'{symbol} already has a different publication; do not replace it')
            prepared.append((symbol, start, stop, item, result, proof, rows, days, wid, logical, subset))
        # Validate all three inputs and check all canonical partition slots before writing.
        for symbol, start, stop, item, result, proof, rows, days, wid, logical, subset in prepared:
            report = {'symbol': symbol, 'window_id': wid, 'verified_price_rows': len(rows), 'quarantined_dates': days}
            if apply:
                try:
                    run = CollectionRun.start(store, subset, universe, taxonomy, settings, resume=True)
                except AlreadyComplete as exc:
                    manifest = str(exc)
                else:
                    if not run.exhausted:
                        run.commit_page([record(run, symbol, 'prices', r, proof['source_url'], [proof],
                                                ops.symbols[symbol]) for r in rows], exhausted=True)
                    manifest = run.finish('complete', expected_records=len(rows))
                enqueue(store, {'status': 'complete', 'manifest': manifest}, 'eodhd_market', start, stop, 'historical', logical)
                defer_ohlc_window(item, start, stop, {**result, 'required_price_dates': days},
                                  datetime.now(timezone.utc).date(), retry_gap=True)
                item['gaps'][str(start)].update(valid_price_subset_manifest=manifest, price_subset_rows=len(rows))
                report.update(subset_manifest=manifest, original_failure=result['manifest'])
            audit.append(report)
        if apply:
            write_json(store, state_key, state, token)
    doc = {'mode': 'apply' if apply else 'check', 'checked_at': now(), 'windows': audit}
    print(json.dumps(doc))
    (folder / ('applied.json' if apply else 'preflight.json')).write_text(json.dumps(doc, indent=2)+'\n')


if __name__ == '__main__':
    main()
