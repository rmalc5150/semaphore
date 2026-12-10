"""Apply the owner's exact 33 price exclusions without skipping other market data."""
import fcntl
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

from collection_operations import load_stored
from collection_storage import StorageSettings, now, write_json
from eodhd_universe import EODHDClient
from market_collection import collect_eodhd, enqueue, review_price_rows
from market_operations import Budget, MarketOperations
from regulatory_collection import SourceIssue
from research_contract import ROOT, digest, load_json


def require(cond, message):
    if not cond:
        raise ValueError(message)


def main():
    folder = Path(__file__).parent
    prior = load_json(folder/'applied.json')['windows']
    policy = load_json(ROOT/'config/market-reviewed-price-exclusions.json')
    decisions = {x['symbol']: x for x in policy['decisions']}
    cfg = load_json(ROOT/'config/market-operations.json')
    settings = StorageSettings.load(ROOT/cfg['storage_config'])
    store = settings.store()
    universe, taxonomy = load_json(ROOT/cfg['universe']), load_json(ROOT/cfg['taxonomy'])
    ops = MarketOperations(store, settings, cfg, universe, taxonomy)
    start, end = date(2017,1,1), date(2018,1,1)
    state_key = ops.prefix+'/historical.json'
    require(len(prior) == len(decisions) == 3 and sum(len(d['dates']) for d in decisions.values()) == 33,
            'Unexpected owner-approved scope')
    with (ROOT/'.market-collection.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state, token = load_stored(store, state_key)
        expected = {}
        for row in prior:
            symbol = row['symbol']; d = decisions[symbol]
            proof = d['evidence']
            raw = store.get(proof['key']).body
            valid, bad, _ = review_price_rows(json.loads(raw), start, end)
            require(d['provider_symbol'] == symbol and d['listing_ids'] == ops.symbols[symbol] and
                    hashlib.sha256(raw).hexdigest() == proof['sha256'] and
                    d['failure_manifest'] == row['original_failure'] and
                    sorted(b['date'] for b in bad) == d['dates'] == row['quarantined_dates'] and
                    len(valid) == row['verified_price_rows'], 'Approved dates do not match the original audited inputs')
            checkpoint = state['symbols'][symbol]
            gap = checkpoint.get('gaps', {}).get(str(start))
            prior_decision = checkpoint.get('reviewed_ohlc_windows', {}).get(str(start), {})
            require((gap and gap.get('manifest') == d['failure_manifest'] and
                     gap.get('required_price_dates') == d['dates']) or prior_decision.get('dates') == d['dates'],
                    'Historical gap changed since audit')
            scope = {'symbol':symbol, 'universe':digest(universe)}
            require(row['window_id'] == digest({'source':'eodhd_market','start':str(start),'end':str(end),
                                               'mode':'historical','scope':scope}), 'Publication identity mismatch')
            expected[symbol] = (valid, scope)
        policy_key = ops.prefix+'/price-exclusion-reviews/'+digest(policy)+'.json'
        write_json(store, policy_key, policy)
        source_cfg = load_json(ROOT/'config/eodhd-universe.json')
        limits = load_json(ROOT/'config/eodhd-quota.json')
        source = EODHDClient.configured(source_cfg)
        account = source.account()
        remaining = account['dailyRateLimit'] - account['apiRequests'] - source_cfg['daily_api_call_reserve']
        require(remaining >= 9, 'Shared EODHD reserve does not leave nine requests for the targeted replay')
        source.opener = Budget(store, {'max_requests_per_day':limits['daily_group_caps']['market']}, 9, source.opener)

        class CheckedClient:
            def get(self, path, params):
                rows, raw, url = source.get(path, params)
                if path.startswith('eod/'):
                    symbol = path.split('/',1)[1]
                    dates = set(decisions[symbol]['dates'])
                    valid, invalid, _ = review_price_rows([r for r in rows if r.get('date') not in dates], start, end)
                    if invalid or valid != expected[symbol][0]:
                        raise SourceIssue('market_preserve_previously_verified_prices', True)
                return rows, raw, url

        results = []
        for row in prior:
            symbol = row['symbol']; d = decisions[symbol]
            result = collect_eodhd(store, settings, universe, taxonomy, symbol, start, end, 'historical',
                                   CheckedClient(), ops.symbols[symbol], required_price_dates=d['dates'])
            require(result['status'] == 'complete', f'{symbol} replay not complete: {result}')
            manifest, _ = load_stored(store,result['manifest'])
            excluded = manifest['task']['scope']['reviewed_price_exclusions']
            counts = [page['record_count'] for page in manifest['pages']]
            require(len(excluded) == 1 and excluded[0]['dates'] == d['dates'] and
                    len(counts) == 3 and counts[0] == row['verified_price_rows'], 'Bad replay proof or price count')
            wid = row['window_id']
            queued, _ = load_stored(store, 'operations/market/publication-queue/'+wid+'.json')
            require(queued and queued['manifests'] in ([row['subset_manifest']], [result['manifest']]),
                    'Refusing to replace an unexpected publication')
            enqueue(store, result, 'eodhd_market', start, end, 'historical', expected[symbol][1])
            item = state['symbols'][symbol]
            item['gaps'].pop(str(start), None)
            item['next_date'] = min(item['gaps']) if item['gaps'] else item['scan_next_date']
            item['last_complete'] = result
            if item.get('window_start') == str(start) and item.get('window_end_exclusive') == str(end):
                item.update(last_result=result, last_attempt=now())
                item.pop('retry_after', None)
            item.setdefault('reviewed_ohlc_windows', {})[str(start)] = {
                'dates':d['dates'], 'policy_key':policy_key, 'prior_manifest':d['failure_manifest'],
                'manifest':result['manifest'], 'dividend_rows':counts[1], 'split_rows':counts[2]}
            results.append({**row,'subset_manifest':result['manifest'], 'dividend_rows':counts[1], 'split_rows':counts[2]})
        write_json(store,state_key,state,token)
    out = {'checked_at':now(), 'policy_key':policy_key, 'windows':results}
    (folder/'reviewed-dates-applied.json').write_text(json.dumps(out,indent=2)+'\n')
    print(json.dumps(out))


if __name__ == '__main__':
    main()
