"""Durable URL queue for full-text work from canonical, committed Finlight windows."""
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
import time
from urllib.parse import urlsplit

from disclosure_collection import get_bytes
from finlight_content import Capture, VERSION
from finlight_content_backfill import enrich_one, verify_capture
from finlight_december import DAY, PREFIX, WORK, CampaignClient, days, get, save
from collection_storage import now
from regulatory_collection import SourceIssue
from research_contract import ROOT, digest, load_json

DDL="""
CREATE TABLE IF NOT EXISTS lanes (lane TEXT PRIMARY KEY, cursor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS windows (item TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS articles (
  url TEXT PRIMARY KEY, batch TEXT NOT NULL, sha TEXT NOT NULL, obs TEXT NOT NULL,
  record TEXT NOT NULL, day TEXT NOT NULL, host TEXT NOT NULL, priority INTEGER NOT NULL,
  status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, eligible TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS eligible_articles ON articles (status,eligible,priority,day);
CREATE TABLE IF NOT EXISTS host_pace (host TEXT PRIMARY KEY, at REAL NOT NULL);
"""

class ScopedCapture(Capture):
    def __init__(self,store,provider,db,policy):
        super().__init__(store,provider,36,policy['publisher_daily_cap'])
        self.db=db
        self.host_seconds=policy['publisher_same_host_interval_seconds']
        self.allow=set(policy['content_provider_hosts'])

    def publisher(self,url,summary):
        host=(urlsplit(url).hostname or '').lower()
        last=self.db.execute('SELECT at FROM host_pace WHERE host=?',(host,)).fetchone()
        if last and time.time()-last[0]<self.host_seconds:
            raise SourceIssue('publisher_host_cooldown',True)
        self.db.execute('INSERT OR REPLACE INTO host_pace VALUES (?,?)',(host,time.time()))
        self.db.commit()
        return super().publisher(url,summary)

    def provider_body(self,url,summary):
        if (urlsplit(url).hostname or '').lower() not in self.allow:
            raise SourceIssue('finlight_content_lookup_not_qualified')
        self.provider.opened_provider_body=True
        return super().provider_body(url,summary)

def index_window(rt,db,day,mode):
    window=rt.window_id(day,mode)
    q=get(rt.store,f'operations/news/publication-queue/{window}.json')
    if not q:
        return False
    if q['window_id']!=window or q['provider']!='finlight' or q['start']!=str(day) or q['mode']!=mode or len(q['manifests'])!=8:
        raise ValueError('unexpected Finlight window scope')
    stamp=digest(q['manifests'])
    if db.execute('SELECT 1 FROM windows WHERE item=?',(stamp,)).fetchone():
        return True
    for key in q['manifests']:
        m=get(rt.store,key)
        if not m or m['status']!='complete' or not m['exhausted'] or m['task']['source']!='finlight':
            raise ValueError('Finlight content needs committed, exhausted search manifests')
        for page in m['pages']:
            for b in page['batches']:
                for line in get_bytes(rt.store,b['key'],b['sha256']).splitlines():
                    r=json.loads(line)
                    if r['source']!='finlight' or r['event_at']['value'][:10]!=str(day):
                        raise ValueError('Finlight content received out-of-window record')
                    p=r['payload']; url=p['data']['link']
                    cap=p.get('full_text',{})
                    status='check_existing' if cap.get('status')=='captured' and cap.get('version')==VERSION else 'pending'
                    priority=0 if mode=='daily' and day>=rt.today-timedelta(days=3) else 1
                    row=(url,b['key'],b['sha256'],r['observation_id'],r['record_id'],str(day),
                         (urlsplit(url).hostname or '').lower(),priority,status)
                    db.execute('''INSERT INTO articles (url,batch,sha,obs,record,day,host,priority,status)
                        VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET batch=excluded.batch,sha=excluded.sha,
                        obs=excluded.obs,record=excluded.record,day=excluded.day,
                        priority=min(articles.priority,excluded.priority),status=excluded.status
                        WHERE articles.status NOT IN ('captured','check_existing') AND excluded.status='check_existing' ''',row)
    db.execute('INSERT INTO windows VALUES (?)',(stamp,))
    db.commit()
    return True

def work_index(rt,db,deadline):
    for d in days(max(date(2026,10,11),rt.today-timedelta(days=2)),rt.live_cursor()):
        index_window(rt,db,d,'daily')
        if time.monotonic()>deadline: return
    lanes={name:(date.fromisoformat(a[0]['start']),rt.cursor(a),'historical') for name,a in rt.ranges.items()}
    lanes['daily']=(date(2026,10,11),rt.live_cursor(),'daily')
    for name,(start,end,mode) in lanes.items():
        row=db.execute('SELECT cursor FROM lanes WHERE lane=?',(name,)).fetchone()
        d=date.fromisoformat(row[0]) if row else start
        for day in days(d,min(end,d+timedelta(days=10))):
            if not index_window(rt,db,day,mode):
                break
            db.execute('INSERT OR REPLACE INTO lanes VALUES (?,?)',(name,str(day+DAY)))
            db.commit()
            if time.monotonic()>deadline: return

class NoCredit:
    remaining=0

def run(rt):
    began=time.monotonic()
    with sqlite3.connect(WORK/'content.sqlite3',timeout=15) as db:
        db.executescript(DDL)
        work_index(rt,db,began+65)
        policy=rt.policy
        provider=NoCredit()
        if policy['content_provider_hosts'] and rt.campaign:
            cap=rt.caps()['content']
            if cap>rt.reserved(rt.today):
                provider=CampaignClient(rt,rt.key(),cap,12)
                provider.fulltext_api_reserve=0
        # Qualified host lookups remain disabled until there is positive evidence.
        if not isinstance(provider,CampaignClient):
            policy={**policy,'content_provider_hosts':[]}
        capture=ScopedCapture(rt.store,provider,db,policy)
        config=load_json(ROOT/'config/finlight-content-backfill.json')
        rows=db.execute("""SELECT url,batch,sha,obs,record,day,status,attempts FROM articles 
                           WHERE status IN ('pending','gap_retry','check_existing') AND eligible<=?
                           ORDER BY priority, (status!='check_existing'), day, rowid LIMIT 42""",(now(),)).fetchall()
        last_batch,decoded=None,{}
        touched={}
        for url,batch,sha,obs,rid,day,status,attempts in rows:
            if time.monotonic()>began+200: break
            if batch!=last_batch:
                decoded={r['observation_id']:r for r in map(json.loads,get_bytes(rt.store,batch,sha).splitlines())}
                last_batch=batch
            parent=decoded[obs]
            text=parent['payload'].get('full_text',{})
            manifest=None
            if status=='check_existing':
                verify_capture(rt.store,text)
                result='captured'
            else:
                # A separate crash after commit resumes from the original
                # enrichment task. Evidence and a stable URL avoid redownloads.
                cfg=config if day<config['end_exclusive'] else {**config,'end_exclusive':str(date.fromisoformat(day)+DAY)}
                try:
                    text,manifest=enrich_one(rt.store,rt.settings,rt.runner.universe,rt.runner.taxonomy,cfg,parent,
                       {'batch':batch,'batch_sha256':sha,'observation_id':obs,'record_id':rid},
                       capture,attempts+1)
                except SourceIssue as e:
                    if not e.partial: raise
                    if e.code=='publisher_host_cooldown':
                        eligible=(datetime.now(timezone.utc)+timedelta(seconds=30)).isoformat().replace('+00:00','Z')
                        db.execute('UPDATE articles SET eligible=? WHERE url=?',(eligible,url))
                        db.commit()
                        continue
                    break
                attempts+=1
                permanent=set(text.get('attempt_errors',[])) & {
                    'article_url_not_public','article_access_restricted','article_publisher_http_401',
                    'article_publisher_http_403','article_publisher_http_404','article_publisher_http_410'}
                result=('captured' if text['status']=='captured' else 'gap_final'
                        if permanent or attempts>=config['max_attempts'] else 'gap_retry')
                save(rt.store,PREFIX+'/content-receipts/'+digest(url)+'.json',
                     {'status':result,'capture':text,'manifest':manifest,'attempts':attempts,'verified_at':now()})
            eligible=(datetime.now(timezone.utc)+timedelta(hours=6)).isoformat().replace('+00:00','Z') if result=='gap_retry' else ''
            db.execute('UPDATE articles SET status=?,attempts=?,eligible=? WHERE url=?',(result,attempts,eligible,url))
            db.commit()
            touched[result]=touched.get(result,0)+1
        counts=dict(db.execute('SELECT status,count(*) FROM articles GROUP BY status'))
        cursors=dict(db.execute('SELECT lane,cursor FROM lanes'))
        historical_counts=dict(db.execute('SELECT status,count(*) FROM articles WHERE day<? GROUP BY status',
                                           (config['end_exclusive'],)))
        ranges_ready=all(cursors.get(name,'')>=r[0]['end_exclusive'] and
                         rt.cursor(r,'publication')>=rt.cutoff(r) for name,r in rt.ranges.items())
        archive_ready=(ranges_ready and cursors.get('daily','')>=config['end_exclusive'] and
                       not any(historical_counts.get(k,0) for k in ('pending','gap_retry','check_existing')))
        state={'status':'running','counts':counts,'this_run':touched,
               'archive_counts':historical_counts,
               'archive_content_status':(('finished_with_gaps' if historical_counts.get('gap_final') else 'complete')
                                         if archive_ready else 'running'),
               'indexed_before':cursors,
               'publisher_requests_this_run':36-capture.remaining,'updated_at':now()}
        save(rt.store,PREFIX+'/content.json',state)
        return state
