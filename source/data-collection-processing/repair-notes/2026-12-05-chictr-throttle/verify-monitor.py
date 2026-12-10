import json
from pathlib import Path
import boto3
from collection_alerts import Watchdog, epoch, evaluate

out = Path(__file__).parent
config = json.loads(Path('config/collection-monitoring.json').read_text())
w = Watchdog(boto3.client('s3', region_name=config['region']), None, config)
health = w.get('health/latest.json')
state = w.get('state/latest.json')
assert epoch(health['checked_at']) >= epoch((out/'monitor-start.txt').read_text().strip()), health['checked_at']
job = health['jobs']['optima-chictr-daily.service']
assert not job.get('inspection_error'), job
assert not health['errors'], health['errors']
active, _ = evaluate(health, state, config, epoch(health['checked_at']))
key = 'optima-chictr-daily.service:scrape_gateway_http_429'
result = {'health_checked_at':health['checked_at'],'watchdog_checked_at':state['checked_at'],
          'scheduled_watchdog_alert':state['active'].get(key), 'fresh_evaluation_alert':active.get(key),
          'issues':job.get('issues'),'progress':job.get('progress'),
          'reconciliation_gaps':job.get('daily_reconciliation_gaps')}
(out/'monitor-after.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result))
