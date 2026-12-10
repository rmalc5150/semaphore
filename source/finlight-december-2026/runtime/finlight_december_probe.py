"""One bounded, read-only-to-checkpoints multi-day query equivalence experiment."""
from datetime import date, timedelta, timezone, datetime
import fcntl
import json

from disclosure_collection import get_bytes
from finlight_december import CampaignClient, PREFIX, WORK, days, get, save
from news_collection import (article_identity, article_time, page_info, parameters,
                             query_text, targets)
from regulatory_collection import SourceIssue
from collection_storage import now

PROBE_KEY=PREFIX+'/multi-day-comparison.json'
SAMPLES=(('2016-08-19','2016-08-26'), ('2024-01-12','2024-01-19'))

def baseline(rt,start,end):
    expected={}
    for day in days(start,end):
        item=get(rt.store,'operations/news/publication-queue/'+rt.window_id(day,'historical')+'.json')
        if not item or len(item['manifests'])!=8:
            raise ValueError('sample day is missing an exhausted comparison manifest')
        for key in item['manifests']:
            m=get(rt.store,key)
            if not m or m['status']!='complete' or not m['exhausted'] or m['task']['source']!='finlight':
                raise ValueError('invalid comparison manifest')
            scope=m['task']['scope']
            entry=expected.setdefault((scope['target']['name'],scope['language']),
                                       {'ids':set(),'pages':0})
            entry['pages']+=len(m['pages'])
            for page in m['pages']:
                for b in page['batches']:
                    for r in map(json.loads, get_bytes(rt.store,b['key'],b['sha256']).splitlines()):
                        entry['ids'].add((str(day),r['payload']['provider_id']))
    return expected

def maybe_compare(rt):
    existing=get(rt.store,PROBE_KEY)
    if existing:
        return {'status':existing['status'],'evidence_key':PROBE_KEY}
    with (WORK/'collection.lock').open('a') as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return {'status':'waiting_for_collection_lock'}
        cap=rt.caps()['archive']
        if rt.live_cursor()<rt.today or cap-rt.reserved(rt.today)<70:
            return {'status':'waiting_for_reserved_archive_capacity'}
        client=CampaignClient(rt,rt.key(),cap,70)
        notes=[]
        state={'status':'in_progress','checked_at':now(),'comparisons':notes}
        # The guard is written before contacting the provider. A failed or
        # interrupted experiment never silently spends a fresh 70-credit quota.
        save(rt.store,PROBE_KEY,state)
        try:
            for a,b in SAMPLES:
                start,end=date.fromisoformat(a),date.fromisoformat(b)
                expected=baseline(rt,start,end)
                cfg=rt.primary[1]
                lower=datetime.combine(start,datetime.min.time(),timezone.utc)
                upper=datetime.combine(end,datetime.min.time(),timezone.utc)
                for t in targets(cfg,rt.runner.universe,[],[]):
                    for lang in cfg['providers']['finlight']['languages']:
                        key=(t['name'],lang)
                        if key not in expected:
                            raise ValueError('scope missing from comparison baseline')
                        batch=set()
                        pages=0
                        evidence=[]
                        while True:
                            pages+=1
                            data=client.page(parameters('finlight',query_text('finlight',t['terms']),lang,start,end,pages,100))
                            evidence.extend(client.evidence)
                            rows,_,_,done=page_info('finlight',data,pages,100)
                            if done:
                                break
                            for row in rows:
                                instant=article_time('finlight',row)
                                if not lower-timedelta(seconds=1)<=instant<=upper:
                                    raise ValueError('provider ignored sample interval')
                                if lower<=instant<upper:
                                    item=(str(instant.date()),article_identity('finlight',row))
                                    if item in batch:
                                        raise ValueError('provider repeated a sample article')
                                    batch.add(item)
                        saved=expected[key]
                        notes.append({'start':a,'end_exclusive':b,'sector':key[0],'language':key[1],
                                      'daily_pages':saved['pages'],'multi_day_pages':pages,
                                      'same_ids':batch==saved['ids'],'added':len(batch-saved['ids']),
                                      'missing':len(saved['ids']-batch),'evidence':evidence})
            state['status']='matched' if all(n['same_ids'] for n in notes) else 'differences_require_review'
        except (SourceIssue,ValueError) as exc:
            state.update(status='not_proven',reason=getattr(exc,'code',str(exc)))
        finally:
            state['credits_reserved']=70-client.remaining
            save(rt.store,PROBE_KEY,state)
    return {'status':state['status'],'evidence_key':PROBE_KEY}
