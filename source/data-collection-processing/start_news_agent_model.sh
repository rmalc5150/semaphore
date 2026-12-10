#!/usr/bin/env bash
set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-0bc32e0dd5683f801
models=/home/ec2-user/semiotic-run/models
run=/home/ec2-user/semiotic-run/agent-paragraph-2026-12-08
mkdir -p "$run"
weights="$models/Qwen3.5-2B-UD-Q4_K_XL.gguf"
printf '%s  %s\n' 0af96165ea615bea39a04118d63f0b6d35908aea850ee4a51aa6151d851b8b35 "$weights" | sha256sum -c -
if curl -fsS --max-time 2 http://127.0.0.1:18088/v1/models 2>/dev/null | python3 -c 'import json,sys; assert any(x["id"]=="optima-agent-qwen35-2b" for x in json.load(sys.stdin)["data"])' 2>/dev/null; then
    exit 0
fi
nohup env LD_LIBRARY_PATH="$models/llama-b12248:/home/ec2-user/semiotic-run/runtime/lib64" \
 "$models/llama-b12248/llama-server" -m "$weights" --host 127.0.0.1 --port 18088 --alias optima-agent-qwen35-2b \
 --ctx-size 12288 --parallel 3 --cache-ram 0 --ctx-checkpoints 2 -ngl 0 -t 4 --threads-batch 4 \
 </dev/null >"$run/server.log" 2>&1 &
pid=$!
printf '%s\n' "$pid" >"$run/server.pid"
for _ in $(seq 1 28); do
    if curl -fsS --max-time 1 http://127.0.0.1:18088/health 2>/dev/null; then exit 0; fi
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
done
tail -n 20 "$run/server.log"
exit 1
