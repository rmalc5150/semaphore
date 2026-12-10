#!/usr/bin/env bash
set -euo pipefail
# Run from the repository root on the controller. The remote runner never publishes.
out=sandbox/semiotic/news-central-activity-2026-12-08
base=sandbox/semiotic/news-agent-paragraph-2026-12-08/verified
py=.venv-athena/bin/python
split="$1"
case "$split" in
    development) raw="$out/development-final.jsonl" ;;
    holdout) raw="$out/holdout-final.jsonl" ;;
    *) exit 2 ;;
esac
args=()
while IFS= read -r p; do args+=(--handoff "$p"); done < <(find sandbox/semiotic -path '*/news-*/*handoffs/01[13].json' -type f | sort)
"$py" complete_news_central_registry.py "$out/$split.jsonl" "$raw" "$out/source-bindings.json" \
    "$out/$split-verified-registry-snapshot.json" "$out/$split-linked.jsonl" --company-universe "$out" "${args[@]}"
"$py" report_news_central_activity.py "$out" "$out/$split-linked.jsonl" "$base" "$split"
if [ "$split" = holdout ]; then
  "$py" summarize_news_central_calibration.py "$out"
fi
