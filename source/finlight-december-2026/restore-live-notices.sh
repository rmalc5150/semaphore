set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-08311762628a9830f
d=/etc/systemd/system/optima-finlight-worker-live.service.d
install -d -m 0755 "$d"
cat >"$d/90-metadata-notify.conf" <<'UNIT'
[Service]
Environment=METADATA_ENGINE_NOTIFY=1
UNIT
systemctl daemon-reload
systemctl show optima-finlight-worker-live.service -p DropInPaths
