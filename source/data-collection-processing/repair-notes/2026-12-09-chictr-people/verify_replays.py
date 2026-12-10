"""Check exact bounded replay scopes and monitored incidents without fetching providers."""
import hashlib
import json
from pathlib import Path

import boto3

from chictr_studies import parse_search_page
from collection_alerts import Watchdog, epoch, evaluate
from collection_health_exporter import Evidence
from people_social_collection import PEOPLE_FEEDS
from research_contract import digest


folder = Path(__file__).parent
config = json.loads(Path('config/collection-monitoring.json').read_text())
s3 = boto3.client('s3', region_name=config['region'])
evidence = Evidence(s3, config['bucket'], config['data_prefix'])
chictr = 'optima-chictr-daily.service'
people = 'optima-people-collection.service'
start_at = epoch('2026-12-09T20:30:23Z')
prefix = config['jobs'][chictr]['progress_keys'][1].rsplit('/', 1)[0]
latest, _, _ = evidence.read(prefix+'/2026-09-24_2026-09-25.json')
assert epoch(latest['finished_at']) > start_at, latest
old_key = 'manifests/collection_runs/source=chictr/dataset=research_records/run_54961039-b780-43d5-9795-e2402d2b07e0/final.json'
old, _, _ = evidence.read(old_key)
current, _, _ = evidence.read(latest['manifest'])
head, _, _ = evidence.read('checkpoints/'+current['task_id']+'/head.json')
assert current['task'] == old['task'] and old_key in head['terminal_history']
assert head['terminal_manifest'] == latest['manifest'] and head['pages'] == current['pages']
pages = []
for page in current['pages']:
    base = latest['manifest'].rsplit('/',2)[0]+'/'+page['run_id']
    receipt, _, _ = evidence.read(base+f"/inputs/{page['sequence']:08d}.json")
    for item in receipt['evidence']:
        if '/searchproj.html?' not in item['source_url']:
            continue
        with s3.get_object(Bucket=evidence.bucket, Key=evidence.prefix+item['key'])['Body'] as body:
            raw = body.read()
        assert hashlib.sha256(raw).hexdigest() == item['sha256']
        listings, _ = parse_search_page(raw.decode())
        assert listings
        pages.append({'sequence':page['sequence'], 'listing_rows':len(listings),
                      'checked_at':item['retrieved_at'], 'search_url':item['source_url']})

feed = 'Fierce Biotech'
access_key = 'operations/people-social/feed-access/'+digest({'name':feed,'url':PEOPLE_FEEDS[feed]})+'.json'
access, _, _ = evidence.read(access_key)
assert access['reason'] == 'source_http_403' and access['status'] == 'partial'
assert epoch(access['retry_after']) - epoch(access['observed_at']) == 86400
denied, _, _ = evidence.read(access['manifest'])
assert denied['reason_code'] == 'source_http_403' and denied['record_count'] == 0
archive_key = 'manifests/collection_runs/source=personnel_archive/dataset=people_source_records/run_75c40395-47f1-4b2c-b6cb-3d5fc7ced99f/final.json'
archive, _, _ = evidence.read(archive_key)
archive_head, _, _ = evidence.read('checkpoints/'+archive['task_id']+'/head.json')
assert archive_key in archive_head['terminal_history'] and archive['status'] == 'complete'
assert archive['record_count'] == 3 and archive['exhausted'] and epoch(archive['finished_at']) >= start_at
archive_pages, _ = evidence.checkpoint_commits({'manifest':archive_key})
assert archive_pages

w = Watchdog(s3, None, config)
health = w.get('health/latest.json'); state = w.get('state/latest.json')
assert epoch(health['checked_at']) >= epoch(latest['finished_at']), health['checked_at']
active, _ = evaluate(health, state, config, epoch(health['checked_at']))
scoped = {k:v for k,v in active.items() if v['unit'] in {chictr,people}}
output = {'chictr': {'latest_outcome':latest, 'cursor':current['cursor'], 'trial_records':current['record_count'],
                     'verified_listing_pages':pages},
          'people': {'feed_access':access, 'archive_commit':archive_key, 'archive_records':archive['record_count'],
                     'archive_commits_verified':archive_pages},
          'health_checked_at':health['checked_at'], 'scheduled_watchdog_checked_at':state['checked_at'],
          'fresh_active_incidents':scoped, 'inspection_errors':health['errors']}
(folder/'verification.json').write_text(json.dumps(output, indent=2)+'\n')
print(json.dumps(output))
