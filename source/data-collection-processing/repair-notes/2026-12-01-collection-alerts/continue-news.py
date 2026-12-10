import boto3
import json
from pathlib import Path
import subprocess

out = Path(__file__).parent
s3 = boto3.client('s3', region_name='us-east-1')
prefix = 'research-data/'
bucket = 'data-collection-059416028963-us-east-1-an'
state = 'operations/news/automation/4c4eae3c5cc353c83c299b3080b1c54dd90b8dbc541e1929abca34a2a8870b63/finlight/reconcile.json'
day = '2026-11-27'
history = []

def read(key):
    with s3.get_object(Bucket=bucket, Key=prefix+key)['Body'] as data:
        return json.load(data)

for run in range(6):
    doc = read(state)
    outcome = doc['last_result']
    row = {'updated_at':doc['updated_at'],'date':doc['attempted_date'],'status':outcome['status'],
           'reason':outcome.get('reason'),'queue_key':outcome.get('queue_key')}
    if outcome.get('results'):
        key = outcome['results'][-1].get('manifest')
        if key:
            m = read(key)
            row.update(manifest=key, records=m['record_count'], cursor=m['cursor'])
    history.append(row)
    (out/'finlight-continuation.json').write_text(json.dumps(history,indent=2)+'\n')
    print(json.dumps(row), flush=True)
    if row['date'] != day or day not in doc.get('pending', []):
        break
    if (outcome.get('reason') not in {'run_request_budget_reached','page_limit'}
            or not row.get('cursor') or 'slice_start' not in json.loads(row['cursor'])):
        break
    if len(history) > 1 and (history[-2].get('updated_at') == row['updated_at']
                             or history[-2].get('cursor') == row['cursor']):
        break
    if run == 5:
        break
    ret = subprocess.run(['sudo','-n','systemctl','start','optima-news-collection.service'],timeout=180)
    if ret.returncode:
        print('Service exited unsuccessfully; reading its saved outcome.',flush=True)
