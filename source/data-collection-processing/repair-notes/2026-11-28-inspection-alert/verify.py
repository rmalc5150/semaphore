import json
from pathlib import Path

import boto3
from collection_alerts import Watchdog, epoch, evaluate

out = Path(__file__).parent
cfg = json.loads(Path('config/collection-monitoring.json').read_text())
s3 = boto3.client('s3', region_name=cfg['region'])
watchdog = Watchdog(s3, None, cfg)
start = epoch((out / 'replay-start.txt').read_text().strip())
health = watchdog.get('health/latest.json')
audit = watchdog.get('daily-health/latest.json')
state = watchdog.get('state/latest.json')
alert = watchdog.get('alerts/2026-11-28/2026-11-28T060538.774759Z-dfc47b5c6cba4f2e981f7272009d3da6.json')
assert epoch(health['checked_at']) >= epoch(audit['checked_at']) >= start
assert not health['errors'], health['errors']
assert not any(x.get('inspection_error') for x in health['jobs'].values())
assert not audit['query_failures'], audit['query_failures']
assert not audit['s3_failures'], audit['s3_failures']
assert not audit['receipt_query_failures'], audit['receipt_query_failures']
assert 'monitor:inspection_failed' not in state['active']
assert 'monitor:inspection_failed' not in evaluate(health, state, cfg, epoch(health['checked_at']))[0]
for name, data in [('health-after', health), ('audit-after', audit), ('original-alert', alert)]:
    (out / (name + '.json')).write_text(json.dumps(data, indent=2) + '\n')
print(json.dumps({'health_checked_at':health['checked_at'], 'audit_checked_at':audit['checked_at'],
                  'queries':audit['queries'], 'manifests':audit['s3_manifests'], 'objects':audit['s3_objects'],
                  'watchdog_checked_at':state['checked_at'], 'health_errors':health['errors']}))
