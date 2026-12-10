import hashlib
import json
from pathlib import Path

import boto3
from collection_alerts import Watchdog, epoch, evaluate
from collection_health_exporter import Evidence
from chictr_studies import parse_search_page

out = Path(__file__).parent
config = json.loads(Path('config/collection-monitoring.json').read_text())
s3 = boto3.client('s3', region_name=config['region'])
e = Evidence(s3, config['bucket'], config['data_prefix'])
w = Watchdog(s3, None, config)

def save(name, data):
    (out / (name+'.json')).write_text(json.dumps(data, indent=2)+'\n')

before = json.loads((out/'chictr-before.json').read_text())
baseline = before['manifest']
outcome, _, _ = e.read('operations/streams/8bd2ae6e8d00cd017a01f252b4008b1fb07510eb1eb77fae653a6fee4aed022a/daily/chictr/2026-09-24_2026-09-25.json')
key = outcome['manifest']
manifest, _, _ = e.read(key)
observed, pending = e.checkpoint_commits(outcome)
assert manifest['task'] == baseline['task'] and manifest['task_id'] == baseline['task_id']
assert outcome['reason'] == 'page_limit' and pending and observed
assert epoch(manifest['finished_at']) > epoch((out/'chictr-replay-start.txt').read_text().strip())
assert len(manifest['pages']) > len(baseline['pages'])
verified = []
for page in manifest['pages']:
    directory = key.rsplit('/',2)[0]+'/'+page['run_id']
    receipt, _, _ = e.read(directory+f"/inputs/{page['sequence']:08d}.json")
    assert len(receipt['provider_ids']) == receipt['source_records']
    listing = []
    for item in receipt['evidence']:
        with s3.get_object(Bucket=e.bucket,Key=e.prefix+item['key'])['Body'] as body:
            raw = body.read()
        assert hashlib.sha256(raw).hexdigest() == item['sha256']
        if '/searchproj.html?' in item['source_url']:
            listing.extend(parse_search_page(raw.decode())[0])
    assert listing
    verified.append({'sequence':page['sequence'],'listing_rows':len(listing),
                     'selected_records':receipt['selected_records']})
save('chictr-after', {'outcome':outcome,'pages':verified,'matched_trials':manifest['record_count']})
print('ChiCTR',verified,'matching trial records',manifest['record_count'])

h = w.get('health/latest.json')
s = w.get('state/latest.json')
assert epoch(h['checked_at']) >= epoch((out/'monitor-start.txt').read_text().strip()),h['checked_at']
assert not h['errors'],h['errors']
news = h['jobs']['optima-news-collection.service']
assert not news['progress']['pending'] and len(news['progress_scope_complete']['scopes']) == 2,news
active,_ = evaluate(h,s,config,epoch(h['checked_at']))
targets = ('optima-news-collection.service:progress_stalled','optima-chictr-daily.service:scrape_gateway_http_429')
assert all(t not in active for t in targets),{t:active.get(t) for t in targets}
save('health-after',h)
save('alert-evaluation',{'health_checked_at':h['checked_at'],'last_watchdog_at':s['checked_at'],
                         'target_alerts':{t:active.get(t) for t in targets}})
print('health',h['checked_at'],'target alerts clear in fresh evaluation',news.get('capture_owners'))

key = news['progress_scope_complete']['queue_key']
queue,_,_ = e.read(key)
receipt, _, _ = e.read(key.replace('/publication-queue/','/publication-receipts/'))
pub = {'window_id':queue['window_id'],'date':queue['start'],'matching_athena_receipt':False}
if receipt and receipt.get('manifests') == queue['manifests'] and e.confirmed(receipt):
    pub['matching_athena_receipt'] = True
    pub['verification_key'] = receipt['verification_key']
    pub['release_id'] = receipt.get('release_id')
save('finlight-publication',pub)
print('Finlight',pub)
