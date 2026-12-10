#!/usr/bin/env bash
# Run only once regular sandbox inference has exited. Reuses the loaded weights on the same worker.
set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-0bc32e0dd5683f801
batch_model=/home/ec2-user/semiotic-run/models
batch_dir=/home/ec2-user/semiotic-run/isic-news-benchmark
batch_weights="$batch_model/Qwen3.5-4B-UD-Q4_K_XL.gguf"
test "$(cut -d' ' -f1 "$batch_dir/model-sha256.txt")" = b252c5610a42ca82d20fe2a12813e9d069eed89292907e26c783eeb0bc961bc7

if curl -fsS --max-time 2 http://127.0.0.1:18087/health >/dev/null 2>&1; then exit 0; fi
if test -s "$batch_dir/server.pid"; then
    current_pid=$(cat "$batch_dir/server.pid")
    if kill -0 "$current_pid" >/dev/null 2>&1; then
        tr '\000' ' ' <"/proc/$current_pid/cmdline" | grep -Fq -- '--port 18086 --alias optima-isic-qwen35-4b'
        curl -fsS --max-time 2 http://127.0.0.1:18086/slots | python3 -c '
import json, sys
slots = json.load(sys.stdin)
assert slots and all(slot.get("is_processing") is False for slot in slots), "Existing service has active inference"
'
        kill -TERM "$current_pid"
        for _ in $(seq 1 20); do
            curl -fsS --max-time 1 http://127.0.0.1:18086/health >/dev/null 2>&1 || break
            sleep 1
        done
        rm "$batch_dir/server.pid"
    fi
fi

for _ in $(seq 1 20); do
    free_kib=$(awk '/MemAvailable:/ {print $2}' /proc/meminfo)
    test "$free_kib" -ge 5500000 && break
    sleep 1
done
test "$free_kib" -ge 5500000
nohup env LD_LIBRARY_PATH="$batch_model/llama-b12248:/home/ec2-user/semiotic-run/runtime/lib64" \
  "$batch_model/llama-b12248/llama-server" -m "$batch_weights" --host 127.0.0.1 --port 18087 \
  --alias optima-isic-qwen35-4b --ctx-size 18432 --parallel 3 --cache-ram 0 \
  --ctx-checkpoints 2 -ngl 0 -t 4 --threads-batch 4 </dev/null >"$batch_dir/calibration-batch.log" 2>&1 &
batch_pid=$!
printf '%s\n' "$batch_pid" >"$batch_dir/calibration-batch.pid"
for _ in $(seq 1 28); do
    if curl -fsS --max-time 1 http://127.0.0.1:18087/health 2>/dev/null; then exit 0; fi
    kill -0 "$batch_pid" 2>/dev/null || break
    sleep 1
done
tail -n 18 "$batch_dir/calibration-batch.log"
exit 1
