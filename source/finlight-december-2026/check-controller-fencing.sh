set -euo pipefail
repo=/home/ec2-user/data-collection-processing
cd "$repo"
env AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1 "$repo/.venv-athena/bin/python" -B - <<'PY'
import boto3, hmac, json
from constellation.finlight_owner import transferred
from constellation.legacy_dispatch import dispatch
from constellation.legacy_routes import route
print('controller_delegated',transferred())
for unit in ('optima-news-collection-historical.service','optima-finlight-content-backfill.service'):
 print(json.dumps(dispatch(None,route(unit))))
s=boto3.client('secretsmanager',region_name='us-east-1')
def key(secret):
 return json.loads(s.get_secret_value(SecretId=secret)['SecretString'])['finlight-api-key']
try:
 print('worker_key_same_as_previous_live_key',hmac.compare_digest(key('newKeys'),key('dataSourceAPIkeys')))
except s.exceptions.ResourceNotFoundException:
 print('could_not_check_key_equivalence')
PY
systemctl is-active optima-news-collection.timer
