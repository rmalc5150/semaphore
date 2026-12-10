set -eu
cat /sys/devices/virtual/dmi/id/board_asset_tag
systemctl list-timers --all --no-pager | grep -Ei 'news|finlight|historical-dispatch' || true
for u in optima-news-collection optima-finlight-content-backfill optima-news-publication optima-historical-dispatch; do
  systemctl show "$u.service" -p LoadState -p ActiveState -p SubState -p ExecMainPID -p NRestarts
done
repo=/home/ec2-user/data-collection-processing
ls -l "$repo"/{news_operations.py,news_publication.py,finlight_backfill.py}
sha256sum "$repo"/{news_operations.py,news_publication.py,finlight_backfill.py}
runuser -u ec2-user -- "$repo/.venv-athena/bin/python" -B - <<'PY'
import boto3
ec=boto3.client('ec2',region_name='us-east-1')
r=ec.describe_instances(Filters=[{'Name':'instance-state-name','Values':['running','stopped']}])
for r in r['Reservations']:
 for i in r['Instances']:
  print(i['InstanceId'],i['State']['Name'],i['InstanceType'],next((t['Value'] for t in i.get('Tags',[]) if t['Key']=='Name'),''))
PY
