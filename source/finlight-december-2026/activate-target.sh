set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-08311762628a9830f
systemctl enable --now optima-finlight-worker-live.timer optima-finlight-worker-archive.timer optima-finlight-worker-publication.timer optima-finlight-worker-content.timer optima-finlight-worker-pilot.timer
systemctl start --no-block optima-finlight-worker-live.service
systemctl list-timers --all --no-pager | grep 'optima-finlight-worker'
