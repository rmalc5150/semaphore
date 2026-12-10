from pathlib import Path
import json
import boto3

out = Path(__file__).parent
cfg = json.loads(Path('config/collection-monitoring.json').read_text())
from collection_alerts import Watchdog
s = boto3.client('s3', region_name=cfg['region'])
b = cfg['bucket']
p = cfg['data_prefix'].rstrip('/')+'/'
w = Watchdog(s, None, cfg)
def get(k):
    with s.get_object(Bucket=b, Key=p+k)['Body'] as body:
        return json.load(body)
def save(name, row):
    (out / (name+'.json')).write_text(json.dumps(row, indent=2)+'\n')

health = w.get('health/latest.json')
state = w.get('state/latest.json')
save('health-current', health)
save('alerts-current', state)
print('health',health['checked_at'],health.get('errors'))
print('alerts',state['checked_at'],[(k,v.get('evidence_at')) for k,v in state['active'].items()
      if any(t in k for t in ('chictr','authenticated','news'))])

sam = health['jobs']['optima-authenticated-daily.service']
print('SAM', {k:sam.get(k) for k in ('quota_wait','issues','progress','result')})

prefix = 'operations/news/automation/4c4eae3c5cc353c83c299b3080b1c54dd90b8dbc541e1929abca34a2a8870b63/finlight/'
n = get(prefix+'reconcile.json')
save('news-reconcile-current', n)
print('finlight',n.get('pending'),n.get('attempted_date'),n.get('updated_at'))
r = n.get('last_result',{})
print('result',r.get('status'),r.get('reason'),r.get('queue_key'))
if r.get('results') and (key := r['results'][-1].get('manifest')):
    m = get(key)
    print('latest Finlight task',m['record_count'],m['cursor'],m['finished_at'],key)
    save('news-reconcile-terminal-current',m)

key = ('operations/streams/656fe06ba4c7d922ad513e4d7f0c104eff4ddcf51cc5ec9f22bfa1afc46c2406'
       '/daily/chictr/2026-09-21_2026-09-22.json')
x = get(key)
save('chictr-current',x)
print('chictr',x.get('status'),x.get('reason'),x.get('finished_at'),x.get('manifest'))
if x.get('manifest'):
    m=get(x['manifest'])
    print('ChiCTR task pages',len(m['pages']),'matched records',m['record_count'],'cursor',m['cursor'])
    save('chictr-terminal-current',m)
