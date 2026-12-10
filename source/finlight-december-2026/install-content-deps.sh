#!/usr/bin/env bash
set -euo pipefail
umask 027
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-08311762628a9830f
base=/opt/constellation/finlight
runtime=${1:-$base/current}
python=/opt/constellation/legacy-venv/bin/python
shared=/opt/constellation/trial-specialists/deps
unit=/etc/systemd/system/optima-finlight-worker-content.service
test -r "$runtime/finlight_content.py" && test -f "$unit"

exec 9>"$base/.install-content-deps.lock"
flock -x 9
stage=$(mktemp -d "$base/content-deps.XXXXXXXX")
pending="$base/.content-deps.next"
cleanup() {
    rm -f -- "$pending"
    if [[ $(readlink "$base/content-deps-current" 2>/dev/null || true) != "$stage" ]]; then
        rm -rf -- "$stage"
    fi
}
trap cleanup EXIT

# Preserve the ARM wheels used by the validated release. Nothing in the live,
# archive, publication, or shared Python environments is changed.
cp -a "$base/deps/." "$stage/"
# The December installer overlaid dateutil 2.9 on an earlier 4.0 resolver
# result. Retain only the metadata for the version whose code is installed.
if [[ -d $stage/python_dateutil-2.9.0.post0.dist-info && -d $stage/python_dateutil-4.0.0.dist-info ]]; then
    rm -rf -- "$stage/python_dateutil-4.0.0.dist-info"
fi
chgrp -hR ec2-user "$stage"
chmod -R g+rX,o-rwx "$stage"

runuser -u ec2-user -- env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$runtime:$stage:$shared" "$python" -B - <<'PY'
from importlib import metadata
import boto3, dateutil, pyarrow, trafilatura
from finlight_content import extract_html

assert trafilatura.__version__ == '2.3.1'
assert dateutil.__version__.startswith('2.')
assert metadata.version('python-dateutil') == dateutil.__version__
paragraphs = [
    'The regional observatory recorded measurable rainfall across the valley overnight. Researchers published their results this morning after checking instruments at every station.',
    'The team compared satellite measurements with temperature and river readings. Its independent review found a steady increase in water flow without any equipment failures.',
    'The agency released the measurements with the complete field notes. Engineers will monitor the watershed and issue a revised bulletin after the next round of readings.',
]
html = ('<html><body><article><h1>Regional observatory report</h1>'
        + ''.join(f'<p>{text}</p>' for text in paragraphs) + '</article></body></html>').encode()
result = extract_html(html, 'https://example.com/observatory', 'Short summary only.')
assert len(result) > 300 and 'regional observatory' in result.lower()
print(f'Finlight service-user extraction verified with Trafilatura {trafilatura.__version__}')
PY

install -d -m 0755 "$unit.d"
dropin=$(mktemp "$unit.d/.content-deps.XXXXXXXX")
cat >"$dropin" <<UNIT
[Service]
Environment=PYTHONPATH=$base/content-deps-current:$shared
UNIT
chmod 0644 "$dropin"
ln -sfn "$stage" "$pending"
mv -Tf "$pending" "$base/content-deps-current"
mv -Tf "$dropin" "$unit.d/30-content-deps.conf"
