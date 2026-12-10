from pathlib import Path
import json
import boto3
from collection_alerts import Watchdog, epoch, evaluate

p = Path(__file__).parent
c = json.loads(Path('config/collection-monitoring.json').read_text())
w = Watchdog(boto3.client('s3', region_name=c['region']), None, c)
h = w.get('health/latest.json')
s = w.get('state/latest.json')
assert epoch(h['checked_at']) >= epoch((p/'health-refresh-start.txt').read_text().strip()), h['checked_at']
assert not h['errors'], h['errors']
assert not any(x.get('inspection_error') for x in h['jobs'].values())
active, _ = evaluate(h, s, c, epoch(h['checked_at']))
names = {k:v for k,v in active.items() if any(t in k for t in ('news','authenticated','chictr'))}
print('health', h['checked_at'], 'actual watchdog', s['checked_at'], 'evaluated affected alerts', list(names))
for unit in ('optima-news-collection.service','optima-chictr-daily.service','optima-authenticated-daily.service'):
    d = h['jobs'][unit]
    print(unit, {k:d.get(k) for k in ('result','exit_status','issues','daily_reconciliation_gaps','progress','successful_execution_at')})
(p/'health-after.json').write_text(json.dumps(h, indent=2))
(p/'evaluated-alerts-after.json').write_text(json.dumps(names, indent=2))
for k in ['optima-news-collection.service:service_failed',
          'optima-news-collection.service:news_duplicate_page_refresh_required',
          'optima-news-collection.service:news_source_changed_refresh_required',
          'optima-authenticated-daily.service:sam_daily_request_budget']:
    assert k not in active, k
