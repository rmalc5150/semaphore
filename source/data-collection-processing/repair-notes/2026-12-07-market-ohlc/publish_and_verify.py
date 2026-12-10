"""Publish the exact audited window IDs and independently query their price data."""
import argparse
import fcntl
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import boto3
from collection_operations import load_stored
from collection_storage import StorageSettings, now
from market_athena import prepare
from research_contract import ROOT, load_json
from sec_athena_pilot import run_query
from window_publication import publish_pending


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--reviewed-dates', action='store_true')
    args = parser.parse_args()
    apply = args.publish
    folder = Path(__file__).parent
    suffix = '-reviewed-dates' if args.reviewed_dates else ''
    tasks = load_json(folder / ('reviewed-dates-applied.json' if args.reviewed_dates else 'applied.json'))['windows']
    settings = StorageSettings.load(ROOT / 'config/collection-storage.s3.json')
    config = load_json(ROOT / 'config/market-athena.json')
    store = settings.store()
    windows = {row['window_id']: row for row in tasks}
    if apply:
        with (ROOT / '.market-athena.lock').open('a') as lock, TemporaryDirectory(prefix='optima-market-ohlc-') as output:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            published = publish_pending(store, settings, 'market', config, prepare, output,
                                        max_windows=len(windows), window_ids=windows)
            (folder / f'publication{suffix}.json').write_text(json.dumps(published, indent=2)+'\n')
            if published['status'] == 'failed':
                raise RuntimeError(published)

    receipts = {}
    for wid, item in windows.items():
        receipt, _ = load_stored(store, f'operations/market/publication-receipts/{wid}.json')
        if receipt is None or receipt.get('manifests') != [item['subset_manifest']]:
            raise ValueError(f'Exact verified publication not found for {wid}')
        receipts[wid] = receipt

    literals = ', '.join(f"'{wid}'" for wid in sorted(windows))
    invalid = ' OR '.join(f"(window_id = '{wid}' AND event_date IN ("+
                           ', '.join(f"'{day}'" for day in row['quarantined_dates'])+'))'
                           for wid, row in sorted(windows.items()))
    coverage_phrase = 'Reviewed price exclusions.' if args.reviewed_dates else 'Partial price coverage.'
    sql = f"""SELECT p.window_id, p.symbol, p.price_rows, p.distinct_dates, p.bad_ohlc,
       p.quarantined_dates_published, c.coverage_rows, c.partial_coverage_rows
FROM (
  SELECT window_id, symbol, count(*) AS price_rows, count(DISTINCT event_date) AS distinct_dates,
         count_if(NOT (CAST(low AS DECIMAL(30,10)) <= least(CAST(open AS DECIMAL(30,10)), CAST(close AS DECIMAL(30,10)))
           AND greatest(CAST(open AS DECIMAL(30,10)), CAST(close AS DECIMAL(30,10))) <= CAST(high AS DECIMAL(30,10)))) AS bad_ohlc,
         count_if({invalid}) AS quarantined_dates_published
  FROM {config['database']}.market_prices_windows
  WHERE window_id IN ({literals})
  GROUP BY window_id, symbol
) p JOIN (
  SELECT window_id, count(*) AS coverage_rows, count_if(coverage_note LIKE '{coverage_phrase}%') AS partial_coverage_rows
  FROM {config['database']}.market_coverage_windows
  WHERE window_id IN ({literals})
  GROUP BY window_id
) c ON p.window_id = c.window_id
ORDER BY p.window_id"""
    (folder / f'athena-check{suffix}.sql').write_text(sql+';\n')
    result = run_query(boto3.client('athena', region_name=config['region']), {'config': config}, sql)
    expected = [[wid, row['symbol'], str(row['verified_price_rows']), str(row['verified_price_rows']), '0', '0', '1', '1']
                for wid, row in sorted(windows.items())]
    verified = result['rows'] == expected
    output = {'verified': verified, 'checked_at': now(), 'query': result, 'expected': expected,
              'receipts': receipts}
    (folder / f'athena-readback{suffix}.json').write_text(json.dumps(output, indent=2)+'\n')
    print(json.dumps({'verified': verified, 'query_id': result['query_id'], 'rows': result['rows']}))
    if not verified:
        raise RuntimeError('Market price or coverage rows differ from the audited replay')


if __name__ == '__main__':
    main()
