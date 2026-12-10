#!/usr/bin/env bash
# Re-score already captured evidence; does not run LLM completions.
set -euo pipefail
folder="$1"
split="$2"
features="$3"
candidates="$4"
test "$split" = development || test "$split" = holdout
(cd "$folder" && sha256sum -c corpus.sha256 review.sha256)
for track in isic agent; do
    run_args=()
    for config in "$folder"/"$track"-[123]-*.json; do
        name=$(basename "$config" .json)
        output="$folder/$split-$name.jsonl"
        py=(.venv-athena/bin/python news_agent_study.py score "$folder/$split.jsonl" "$output"
            --track "$track" --config "$config" --features "$features")
        if test "$track" = agent; then py+=(--candidates "$candidates"); fi
        "${py[@]}"
        run_args+=(--run "$output")
    done
    .venv-athena/bin/python report_news_agent_study.py "$folder" "$split" "$track"         "${run_args[@]}" --csv "$folder/$split-$track-comparison.csv"
done
