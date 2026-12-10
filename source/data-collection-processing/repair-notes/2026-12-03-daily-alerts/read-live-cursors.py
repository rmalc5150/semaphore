import boto3,json
from pathlib import Path
from collection_health_exporter import Evidence
p=Path(__file__).parent
c=json.loads(Path('config/collection-monitoring.json').read_text());e=Evidence(boto3.client('s3',region_name=c['region']),c['bucket'],c['data_prefix'])
key='operations/streams/8bd2ae6e8d00cd017a01f252b4008b1fb07510eb1eb77fae653a6fee4aed022a/daily/chictr/2026-09-24_2026-09-25.json'
out={}
for lane in ('finlight/daily','finlight/reconcile'):
 key_news=next(k for k in c['jobs']['optima-news-collection.service']['progress_keys'] if k.endswith(lane+'.json'))
 d,_,_=e.read(key_news);r=d['last_result'];queue,_,_=e.read(r['queue_key'])
 commits=e.confirmed_news_window(r['queue_key'],queue['manifests'])
 print(lane,d.get('next_date'),d.get('last_cycle'),d.get('pending'),d.get('attempted_date'),
       'verified current queue', len(commits),'saved and current refs same',r['manifests']==queue['manifests'])
 out[lane]={'checkpoint':d,'queue':queue,'verified_commits':commits}
for name in ('latest-review.json','provider-cooldown.json'):
 q,_,_=e.read('operations/news/finlight-december-2026/'+name)
 if q:print(name,str(q.get('current',q))[:1100])
d,_,_=e.read(key)
print('ChiCTR',{k:d.get(k)for k in ('status','reason','finished_at','manifest')})
out['chictr']=d
(p/'live-cursors.json').write_text(json.dumps(out,indent=2))
