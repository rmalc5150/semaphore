from pathlib import Path
import json
import boto3
from collection_health_exporter import Evidence
from collection_alerts import epoch

out = Path(__file__).parent
cfg = json.loads(Path('config/collection-monitoring.json').read_text())
s3 = boto3.client('s3', region_name=cfg['region'])
e = Evidence(s3, cfg['bucket'], cfg['data_prefix'])
key = 'operations/news/automation/4c4eae3c5cc353c83c299b3080b1c54dd90b8dbc541e1929abca34a2a8870b63/finlight/reconcile.json'
status,_,_ = e.read(key)
assert status['attempted_date'] == '2026-11-27'
assert status['last_result']['status'] == 'complete' and '2026-11-27' not in status['pending']
queue_key = status['last_result']['queue_key']
queue,_,_ = e.read(queue_key)
assert len(queue['manifests']) == 8 and queue['start'] == '2026-11-27'
manifests = []
for k in queue['manifests']:
    m,_,_ = e.read(k)
    assert m['task']['source'] == 'finlight' and m['task']['window']['start'] == '2026-11-27T00:00:00Z'
    assert m['status'] == 'complete' and m['exhausted']
    assert e.confirmed({'status':'complete','manifest':k})
    head,_,_ = e.read('checkpoints/'+m['task_id']+'/head.json')
    assert head['terminal_manifest'] == k and head['pages'] == m['pages']
    batches = [batch for page in m['pages'] for batch in page['batches']]
    assert sum(b['records'] for b in batches) == m['record_count']
    e.verify_batches(batches)
    scope = m['task']['scope']
    manifests.append({'key':k,'records':m['record_count'],'sector':scope['target']['name'],'language':scope['language'],
                      'finished_at':m['finished_at']})
    if scope['target']['name'] != 'semiconductors' or scope['language'] != 'zh':
        continue
    empties = []
    for page in m['pages']:
        directory = k.rsplit('/',2)[0]+'/'+page['run_id']
        r,_,_ = e.read(directory+f"/responses/{page['sequence']:08d}.json")
        if r['exhausted']:
            assert r['returned'] == 0
            empties.append(r['parameters']['to'])
    assert [epoch(t) for t in empties] == [epoch('2026-11-27T06:00:00Z')+h*3600 for h in (0,6,12,18)]
    print('repaired scope verified',m['record_count'],len(m['pages']),'pages')
receipt,_,_ = e.read('operations/news/publication-receipts/'+queue['window_id']+'.json')
result = {'queue_key':queue_key,'manifests':manifests,'checks':e.batch_checks,
          'current_publication_receipt':bool(receipt and receipt.get('manifests')==queue['manifests'])}
(out/'finlight-verified.json').write_text(json.dumps(result,indent=2)+'\n')
print('all eight scopes verified',queue_key,'publication receipt',result['current_publication_receipt'])
