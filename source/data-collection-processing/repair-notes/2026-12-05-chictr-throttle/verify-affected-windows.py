import hashlib
import json
from pathlib import Path

import boto3
from chictr_studies import parse_search_page
from collection_alerts import epoch
from collection_health_exporter import Evidence

out = Path(__file__).parent
config = json.loads(Path('config/collection-monitoring.json').read_text())
s3 = boto3.client('s3', region_name=config['region'])
e = Evidence(s3, config['bucket'], config['data_prefix'])
prefix = ('operations/streams/656fe06ba4c7d922ad513e4d7f0c104eff4ddcf51cc5ec9f22bfa1afc46c2406'
          '/daily/chictr/')
start = epoch((out/'replay-start.txt').read_text().strip())
results = []
for scope in ('2026-09-21_2026-09-22', '2026-09-22_2026-09-23'):
    original = json.loads((out/(scope+'.json')).read_text())
    current, _, _ = e.read(prefix+scope+'.json')
    row = {'scope':scope,'previous_reason':original['outcome']['reason'],'latest_status':current['status'],
           'latest_reason':current.get('reason'),'latest_finished_at':current.get('finished_at'),
           'retry_after':current.get('retry_after'),'verified_pages':[]}
    if (epoch(current.get('finished_at')) >= start
            and (current.get('reason') == 'page_limit' or current['status'] == 'complete')):
        m, _, _ = e.read(current['manifest'])
        assert m['task'] == original['manifest']['task']
        head, _, _ = e.read('checkpoints/'+m['task_id']+'/head.json')
        assert head['terminal_manifest'] == current['manifest'] and head['pages'] == m['pages']
        observed, _ = e.checkpoint_commits(current)
        assert observed and any(epoch(at) > start for _, at in observed)
        for page in m['pages']:
            directory = current['manifest'].rsplit('/',2)[0]+'/'+page['run_id']
            receipt, _, _ = e.read(directory+f"/inputs/{page['sequence']:08d}.json")
            listings = []
            for item in receipt['evidence']:
                if '/searchproj.html?' not in item['source_url']:
                    continue
                with s3.get_object(Bucket=e.bucket, Key=e.prefix+item['key'])['Body'] as f:
                    raw = f.read()
                assert hashlib.sha256(raw).hexdigest() == item['sha256']
                listings.extend(parse_search_page(raw.decode())[0])
            assert listings
            row['verified_pages'].append({'sequence':page['sequence'],'rows':len(listings)})
        row.update(manifest=current['manifest'], record_count=m['record_count'], cursor=m['cursor'])
    results.append(row)
(out/'verified-scopes.json').write_text(json.dumps(results,indent=2)+'\n')
for row in results:
    print(json.dumps(row))
