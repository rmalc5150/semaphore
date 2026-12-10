#!/usr/bin/env bash
# Return the private sandbox to its normal inference endpoint after calibration.
set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-0bc32e0dd5683f801
calibration_restore_dir=/home/ec2-user/semiotic-run/isic-news-benchmark
if test -s "$calibration_restore_dir/calibration-batch.pid"; then
    calibration_restore_pid=$(cat "$calibration_restore_dir/calibration-batch.pid")
    if kill -0 "$calibration_restore_pid" 2>/dev/null; then
        tr '\000' ' ' <"/proc/$calibration_restore_pid/cmdline" | grep -F -- '--port 18087' >/dev/null
        curl -fsS --max-time 2 http://127.0.0.1:18087/slots | python3 -c '
import json, sys
slots = json.load(sys.stdin)
assert slots and all(slot.get("is_processing") is False for slot in slots), "Calibration has active inference"
'
        kill -TERM "$calibration_restore_pid"
        for _ in $(seq 1 20); do
            status=$(ps -o stat= -p "$calibration_restore_pid" || :)
            [[ -z "$status" || "$status" = Z* ]] && break
            sleep 1
        done
    fi
    rm "$calibration_restore_dir/calibration-batch.pid"
fi
bash "$calibration_restore_dir/start-news-isic-model.sh"
curl -fsS --max-time 4 http://127.0.0.1:18086/health
