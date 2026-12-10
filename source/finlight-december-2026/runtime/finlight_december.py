#!/usr/bin/env python3
"""Finlight-only worker using the existing S3 window identities and manifests."""
import argparse
from datetime import date, datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.request import urlopen

import boto3
from collection_operations import load_stored
from collection_storage import Conflict, StorageSettings, now, write_json
import finlight_backfill as backfill
from news_collection import NewsClient, targets
from news_operations import NewsOperations
from regulatory_collection import SourceIssue
from research_contract import ROOT, digest, load_json
from source_pauses import is_paused

WORK = Path(os.environ.get('FINLIGHT_WORK', '/var/lib/optima-finlight'))
POLICY = ROOT/'config/finlight-december.json'
PREFIX = 'operations/news/finlight-december-2026'
DAY = timedelta(days=1)
HISTORICAL_ORIGIN = date(2016, 1, 1)

def utcdate():
    return datetime.now(timezone.utc).date()

def days(start, stop):
    while start < stop:
        yield start
        start += DAY

def get(store, key):
    return load_stored(store,key)[0]

def save(store,key,value):
    for _ in range(4):
        _, token=load_stored(store,key)
        try:
            write_json(store,key,value,token)
            return
        except Conflict:
            continue
    raise RuntimeError('finlight state write contended')

def emit(value):
    print(json.dumps(value,sort_keys=True),flush=True)

class Runtime:
    def __init__(self):
        self.policy=load_json(POLICY)
        self.settings=StorageSettings.load(ROOT/'config/collection-storage.s3.json')
        self.store=self.settings.store()
        self.runner=NewsOperations(self.store,self.settings,load_json(ROOT/'config/news-operations.json'))
        self.runner.finlight_archive_slices=True
        self.runner.config={**self.runner.config,'max_pages':12}
        self.today=utcdate()
        self.start=date.fromisoformat(self.policy['balance_at'])
        self.end=date.fromisoformat(self.policy['campaign_end_exclusive'])
        self.primary=backfill.setup()
        self.early=backfill.earlier_archive(*self.primary[:2])
        self.ranges={'early':self.early,'recent':self.primary}
        assert self.runner.prefix.endswith(self.policy['expected_live_identity'])
        assert all(a[2].endswith(self.policy['expected_archive_identities'][name])
                   for name,a in self.ranges.items())
        self.campaign=self.start <= self.today < self.end

    def key(self):
        s=boto3.client('secretsmanager',region_name=self.settings.region)
        return json.loads(s.get_secret_value(SecretId=self.policy['worker_secret_id'])['SecretString'])['finlight-api-key']

    def cursor(self, archive, kind='collection'):
        ctrl,_,prefix=archive
        return date.fromisoformat((get(self.store,prefix+'/'+kind+'.json') or {}).get('next_date',ctrl['start']))

    def cutoff(self,archive):
        return date.fromisoformat(archive[0]['end_exclusive'])

    def live_cursor(self):
        return date.fromisoformat((get(self.store,self.runner.prefix+'/finlight/daily.json') or {})
                                  .get('next_date',self.runner.config['daily_origin']))

    def window_id(self, day, mode):
        config=self.primary[1] if mode=='historical' else self.runner.daily
        return digest({'provider':'finlight','date':str(day),'mode':mode,
                       'universe':digest(self.runner.universe),
                       'targets':targets(config,self.runner.universe,[],[])})

    def reserved(self, day):
        return (get(self.store,f'operations/news/budgets/finlight/{day}.json') or {}).get('requests_reserved',0)

    def caps(self):
        if not self.campaign:
            return {'live':self.policy['live_priority_reserve'],'archive':0,'content':0}
        # Whole first UTC day is charged, even if some calls preceded the
        # user's dashboard reading. We do not assume or spend a second reset.
        cache=WORK/f'credit-before-{self.today}.json'
        if cache.exists():
            prior=int(cache.read_text())
        else:
            prior=sum(self.reserved(d) for d in days(self.start,self.today))
            with NamedTemporaryFile(mode='w',dir=WORK,delete=False) as temporary:
                temporary.write(str(prior))
            Path(temporary.name).replace(cache)
        remaining=max(0,self.policy['campaign_credit_limit']-prior)
        # Midday capacity is computed against absolute daily counts, including
        # the pre-migration reservations, not as an extra bucket.
        cap=min(self.policy['max_total_per_utc_day'],remaining//(self.end-self.today).days)
        live=min(cap,self.policy['live_priority_reserve'])
        content=min(cap-live,self.policy.get('content_credit_reserve',0))
        return {'live':cap,'archive':max(0,cap-live-content),'content':max(0,cap-live),
                'live_reserve':live,'cap':cap,'prior':prior,'remaining_at_start_of_day':remaining}

class CampaignClient(NewsClient):
    def __init__(self, rt, key, cap, allowance):
        self.rt=rt
        self.cooldown=PREFIX+'/provider-cooldown.json'
        super().__init__(rt.store,'finlight',key,cap,allowance,opener=self.open)
        # Keep the full-text task version in the spec. Deferral changes only
        # what newly collected records say about content, not resume identity.
        self.defer_full_text=True

    def open(self, request, timeout):
        try:
            return urlopen(request,timeout=timeout)
        except HTTPError as exc:
            if exc.code==429:
                try:
                    raw=exc.read(4096).lower()
                except OSError:
                    raw=b''
                exhausted=any(x in raw for x in (b'token limit',b'monthly',b'current period'))
                stop=(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat()
                save(self.store,self.cooldown,{'status':'billing_quota' if exhausted else 'burst',
                     'until':stop,'recorded_at':now()})
            raise

    def reserve(self):
        if utcdate()!=self.rt.today:
            raise SourceIssue('finlight_utc_budget_day_changed',True)
        # Check once at the start of the client and immediately after a 429.
        stamp=get(self.store,self.cooldown) if not hasattr(self,'_cooldown_checked') else self._cooldown_checked
        self._cooldown_checked=stamp
        if stamp and (stamp['status']=='billing_quota' or stamp['until']>now().replace('Z','+00:00')):
            raise SourceIssue('finlight_provider_cooldown',True)
        for _ in range(4):
            try:
                return super().reserve()
            except Conflict:
                continue
        raise SourceIssue('finlight_shared_budget_contended',True)

def live(rt):
    cap=rt.caps()['live']
    if cap<1:
        return {'status':'campaign_credit_limit','lane':'live'}
    key=rt.key()
    rt.runner.selected_providers=('finlight',)
    limit={'daily':min(cap,105),'reconcile':min(cap,35)}
    result=rt.runner.run(lambda p,l:CampaignClient(rt,key,cap,limit[l]),
                         today=rt.today,lanes=('daily','reconcile'))
    return {'status':result['status'],'next_date':str(rt.live_cursor()),
            'results':[{k:x.get(k) for k in ('date','lane','status','reason','queue_key')}
                       for x in result['results']]}

def archive(rt):
    if not rt.campaign:
        return {'status':'outside_december_schedule'}
    if rt.live_cursor()<rt.today:
        return {'status':'live_priority','live_next':str(rt.live_cursor())}
    cap=rt.caps()['archive']
    if cap<=rt.reserved(rt.today):
        return {'status':'archive_credit_limit'}
    start={name:rt.cursor(r) for name,r in rt.ranges.items()}
    marker=PREFIX+f'/paces/{rt.today}.json'
    initial=get(rt.store,marker)
    if not initial:
        initial={'start':{k:str(v) for k,v in start.items()},'logged_at':now()}
        save(rt.store,marker,initial)
    counts={k:(v-date.fromisoformat(initial['start'][k])).days for k,v in start.items()}
    completed=lambda name:rt.cursor(rt.ranges[name])>=rt.cutoff(rt.ranges[name])
    plan=rt.policy['dates_per_day']; per_run=rt.policy['dates_per_invocation']
    key=None
    output={}
    all_dates=sum(counts.values())
    for name,r in rt.ranges.items():
        buddy='recent' if name=='early' else 'early'
        if completed(name):
            continue
        remaining=max(0,(sum(plan.values()) if completed(buddy) else plan[name])-counts[name])
        n=min(remaining, sum(plan.values())-all_dates,
              sum(per_run.values()) if completed(buddy) else per_run[name])
        if n<=0:
            continue
        if rt.reserved(rt.today)>=cap:
            break
        key=key or rt.key()
        control,config,prefix=r
        cursor_key=prefix+'/collection.json'
        state,token=load_stored(rt.store,cursor_key)
        state=state or {'next_date':control['start']}
        client=CampaignClient(rt,key,cap,rt.policy['requests_per_range_invocation'][name])
        for _ in range(n):
            d=date.fromisoformat(state['next_date'])
            if d>=rt.cutoff(r):
                break
            result=rt.runner.window('finlight',d,'historical',client,config)
            state.update(last_result=result,updated_at=now())
            if result['status']=='complete':
                state['next_date']=str(d+DAY)
                counts[name]+=1
                all_dates+=1
            token=write_json(rt.store,cursor_key,state,token)
            output[name]={'status':result['status'],'reason':result.get('reason'),
                          'next_date':state['next_date']}
            if result['status']!='complete':
                break
    return {'status':'ran_archive','lanes':output,'dates_today':counts,
            'requests_today':rt.reserved(rt.today),'archive_cap':cap}

def verify_ranges(rt):
    # The canonical verifier checks hashes, scope and Athena receipts. It does
    # not send email because the existing range configuration disables it.
    return {k:backfill.check_range_completion(rt.runner,None,None,today=rt.today,archive=r)
            for k,r in rt.ranges.items()}

def publish(rt, limit):
    from news_athena import prepare
    from window_publication import publish_pending
    verify_ranges(rt)
    config=load_json(ROOT/'config/news-athena.json')
    candidates=[]
    # Select recent live dates first, then take a bounded prefix of the two
    # archive backlogs. Explicit IDs avoid any global queue listing.
    candidates.extend((d,'daily') for d in days(max(date(2026,10,11),rt.today-timedelta(days=7)),rt.live_cursor()))
    for _,r in rt.ranges.items():
        d=rt.cursor(r,'publication')
        candidates.extend((v,'historical') for v in days(d,min(rt.cursor(r),d+timedelta(days=24))))
    # Resolve older daily backlog using a durable day cursor, not by listing.
    daily_key=PREFIX+'/daily-publication.json'
    d=date.fromisoformat((get(rt.store,daily_key) or {}).get('next_date','2026-10-11'))
    end=min(rt.live_cursor(),d+timedelta(days=16))
    candidates.extend((v,'daily') for v in days(d,end))
    ids=list(dict.fromkeys(rt.window_id(v,mode) for v,mode in candidates))
    with TemporaryDirectory(prefix='releases-',dir=WORK) as scratch:
        def finlight_only(store,settings,conf,manifests,output):
            if not all(k.startswith('manifests/collection_runs/source=finlight/dataset=news_articles/') for k in manifests):
                raise ValueError('Finlight-only publication received another source')
            return prepare(store,settings,conf,manifests,output)
        result=publish_pending(rt.store,rt.settings,'news',config,finlight_only,Path(scratch),
                               max_windows=limit,window_ids=ids,explicit_order=True)
    for v in days(d,end):
        wid=rt.window_id(v,'daily')
        item=get(rt.store,f'operations/news/publication-queue/{wid}.json')
        receipt=get(rt.store,f'operations/news/publication-receipts/{wid}.json')
        if (not item or not receipt or receipt.get('status')!='verified' or
            receipt.get('source_hash')!=digest({'manifests':item['manifests'],'config':config,
              'curation_version':'window-publication-1.0'})):
            break
        d=v+DAY
    if d>date.fromisoformat((get(rt.store,daily_key) or {}).get('next_date','2026-10-11')):
        save(rt.store,daily_key,{'next_date':str(d),'updated_at':now()})
    verification=verify_ranges(rt)
    return {'status':result['status'],'outcomes':result['results'],
            'verified_cursors':{k:v.get('next_date') for k,v in verification.items()}}

def snapshot(rt):
    return {'recorded_at':now(),'live':str(rt.live_cursor()),
            'requests_today':rt.reserved(rt.today),'caps':rt.caps(),
            'ranges':{k:{'collection':str(rt.cursor(r)),'publication':str(rt.cursor(r,'publication')),
                         'end_exclusive':str(rt.cutoff(r))}
                      for k,r in rt.ranges.items()},
            'content':get(rt.store,PREFIX+'/content.json'),
            'provider_cooldown':get(rt.store,PREFIX+'/provider-cooldown.json')}

def pilot(rt):
    if rt.today>=rt.end:
        return {'status':'campaign_ended','last_review':PREFIX+'/latest-review.json'}
    after=snapshot(rt)
    base=get(rt.store,PREFIX+'/pilot-start.json')
    if not base:
        save(rt.store,PREFIX+'/pilot-start.json',after)
        return {'status':'pilot_baseline_saved',**after}
    stamp=datetime.fromisoformat(base['recorded_at'].replace('Z','+00:00'))
    elapsed=(datetime.now(timezone.utc)-stamp).total_seconds()/3600
    if elapsed<23.95:
        return {'status':'pilot_running','hours':round(elapsed,2)}
    start=stamp.date()
    credits=sum(rt.reserved(d) for d in days(start,rt.today+DAY))-base['requests_today']
    delta=lambda field:sum((date.fromisoformat(v[field])-date.fromisoformat(base['ranges'][k][field])).days
                           for k,v in after['ranges'].items())
    remaining=sum((date.fromisoformat(r['end_exclusive'])-date.fromisoformat(r['collection'])).days
                  for r in after['ranges'].values())
    dates=delta('collection')
    budget=after['caps'].get('remaining_at_start_of_day',0)-after['requests_today']
    due=max(1,(rt.end-rt.today).days)
    forecast=(round(remaining*credits/dates) if dates>0 else None)
    report={'status':'pilot_review','hours':round(elapsed,2),'dates_completed':dates,
            'verified_dates':delta('publication'),'credits_reserved':credits,
            'remaining_dates':remaining,'estimated_credits_for_remaining':forecast,
            'credits_available_under_campaign_cap':budget,'dates_needed_per_day':round(remaining/due,1),
            'decision':'review_batch_search_or_export' if (not dates or forecast>budget or
                       dates*24/elapsed<remaining/due) else 'continue',
            'baseline':base,'current':after}
    if not get(rt.store,PREFIX+'/pilot-24h.json'):
        save(rt.store,PREFIX+'/pilot-24h.json',report)
    save(rt.store,PREFIX+'/latest-review.json',report)
    if report['decision']=='review_batch_search_or_export' and rt.campaign:
        from finlight_december_probe import maybe_compare
        report['batched_search']=maybe_compare(rt)
    return report

def main():
    p=argparse.ArgumentParser()
    p.add_argument('lane',choices=['live','archive','publication','content','status','pilot'])
    p.add_argument('--publish-limit',type=int,default=8)
    a=p.parse_args()
    WORK.mkdir(parents=True,exist_ok=True)
    lock='collection' if a.lane in ('live','archive') else a.lane
    with (WORK/(lock+'.lock')).open('a') as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return 2
        rt=Runtime()
        if a.lane=='status':
            emit(snapshot(rt)); return 0
        if a.lane=='pilot':
            emit(pilot(rt)); return 0
        if is_paused('finlight'):
            emit({'status':'operator_paused'}); return 0
        if a.lane=='content':
            from finlight_december_content import run
            result=run(rt)
        else:
            result={'live':live,'archive':archive,
                    'publication':lambda runtime:publish(runtime,a.publish_limit)}[a.lane](rt)
        emit(result)
        return int(result.get('status')=='failed')
if __name__=='__main__':
    raise SystemExit(main())
