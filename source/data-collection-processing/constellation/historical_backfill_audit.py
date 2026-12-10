"""Read-only historical census using the catalogue, indexed RDS state, and exact S3 keys. No Athena."""
import argparse
import csv
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json,time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from botocore.exceptions import ClientError
from constellation.control import Control
from constellation.legacy_routes import manifest, route_hash
from constellation.research_feeds import Evidence,OPENALEX,KAKEN
from constellation.gap_worker_inventory import parse_entries, SHELVED
from source_pauses import is_paused

CATALOG = Path('/home/ec2-user/data-source-overview.txt')
HOLDS = Path('/home/ec2-user/historical-backfill-holds.tsv')
PLAN = Path('/home/ec2-user/historical-backfill-weekday-plan.tsv')
PLAN_TEXT = PLAN.with_suffix('.txt')
CORE = {'clinicaltrials': 'clinicaltrials_gov', 'sec': 'sec_edgar', 'fda': 'fda_openfda',
        'ema': 'ema_ctis', 'uk': 'uk_mhra', 'japan': 'japan_pmda'}
EXTRA = {'optima-market-collection-historical.service': ('eodhd_market', 'hkex_prices')}
ARM = {'imf_portwatch_shipping_activity', 'copernicus_era5_era5_land', 'south_korea_fss_opendart'}
CLOCK = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat() if t else None
# Exact capture watermarks verified during the 2 December Finlight cutover.
# These are collection.json objects, never publication or Athena state.
FINLIGHT_CAPTURE = {
    'earlier': 'daf629e2316dc9fbbb9f772a3621cf812871defb422d98de8fdebd3f6a307b34',
    'later': 'd7e3965534e56c9bbe50cedf38dcdee247772f5cdc1cb4a9c45fa26ee677d42d',
}
def get(c, k):
 b=c.config['bucket']
 try:
  with c.s3.get_object(Bucket=b,Key=k)['Body'] as body:return json.load(body)
 except ClientError as e:
  if e.response['Error']['Code'] in ('404','NoSuchKey'):return None
  raise
def fields(r,names):return {k:r.get(k) for k in names.split()}
def routes(c, now):
 b,p=c.config['bucket'],c.config['prefix']
 d=manifest(); rows=[r for r in d['routes'] if r['route_kind'] not in ('migration_probe','independent_public_daily')]
 with c.db() as q:
  q.execute('SELECT DISTINCT source_key FROM backfill_jobs FORCE INDEX(source_status_updated)')
  keys=[x['source_key'] for x in q.fetchall() if x['source_key']!='__lease_check__']
  agg=[];details={}
  for source in keys:
   q.execute('SELECT /*+ MAX_EXECUTION_TIME(2800) */ source_key,status,COUNT(*) n,MAX(updated_at) latest FROM backfill_jobs FORCE INDEX(source_status_updated) WHERE source_key=%s GROUP BY source_key,status',(source,))
   agg.extend(q.fetchall())
  q.execute('SELECT /*+ MAX_EXECUTION_TIME(5000) */ source_key,status,COUNT(*) live FROM backfill_jobs FORCE INDEX(claimable) WHERE status="running" AND lease_until>%s GROUP BY source_key,status',(now,))
  leases={(j['source_key'],j['status']):j['live'] for j in q.fetchall()}
  for row in agg:row['live']=leases.get((row['source_key'],row['status']),0)
  for a in agg:
   s,status=a['source_key'],a['status']
   q.execute('SELECT job_id,result_json,spec_json,updated_at,next_attempt_at,attempts FROM backfill_jobs FORCE INDEX(source_status_updated) WHERE source_key=%s AND status=%s ORDER BY updated_at DESC LIMIT 1',(s,status))
   it=q.fetchone(); result=json.loads(it.pop('result_json') or '{}')
   spec=json.loads(it.pop('spec_json'))
   it['scope_end_exclusive']=spec.get('end')
   it['route_sha256']=spec.get('parameters',{}).get('route_sha256')
   it['result']=fields(result,'reason reason_code code error_type checkpoint_verified route_drained report_uri records status outcome capture_state')
   if isinstance(result.get('error'),str):
    err=result['error']
    if all(x not in err for x in ('http','?','token','password','\n')): it['result']['error']=err[:130]
   if result.get('report_uri'):
    assert urlsplit(result['report_uri']).netloc==b
   details.setdefault(s,{})[status]={**a,**it}
 with ThreadPoolExecutor(max_workers=6) as pool:
  def read_state(r):
   u=r['unit']; s=r.get('specialist_source')
   if not s and u.startswith('constellation-public-'):s=u.removeprefix('constellation-public-').removesuffix('.service')
   if r['route_kind']!='independent_specialist_historical':return
   try:d=get(c,p+'/specialist-schedulers/'+u+'/historical.json')
   except ClientError as x: return s,{'error':x.response['Error']['Code']}
   if d is None:return s,None
   states=list(d['jobs'].values()); dates=sorted((x for x in states if x.get('last_attempt')),key=lambda x:x['last_attempt'],reverse=True)
   last2=[x for x in dates if x['last_attempt']>=datetime.fromtimestamp(now-172800,timezone.utc).isoformat()[:19]]
   failures=[fields(x,'start end_exclusive status reason records last_attempt manifest retry_after') for x in dates if x.get('reason') and x.get('status')=='failed'][:3]
   dist=Counter((x.get('status') or '')+':'+(x.get('reason') or '') for x in last2)
   return s,{'updated_at':d.get('updated_at'),'source_retry':d.get('source_retries',{}).get(s),'status':dict(Counter(x['status'] for x in states)),'recent_counts':dict(dist.most_common(9)),'latest':[fields(x,'start end_exclusive status reason records last_attempt manifest retry_after') for x in dates[:5]],'recent_failures':failures}
  specialist=dict(x for x in pool.map(read_state,rows) if x)
 return details,specialist
def feeds(c):
 e=Evidence(c); ret={'control':e.state('control.json')[0]}
 for s,lanes in ((OPENALEX,['snapshot','daily','bridge']),(KAKEN,['daily','historical'])):
  for lane in lanes:
   d=e.state(f'progress/{s}/{lane}.json')[0] or {}
   if lane=='snapshot':ret[s+'_'+lane]=fields(d,'next_part retained updated_at coverage_status');continue
   key=d.get('next')
   if not key:continue
   mode='historical' if lane in ('historical','bridge') else 'daily'
   w=f'fy-{key}' if lane=='historical' else key
   v=e.state(f'checkpoints/{s}/{mode}/{w}.json')[0] or {}
   ret[s+'_'+lane]={'next':key,**fields(v,'updated_at records pages exhausted coverage_status published_batches cursor total_max scope')}
 return ret


def dedicated(c):
    from collection_health_exporter import PATENT_GAP_STREAM
    from constellation.finlight_owner import transferred
    keys={'google_patents_bigquery':{ 'catchup': 'research-data/'+PATENT_GAP_STREAM+'/progress.json'}}
    if transferred():
        keys['finlight']={name:'research-data/operations/news/finlight-backfill/'+key+'/collection.json'
                          for name,key in FINLIGHT_CAPTURE.items()}
    return {src:{name:fields(get(c,key) or {},'next_date updated_at status completed_windows')
                 for name,key in scopes.items()} for src,scopes in keys.items()}
def host(c):
 e=c.session.client('ec2')
 d=e.describe_instances(InstanceIds=['i-06241bd1c4e91c2fc','i-08311762628a9830f'])
 m=json.load(open('constellation/autostop/m7-batch.json'))
 return {'instances':{x['InstanceId']:x['State']['Name'] for y in d['Reservations'] for x in y['Instances']},'batch_state':fields(m,'phase workload_mode started_at stopped_at drain_reason wake_reason last_history_work'), 'gate':fields(c.get('control'),'enabled stop_after_epoch')}
def exact_key(line, bucket):
    u = urlsplit(line.strip().split()[0]) if line.strip() else urlsplit('')
    if u.scheme == 's3' and u.netloc == bucket:
        key = u.path.removeprefix('/')
    elif (u.scheme == 'https' and u.hostname == 's3.console.aws.amazon.com'
            and u.path == '/s3/object/' + bucket):
        key = (parse_qs(u.query).get('prefix') or [''])[0]
    else:
        return None
    return key if key.startswith('research-data/') and not key.endswith('/') else None


def route_index(config):
    out = defaultdict(list)
    for r in config['routes']:
        u = r['unit']
        key = r.get('specialist_source')
        if not key and u.startswith('constellation-public-') and r['route_kind'] == 'independent_public_historical':
            key = u.removeprefix('constellation-public-').removesuffix('.service')
        if not key and u.startswith('constellation-core-'):
            key = CORE.get(u.removeprefix('constellation-core-').removesuffix('-historical.service'))
        for s in ((key,) if key else EXTRA.get(u, ())):
            out[s].append(r)
    return out


def native_status(n, held, has_route, aggregate, spec, positive, latest, now, drained=False):
    if held == 'Hold' or is_paused(n) or n in SHELVED:
        return 'held'
    if spec and spec.get('source_retry') and spec['source_retry'] > CLOCK(now).replace('+00:00','Z'):
        return 'provider_cooldown'
    if any(r.get('running', {}).get('live') for r in aggregate):
        return 'running'
    if spec and spec.get('latest'):
        recent = spec['latest'][0]
        if recent.get('status') == 'failed' and recent.get('last_attempt','') > CLOCK(now-2*86400):
            return 'latest_attempt_failed'
        if spec.get('recent_counts') and any(k.startswith(('complete:', 'partial:')) for k in spec['recent_counts']):
            return 'recent_progress'
        if not (set(spec.get('status',{})) - {'complete','accepted_unavailable'}):
            return 'logged_windows_terminal'
    if any(r.get('pending') or r.get('retryable_failed') for r in aggregate):
        return 'queued_or_retry_due'
    if drained:
        return 'route_reported_drained'
    if latest and now-latest <= 2*86400:
        return 'recent_checkpoint_receipt'
    if has_route:
        return 'route_check_needed' if not latest else 'older_checkpoint'
    if held == 'Reported coverage':
        return 'reported_coverage'
    return 'archive_sample_only' if positive else 'no_current_route_or_sample'


def catalogue(c, snapshot, now, verify_objects=False):
    cfg = manifest()
    by_route = route_index(cfg)
    with HOLDS.open() as f:
        holds = {row['source_id']: row for row in csv.DictReader(f, delimiter='\t')}
    with PLAN.open() as f:
        work = {row['source_id']: row for row in csv.DictReader(f, delimiter='\t')}
    scoped_done = set(re.findall(r'(?m)^\d{2}\. \[x\] \[([0-9]{3}|D[0-9]{2})\]',PLAN_TEXT.read_text()))
    bucket = c.config['bucket']

    def one(entry):
        m, body = entry
        ident,name,source = m.groups()
        def field(label):
            match = re.search(r'(?m)^    '+label+r'[ \t]+([^\n]+)',body)
            return match[1].strip() if match else ''
        keys = [k for s in re.findall(r'(?m)^    Raw evidence [1-9]\d*[ \t]+([^\n]+)',body)
                if (k:=exact_key(s,bucket))]
        selected, evidence = (keys[0] if keys else None), 'catalogued' if keys else 'not_listed'
        hold = holds.get(ident,{}).get('status','')
        if verify_objects and hold != 'Hold' and not is_paused(source) and source not in SHELVED:
            for selected in keys[:2]:
                try:
                    obj = c.s3.head_object(Bucket=bucket,Key=selected)
                    evidence = 'present' if obj['ContentLength']>0 else 'empty'
                    if evidence=='present':break
                except ClientError as e:
                    evidence = 'head_'+e.response['Error']['Code']
        rows = by_route.get(source,[])
        paths = ['legacy:'+r['unit'] for r in rows]
        ag = [snapshot['jobs'][r] for r in [source,*paths] if r in snapshot['jobs']]
        ok = [r['succeeded'] for r in ag if r.get('succeeded',{}).get('result',{}).get('checkpoint_verified')]
        drained=False
        for route_row, path in zip(rows, paths):
            receipt=snapshot['jobs'].get(path,{}).get('succeeded',{})
            if (receipt.get('scope_end_exclusive') == route_row['end_exclusive']
                    and receipt.get('route_sha256') == route_hash(route_row)
                    and receipt.get('result',{}).get('checkpoint_verified')
                    and receipt.get('result',{}).get('route_drained')):
                drained=True
        latest = max((r['updated_at'] for r in ok),default=0)
        spec = snapshot['specialists'].get(source,{}) or {}
        state = native_status(source,hold,any(r.get('execution_enabled') for r in rows),ag,spec,
                              evidence in {'present','catalogued'},latest,now,drained)
        feed = [v for k,v in snapshot['feeds'].items() if k.startswith(source+'_') and not
                k.endswith('_daily') and isinstance(v,dict)]
        if state != 'held' and feed:
            state = 'research_checkpoint_reviewed'
        independent = snapshot.get('dedicated',{}).get(source,{})
        if state != 'held' and any(x.get('next_date') for x in independent.values()):
            state = 'dedicated_checkpoint_reviewed'
        if ident in scoped_done and state in {'archive_sample_only','no_current_route_or_sample'}:
            state = 'scoped_review_logged'
        q = work.get(ident,{})
        return {'id':ident,'source':source,'name':name,'status':state,'first_raw_publication':field('First raw publication'),
                'latest_raw_publication':field('Latest raw publication'),'historical_method':field('Historical'),
                'worker':'ARM' if source in ARM or source=='finlight' else ('C7' if rows else ''),
                'configured_routes':','.join(r['unit'] for r in rows),
                'checkpoint_at':max(filter(None,[CLOCK(latest),spec.get('updated_at')]),default=''),
                'retained_specialist_windows':json.dumps(spec.get('status',{}),sort_keys=True),
                'provider_retry_utc':spec.get('source_retry') or '',
                'latest_specialist_reason':(spec.get('latest') or [{}])[0].get('reason') or '',
                'dedicated_checkpoints':json.dumps(independent,sort_keys=True) if independent else '',
                'raw_sample':evidence,'sample_key':selected or '',
                'worklist_slot':(' '.join(str(q.get(k,'')) for k in ('date','slot'))).strip(),
                'worklist_action':q.get('priority_action',''),
                'hold_note':holds.get(ident,{}).get('reason',''),
                'scoped_review_done':ident in scoped_done}

    entries=parse_entries(CATALOG.read_text())
    if not entries or len({m[1] for m,_ in entries})!=len(entries):
        raise ValueError('missing or duplicate catalogue IDs')
    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(one,entries))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--verify-objects',action='store_true',help='Check one listed raw sample per source, with one fallback on absence.')
    parser.add_argument('--reuse-snapshot',type=Path,help='Use an earlier RDS/S3 operational snapshot for classification.')
    args=parser.parse_args()
    c=Control(); now=int(time.time()); args.output.mkdir(parents=True,exist_ok=True)
    if args.reuse_snapshot:
        snapshot=json.loads(args.reuse_snapshot.read_text())
        now=int(datetime.fromisoformat(snapshot['checked_at']).timestamp())
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            a,z,h,j=pool.submit(routes,c,now),pool.submit(feeds,c),pool.submit(host,c),pool.submit(dedicated,c)
            jobs,specialists=a.result(); feed=z.result(); hosts=h.result(); independent=j.result()
        snapshot={'checked_at':CLOCK(now),'hosts':hosts,'jobs':jobs,'specialists':specialists,
                  'feeds':feed,'dedicated':independent}
        (args.output/'operational-checkpoints.json').write_text(json.dumps(snapshot,indent=2,default=str)+'\n')
    rows=catalogue(c,snapshot,now,args.verify_objects)
    with (args.output/'source-audit.tsv').open('w') as file:
        writer=csv.DictWriter(file,fieldnames=list(rows[0]),delimiter='\t')
        writer.writeheader();writer.writerows(rows)
    summary={'checked_at':snapshot['checked_at'],'catalogue_entries':len(rows),
             'statuses':dict(Counter(r['status'] for r in rows)),
             'raw_samples':dict(Counter(r['raw_sample'] for r in rows)),
             'coverage_verified':False,'athena_queries':0}
    (args.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':
    main()
