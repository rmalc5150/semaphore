#!/usr/bin/env python3
"""Shared HKEX prices and EODHD prices/splits/dividends with explicit coverage."""
import argparse
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import json
from pathlib import Path
from urllib.parse import quote

from collection_operations import load_stored
from collection_storage import AlreadyComplete, CollectionRun, StorageSettings, now, task_spec, write_json
from disclosure_collection import finish_error
from eodhd_universe import EODHDClient
from historical_policy import historical_start
from regulatory_collection import EvidenceClient, SourceIssue, instant, require
from research_contract import ROOT, digest, load_json, seal_record
import hkex_historical_prices as hkex

VERSION='market-collection-1.0'
OHLC_INCONSISTENT = 'market_ohlc_inconsistent'
OHLC_DATES_MISSING = 'market_ohlc_repair_dates_missing'


def number(value, positive=False):
    if value is None or value=='': return None
    try: n=Decimal(str(value))
    except InvalidOperation: raise SourceIssue('market_invalid_numeric') from None
    require(n.is_finite() and n>=0 and (not positive or n>0),'market_invalid_numeric')
    return str(n)


def normalize(row,kind,start,end):
    require(isinstance(row,dict),'market_invalid_row')
    day=date.fromisoformat(row['date']); require(start<=day<end,'market_date_outside_window')
    data=dict(row)
    if kind=='prices':
        for field in ('open','high','low','close','adjusted_close','volume'):
            require(field in row,'market_price_field_missing')
            data[field]=number(row[field])
        require(all(data[k] is not None for k in ('open','high','low','close','volume')),'market_missing_ohlcv')
        if not (Decimal(data['low'])<=min(Decimal(data['open']),Decimal(data['close']))<=
                max(Decimal(data['open']),Decimal(data['close']))<=Decimal(data['high'])):
            raise SourceIssue(OHLC_INCONSISTENT, False, {
                'date': str(day), 'provider_ohlc': {k:data[k] for k in ('open','high','low','close')},
                'required_order': 'low <= open/close <= high',
                'action': 'Provider correction required; do not substitute adjusted_close or invent a price.'})
    elif kind=='dividends':
        data['value']=number(row.get('value'));require(data['value'] is not None,'market_dividend_value_missing')
        for field in ('declarationDate','recordDate','paymentDate'):
            if row.get(field): date.fromisoformat(row[field])
    elif kind=='splits':
        pieces=str(row.get('split','')).split('/')
        require(len(pieces)==2,'market_split_ratio_invalid')
        data['numerator']=number(pieces[0],True); data['denominator']=number(pieces[1],True)
        require(data['numerator'] is not None and data['denominator'] is not None,'market_split_ratio_invalid')
        data['share_multiplier']=str(Decimal(data['numerator'])/Decimal(data['denominator']))
    else: raise ValueError('unknown market kind')
    return data


def review_price_rows(data, start, end):
    """Separate contradictory bars without relaxing any other validation."""
    valid, invalid, seen = [], [], set()
    for row in data:
        try:
            valid.append(normalize(row, 'prices', start, end))
        except SourceIssue as exc:
            if exc.code != OHLC_INCONSISTENT:
                raise
            invalid.append(exc.diagnostics)
        require(row['date'] not in seen, 'market_duplicate_date_requires_review')
        seen.add(row['date'])
    return valid, invalid, seen


def record(run,symbol,kind,data,url,evidence,candidates=()):
    day=data['date']; provider_id=symbol+':'+kind+':'+day
    return seal_record({'document_type':'collected_record','schema_version':'1.0',
        'source':run.spec['source'],'dataset':'market_records','source_record_id':provider_id,
        'source_record_id_basis':'documented_composite','source_url':url,
        'universe_version':run.universe['universe_version'],'company_ids':[],'listing_ids':[],
        'product_ids':[],'person_ids':[],'entity_match_status':'unresolved',
        'event_at':{'value':day,'precision':'day','source_timezone':None},'available_at':None,
        'source_updated_at':None,'ingested_at':now(),'availability_basis':'unknown','availability_evidence':[],
        'run_id':run.run_id,'payload':{'symbol':symbol,'kind':kind,'data':data,
            'candidate_listing_ids':list(candidates),'source_evidence':list(evidence),
            'coverage_note':'Current provider observation. Listing links are candidates. Adjusted prices can incorporate later actions; historical feature availability is not established.'}})


def spec(universe,taxonomy,source,start,end,mode,scope):
    return task_spec(source,'market_records',mode,instant(start),instant(end),scope,VERSION,universe,taxonomy)


def reviewed_price_exclusions(symbol, candidates, requests):
    """Match owner-reviewed dates to the exact listing and provider segment."""
    policy = load_json(ROOT/'config/market-reviewed-price-exclusions.json')
    require(policy.get('version') == 1 and policy.get('source') == 'eodhd_market' and
            policy.get('kind') == 'prices', 'market_invalid_reviewed_price_policy')
    reviews = []
    for decision in policy['decisions']:
        if decision['symbol'] != symbol or sorted(decision['listing_ids']) != sorted(candidates):
            continue
        for provider, start, end in requests:
            if decision['provider_symbol'] != provider:
                continue
            days = sorted({day for day in decision['dates'] if start <= date.fromisoformat(day) < end})
            if days:
                reviews.append({**decision, 'dates': days, 'reviewed_on': policy['reviewed_on'],
                                'reviewer': policy['reviewer'], 'reason': policy['reason']})
    return reviews


def collect_eodhd(store,settings,universe,taxonomy,symbol,start,end,mode,client,candidates=(),refresh=False,symbol_mapping=None,required_price_dates=()):
    require(start<end and (end-start).days<=366,'market_window_must_be_bounded_to_one_year')
    required_dates = set(required_price_dates)
    require(all(start <= date.fromisoformat(day) < end for day in required_dates),
            'market_required_price_date_outside_window')
    scope={'symbol':symbol,'kinds':['prices','dividends','splits'],'candidate_listing_ids':sorted(candidates),'end_policy':'exclusive'}
    from market_symbol_mappings import segments, validate as validate_mapping
    if symbol_mapping:
        validate_mapping(symbol_mapping, symbol, candidates)
    requests = segments(symbol, start, end, symbol_mapping)
    mapped = any(request_symbol != symbol for request_symbol, _, _ in requests)
    if mapped:
        scope['reviewed_symbol_mapping'] = symbol_mapping
    price_reviews = reviewed_price_exclusions(symbol, candidates, requests)
    if price_reviews:
        scope['reviewed_price_exclusions'] = price_reviews
    try: run=CollectionRun.start(store,spec(universe,taxonomy,'eodhd_market',start,end,mode,scope),universe,taxonomy,settings,resume=not refresh,refresh=refresh)
    except AlreadyComplete as exc: return {'status':'complete','manifest':str(exc),'already_complete':True}
    evidence=EvidenceClient(store,'eodhd_market')
    try:
        jobs=[('prices','eod'),('dividends','div'),('splits','splits')]
        offset=int(run.cursor or 0)
        while not run.exhausted and offset<len(jobs):
            kind,path=jobs[offset]; evidence.evidence=[]
            records = []
            for request_symbol, segment_start, segment_end in requests:
                evidence.evidence = []
                data,raw,url=client.get(path+'/'+quote(request_symbol,safe=''),{'from':str(segment_start),'to':str(segment_end-timedelta(days=1)),'order':'a'})
                require(isinstance(data,list),'market_response_not_list'); evidence.save(raw,url)
                if kind == 'prices':
                    skipped = {day for review in price_reviews if review['provider_symbol'] == request_symbol
                               for day in review['dates'] if segment_start <= date.fromisoformat(day) < segment_end}
                    to_validate = [row for row in data if not (isinstance(row, dict) and row.get('date') in skipped)]
                    rows, invalid, present = review_price_rows(to_validate, segment_start, segment_end)
                    missing = sorted(day for day in required_dates - present - skipped
                                     if segment_start <= date.fromisoformat(day) < segment_end)
                    if invalid or missing:
                        raise SourceIssue(OHLC_INCONSISTENT if invalid else OHLC_DATES_MISSING, False,
                            {**(invalid[0] if invalid else {}), 'invalid_bars': invalid, 'missing_dates': missing,
                             'provider_symbol': request_symbol})
                else:
                    rows=[normalize(r,kind,segment_start,segment_end) for r in data]
                    dates=[r['date'] for r in rows];require(len(dates)==len(set(dates)),'market_duplicate_date_requires_review')
                # An empty price history is not evidence that a listing had no sessions.
                if kind == 'prices' and not rows and len(skipped) != (segment_end - segment_start).days:
                    # Empty windows may precede listing or follow the last available
                    # quote. Preserve a bounded source-history probe for diagnosis,
                    # while keeping this window incomplete rather than inventing prices.
                    probe_end = datetime.now(timezone.utc).date()
                    history, raw_history, history_url = client.get(path+'/'+quote(request_symbol,safe=''),
                        {'from': str(historical_start()), 'to': str(probe_end-timedelta(days=1)), 'order': 'a'})
                    require(isinstance(history, list), 'market_response_not_list')
                    evidence.save(raw_history, history_url)
                    dates = sorted(date.fromisoformat(r['date']).isoformat() for r in history)
                    diagnostics = {'symbol': symbol, 'provider_symbol': request_symbol, 'window_start': str(segment_start), 'window_end_exclusive': str(segment_end),
                        'provider_first_price': dates[0] if dates else None,
                        'provider_last_price': dates[-1] if dates else None,
                        'observed_price_rows': len(dates), 'evidence': evidence.evidence,
                        'coverage': 'Provider availability only; does not prove listing dates or absence of trading.'}
                    write_json(store, run.state['manifest_prefix']+'/price-availability.json', diagnostics)
                    raise SourceIssue('market_empty_price_window_unverified', True, diagnostics)
                for row in rows:
                    result = record(run,symbol,kind,row,url,evidence.evidence,candidates)
                    if mapped:
                        result['payload'].update(provider_symbol=request_symbol, symbol_mapping=symbol_mapping)
                        result = seal_record(result)
                    records.append(result)
            offset+=1;run.commit_page(records,next_cursor=str(offset) if offset<len(jobs) else None,exhausted=offset==len(jobs))
        return {'status':'complete','records':run.state['record_count'],'manifest':run.finish('complete',expected_records=run.state['record_count'])}
    except (Exception,KeyboardInterrupt) as exc:
        result = finish_error(run,exc,evidence.evidence)
        if result.get('reason') in {OHLC_INCONSISTENT, OHLC_DATES_MISSING}:
            proof = exc.diagnostics
            reviewed_days = {day for review in price_reviews for day in review['dates']}
            result['required_price_dates'] = sorted((required_dates - reviewed_days) | {r['date'] for r in proof['invalid_bars']})
        return result


def collect_hkex(store,settings,universe,taxonomy,day,mode,loader=None,max_boards=2):
    end=day+timedelta(days=1)
    try: run=CollectionRun.start(store,spec(universe,taxonomy,'hkex_prices',day,end,mode,{'boards':['Main Board','GEM'],'selection':'all_quoted_instruments'}),universe,taxonomy,settings,resume=True)
    except AlreadyComplete as exc: return {'status':'complete','manifest':str(exc),'already_complete':True}
    evidence=EvidenceClient(store,'hkex_prices'); loader=loader or hkex.get_sheet
    try:
        offset=int(run.cursor or 0);processed=0
        while not run.exhausted and offset<2:
            if processed>=max_boards: raise SourceIssue('board_limit',True)
            board=('Main Board','GEM')[offset];evidence.evidence=[]
            try: document,url=loader(day,board)
            except FileNotFoundError: raise SourceIssue('hkex_sheet_unavailable_not_verified_holiday',True) from None
            # The sheet must identify the requested date, not just parse as a table.
            import re
            visible=__import__('html').unescape(re.sub('<[^>]+>',' ',document))
            date_tokens=(day.strftime('%d/%m/%Y'),day.strftime('%d/%m/%y'),day.strftime('%d %b %Y').upper(),day.strftime('%d %B %Y').upper(),day.strftime('%Y-%m-%d'))
            require(any(t in visible.upper() for t in date_tokens),'hkex_sheet_date_unverified')
            evidence.save(document.encode(),url)
            quotes=hkex.parse_sheet(document,day,board);require(quotes,'hkex_empty_sheet')
            seen=set();records=[]
            for q in quotes:
                require(q.code not in seen,'hkex_duplicate_code');seen.add(q.code)
                data=asdict(q); data.update(date=str(day),close=number(q.closing_price),high=number(q.high),low=number(q.low),volume=number(q.shares_traded),adjusted_close=None,open=None)
                candidates=[l['listing_id'] for l in universe['listings'] if l['exchange_mic']=='XHKG' and l['ticker'].zfill(5)==q.code.zfill(5) and l['review_status']!='rejected']
                records.append(record(run,q.code.zfill(5)+'.HK','prices',data,url,evidence.evidence,candidates))
            offset+=1;processed+=1
            run.commit_page(records,next_cursor=str(offset) if offset<2 else None,exhausted=offset==2)
        return {'status':'complete','records':run.state['record_count'],'manifest':run.finish('complete',expected_records=run.state['record_count'])}
    except (Exception,KeyboardInterrupt) as exc:return finish_error(run,exc,evidence.evidence)


def enqueue(store,result,source,start,end,mode,scope):
    if result['status']!='complete':return
    wid=digest({'source':source,'start':str(start),'end':str(end),'mode':mode,'scope':scope})
    key='operations/market/publication-queue/'+wid+'.json';old,token=load_stored(store,key)
    item={'window_id':wid,'manifests':[result['manifest']],'start':str(start),'end_exclusive':str(end),'source':source,'queued_at':now()}
    if not old or old['manifests']!=item['manifests']:write_json(store,key,item,token)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('source',choices=['hkex','eodhd']);p.add_argument('mode',choices=['daily','historical'])
    p.add_argument('--start',type=date.fromisoformat);p.add_argument('--end',type=date.fromisoformat);p.add_argument('--symbol')
    p.add_argument('--dry-run',action='store_true');p.add_argument('--output',type=Path)
    a=p.parse_args(); today=datetime.now(timezone.utc).date()
    start=a.start or (historical_start() if a.mode=='historical' else today-timedelta(days=1));end=a.end or (today if a.mode=='daily' else None)
    if end is None or not start<end<=today:p.error('require completed-day start < exclusive end <= today')
    if a.source=='hkex' and end!=start+timedelta(days=1):p.error('HKEX bounded invocation requires one day; use the runner for ranges')
    if a.source=='eodhd' and not a.symbol:p.error('--symbol required')
    if a.dry_run:print(json.dumps({'source':a.source,'start':str(start),'end_exclusive':str(end)}));return 0
    settings=StorageSettings.load(ROOT/'config/collection-storage.s3.json');store=settings.store()
    u=load_json(ROOT/'config/company-universe.v0.3.json');t=load_json(ROOT/'config/sectors.v1.json')
    with (ROOT/'.market-collection.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if a.source=='hkex':result=collect_hkex(store,settings,u,t,start,a.mode)
        else:
            candidates=[i['entity_id'] for i in u['external_identifiers'] if i['system']=='eodhd_symbol' and i['value']==a.symbol and i['review_status']!='rejected']
            result=collect_eodhd(store,settings,u,t,a.symbol,start,end,a.mode,EODHDClient.configured(load_json(ROOT/'config/eodhd-universe.json')),candidates)
        enqueue(store,result,'eodhd_market' if a.source=='eodhd' else 'hkex_prices',start,end,a.mode,{'symbol':a.symbol,'universe':digest(u)})
        if a.output:a.output.write_text(json.dumps(result,indent=2)+'\n')
        print(json.dumps(result));return 0 if result['status']=='complete' else 2 if result['status']=='partial' else 1

if __name__=='__main__':raise SystemExit(main())
