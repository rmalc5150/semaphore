set -euo pipefail
systemctl start --no-block optima-finlight-worker-archive.service
export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1
base=/opt/constellation/finlight
export PYTHONPATH="$base/current:$base/deps:/opt/constellation/trial-specialists/deps" CONSTELLATION_VERIFY_MISSING_S3_KEYS=1
sudo -u ec2-user --preserve-env=AWS_CONFIG_FILE,AWS_SHARED_CREDENTIALS_FILE,AWS_DEFAULT_REGION,PYTHONPATH,CONSTELLATION_VERIFY_MISSING_S3_KEYS /opt/constellation/legacy-venv/bin/python -B - <<'PY'
from datetime import date, timedelta
from pathlib import Path
import hashlib,json,time
from finlight_december import Runtime, get, snapshot, PREFIX
rt=Runtime()
initial=get(rt.store,PREFIX+'/pilot-start.json')
seconds=time.monotonic()+100
while time.monotonic()<seconds:
 if all(str(rt.cursor(r))>initial['ranges'][name]['collection'] for name,r in rt.ranges.items()):
  break
 time.sleep(4)
status=snapshot(rt)
def verified(day,mode):
 wid=rt.window_id(date.fromisoformat(day),mode)
 receipt=get(rt.store,'operations/news/publication-receipts/'+wid+'.json')
 if not receipt:
  return None
 data=rt.store.get(receipt['verification_key']).body
 assert hashlib.sha256(data).hexdigest()==receipt['verification_sha256']
 document=json.loads(data)
 assert document['status']=='verified' and document['window_id']==wid
 return {'date':day,'window_id':wid,'release_id':document['release_id']}
def hist(name):
 r=rt.ranges[name]
 state=get(rt.store,r[2]+'/collection.json')
 v=state.get('last_result',{})
 qp=get(rt.store,v['queue_key']) if v.get('queue_key') else None
 return {'next':state['next_date'],'last_result':v.get('status'),'reason':v.get('reason'),
         'scopes':len(qp['manifests']) if qp else None,
         'collected_dates_since_start':(date.fromisoformat(state['next_date'])-
                           date.fromisoformat(initial['ranges'][name]['collection'])).days}
status['archive_readback']={name:hist(name) for name in rt.ranges}
status['receipt_readback']=[v for v in [verified('2026-11-29','daily'),verified('2026-11-30','daily'),
                                      verified('2016-02-02','historical')] if v]
print(json.dumps(status))
PY
systemctl show optima-finlight-worker-{live,archive,publication,content,pilot}.service -p ActiveState -p Result -p ExecMainStatus
