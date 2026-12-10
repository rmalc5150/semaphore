set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-08311762628a9830f
base=/opt/constellation/finlight
test -L "$base/staged"
py=/opt/constellation/legacy-venv/bin/python
deps="$base/deps:/opt/constellation/trial-specialists/deps"
env PYTHONPATH="$deps" "$py" -m pip --disable-pip-version-check install --quiet --retries 1 --timeout 12 --only-binary=:all: --target "$base/deps" --upgrade 'python-dateutil>=2.8,<3'
env PYTHONPATH="$deps" "$py" -B - <<'PY'
import boto3, pyarrow, trafilatura, dateutil
from trafilatura import extract
print('dependencies',boto3.__version__,pyarrow.__version__,trafilatura.__version__,dateutil.__version__)
assert dateutil.__version__.startswith('2.')
PY
ln -sfn "$(readlink -f "$base/staged")" "$base/current"
cat >/etc/systemd/system/optima-finlight-worker.slice <<'UNIT'
[Unit]
Description=Finlight isolated worker resource budget

[Slice]
CPUAccounting=true
CPUWeight=80
MemoryAccounting=true
MemoryHigh=640M
MemoryMax=850M
IOWeight=80
UNIT
for lane in live archive publication content pilot; do
  name=optima-finlight-worker-$lane
  priority=10
  timeout=8min
  max=320M
  when='*-*-* *:00/10:00 UTC'
  case "$lane" in
    live) priority=3; timeout=8min; max=256M; when='*-*-* *:01/5:00 UTC';;
    archive) priority=8; timeout=9min; max=320M; when='*-*-* *:05/10:00 UTC';;
    publication) priority=9; timeout=9min; max=455M; when='*-*-* *:03/5:00 UTC';;
    content) priority=15; timeout=6min; max=260M; when='*-*-* *:02/5:00 UTC';;
    pilot) priority=18; timeout=2min; max=180M; when='*-*-* *:08/15:00 UTC';;
  esac
  cat >"/etc/systemd/system/$name.service" <<UNIT
[Unit]
Description=Finlight $lane on the always-on worker
After=network-online.target
Wants=network-online.target
ConditionPathExists=$base/current/finlight_december.py

[Service]
Type=oneshot
User=ec2-user
Group=ec2-user
WorkingDirectory=$base/current
Slice=optima-finlight-worker.slice
Nice=$priority
MemoryMax=$max
Environment=AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1
Environment=AWS_EC2_METADATA_DISABLED=false CONSTELLATION_VERIFY_MISSING_S3_KEYS=1 PYTHONDONTWRITEBYTECODE=1
Environment=PYTHONPATH=$deps ARROW_NUM_THREADS=1 MALLOC_ARENA_MAX=2 FINLIGHT_WORK=/var/lib/optima-finlight
ExecStart=$py -B $base/current/finlight_december.py $lane
TimeoutStartSec=$timeout
TimeoutStopSec=75s
KillSignal=SIGINT
SuccessExitStatus=2
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/optima-finlight
PrivateTmp=true
UNIT
  cat >"/etc/systemd/system/$name.timer" <<UNIT
[Unit]
Description=Finlight $lane schedule UTC
[Timer]
OnCalendar=$when
Persistent=true
RandomizedDelaySec=12
Unit=$name.service
[Install]
WantedBy=timers.target
UNIT
done
bash "$base/current/install-content-deps.sh" "$base/current"
systemd-analyze verify /etc/systemd/system/optima-finlight-worker*.service /etc/systemd/system/optima-finlight-worker*.timer
systemctl daemon-reload
systemctl start optima-finlight-worker-pilot.service
journalctl -u optima-finlight-worker-pilot.service -o cat -n 6 --no-pager
