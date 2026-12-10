#!/usr/bin/env bash
# Run on the semiotic worker. It binds the benchmark model only to loopback.
set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-0bc32e0dd5683f801
optima_isic_root=/home/ec2-user/semiotic-run/models
optima_isic_run=/home/ec2-user/semiotic-run/isic-news-benchmark
optima_isic_model="$optima_isic_root/Qwen3.5-4B-UD-Q4_K_XL.gguf"
optima_isic_hash=b252c5610a42ca82d20fe2a12813e9d069eed89292907e26c783eeb0bc961bc7
mkdir -p "$optima_isic_run"
printf '%s  %s\n' "$optima_isic_hash" "$optima_isic_model" | sha256sum -c -
printf '%s  %s\n' "$optima_isic_hash" "$optima_isic_model" >"$optima_isic_run/model-sha256.txt"
if curl -fsS --max-time 2 http://127.0.0.1:18086/v1/models | python3 -c '
import json,sys
sys.exit(not any(m["id"]=="optima-isic-qwen35-4b" for m in json.load(sys.stdin)["data"]))
' 2>/dev/null; then
    exit 0
fi
if test -f "$optima_isic_run/server.pid" && kill -0 "$(cat "$optima_isic_run/server.pid")" 2>/dev/null; then
    echo "Existing ISIC model process is not ready. See $optima_isic_run/server.log." >&2
    exit 1
fi
nohup env LD_LIBRARY_PATH="$optima_isic_root/llama-b12248:/home/ec2-user/semiotic-run/runtime/lib64" \
    "$optima_isic_root/llama-b12248/llama-server" -m "$optima_isic_model" --host 127.0.0.1 \
    --port 18086 --alias optima-isic-qwen35-4b --ctx-size 12288 --parallel 1 -ngl 0 -t 4 \
    --threads-batch 4 </dev/null >"$optima_isic_run/server.log" 2>&1 &
optima_isic_pid=$!
printf '%s\n' "$optima_isic_pid" >"$optima_isic_run/server.pid"
for _ in $(seq 1 30); do
    if curl -fsS --max-time 1 http://127.0.0.1:18086/health 2>/dev/null; then
        exit 0
    fi
    if ! kill -0 "$optima_isic_pid" 2>/dev/null; then
        break
    fi
    sleep 1
done
tail -n 15 "$optima_isic_run/server.log" >&2
exit 1
