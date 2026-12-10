set -euo pipefail
systemctl list-timers --all --no-pager | grep 'optima-finlight-worker' || true
for lane in live archive publication content pilot; do
  unit=optima-finlight-worker-$lane
  echo "$unit"
  systemctl show "$unit".service -p ActiveState -p Result -p ExecMainStatus -p MemoryCurrent
  journalctl -u "$unit".service --no-pager -o cat -n 9 | cut -c1-800
done
free -m
df -h / 
base=/opt/constellation/finlight
sudo -u ec2-user env PYTHONPATH="$base/deps:/opt/constellation/trial-specialists/deps" AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1 CONSTELLATION_VERIFY_MISSING_S3_KEYS=1 /opt/constellation/legacy-venv/bin/python -B "$base/current/finlight_december.py" status 
