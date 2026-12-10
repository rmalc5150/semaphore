# Classifying the activity in a news article with ISIC Rev. 5

This is a sandbox-only model deployment, separate from the production metadata engine and the People and company registries. It uses Qwen3.5‑4B on the existing m7i.xlarge EC2 worker. The model never receives a source fallback, publisher sector, baseline label, review label, or externally supplied company classification.

- [Qwen3.5-4B model card](https://huggingface.co/Qwen/Qwen3.5-4B) (Apache 2.0)
- [Unsloth UD-Q4_K_XL GGUF and its published checksum](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/blob/main/Qwen3.5-4B-UD-Q4_K_XL.gguf)
- [UN ISIC Rev. 5 structure and explanatory notes](https://unstats.un.org/unsd/classifications/Econ/isic)

The worker's staged GGUF is 2,912,109,728 bytes. Its SHA-256 is `b252c5610a42ca82d20fe2a12813e9d069eed89292907e26c783eeb0bc961bc7`. The worker uses its existing llama.cpp b12248 runtime with CPU inference, four threads, one slot, a 12,288-token context, and a listener on `127.0.0.1:18086`. No article evidence goes to an external model host.

## Input, inference, and acceptance

1. The controller reads the frozen handoff. The worker verifies the raw publisher object's SHA-256 and requires the same canonical URL or verified native article ID and a readable, ungated publisher body. Rejected originals never reach the model.
2. The model receives the extracted body text in its original language, the title, and all 22 official section code/title pairs from the repository's UN structure snapshot. The prompt adds nine decision notes for often-confused categories. It only attempts section-level labels. The benchmark does not claim to have loaded all the UN explanatory notes or to use a fine-tuned ISIC model.
3. The default prompt version is now `news-isic-read-original@1.1.0`. It makes the model identify the substantive activity first. If it finds none, it may classify the main actor's actual activity when the text explicitly describes it. Otherwise it abstains. No target uses the source fallback as evidence.
4. The model selects a numbered passage such as `P4-S2`. This is the second extracted span in paragraph four, not a label supplied by the publisher. The runner checks the ID against the passages actually sent and retrieves the exact text and offsets itself. Duplicate wording in different places is distinguishable by ID. A valid passage proves where the evidence is, not that it establishes the selected ISIC industry. If a full extracted article exceeds the tested context, the run records a skip rather than truncating the article. The earlier re-copy-and-verify method can be reproduced with the worker CLI's explicit `--evidence-mode quote` setting.
5. Never change the existing ISIC, scope, or registry during this benchmark. A legacy source fallback remains a routing label. Candidates, abstentions, inference failures and original-admission failures have distinct statuses.

## Cohorts and review

- [Same-article run](../sandbox/semiotic/news-isic-qwen35-4b-2026-12-07/) replays the exact 35 observation IDs from the previous news multipass pilot, with 12 original-article reference judgments recorded before model-output comparison. The workbook distinguishes expected abstention from model failure. A borderline example is intentionally shown separately from clear cases.
- [Fresh-article run](../sandbox/semiotic/news-isic-qwen35-4b-fresh-2026-12-07/) freezes unused observations from the earlier 50-per-source archive. Duplicate observation IDs, URLs and archive hashes are excluded, with a publisher cap applied to the deterministic draw. The chosen headlines were checked for repeats of the same event. Six reference judgments were recorded before model inference. Both reference sheets are assistant-reviewed diagnostic sets, not independently adjudicated gold labels or production accuracy estimates.

## What the same-article evaluation showed

Of 35 replayed records, 33 originals reached the model. It returned 25 candidates with verified quote offsets, including 23 where the existing runner used source fallback. All eight other model results failed the exact-quote check against the nominated paragraph. Neither of the other two records had an admissible article body. Median per-article inference was 39 seconds on the CPU worker.

Of eight reviewed articles with a usable content label, the model matched the reference section on five and the current runner matched two. On the four reviewed cases where the reference expected fallback, the model never abstained, while the current runner fell back on all four. That gives 5 of 12 section or fallback matches for the model against 6 of 12 for the baseline. Requiring matching object/actor scope as well reduced the model score to 4 of 12. These are diagnostic comparisons on a small set, not general accuracy estimates.

A report about Chinese healthcare fund holdings illustrates an improvement. The model chose L for the financial activity of holdings and fund investment rather than using J for the news feed or C for biopharmaceutical manufacturing. In contrast, an anchored quote about a company hosting an Investor Day did not support the model's inferred securities-trading activity. The quote told us where it looked, not that it interpreted the activity correctly.

This evaluation motivated two separate changes. The numbered-passage replay tests the evidence format without adding a semantic verifier. Semantic verification would separately check that the chosen activity is the article's focus, not a venue, quoted aside, research-themed agenda, or sponsor.

## Untouched-article check

The identical model and prompt processed 10 admissible originals from the 12-record follow-up. It returned five candidates with verified quote locations. Five failed the exact-quote check, and two records did not reach the model because their publisher body or identity could not be verified. It matched one of six reviewed decisions, including one of the three clear cases. Median inference was 28 seconds. No deterministic-rule baseline was available on these exact held-out records.

## Paired numbered-passage replay

The paired test reuses all 18 previously reviewed original articles, including the 12 from the first cohort and the six from the unseen cohort. The original bodies, reference judgments, model weights, settings, and taxonomy are unchanged. Only the evidence representation and return format differ. The same reference score requires the right section or an explicit abstention where the reference expects a source fallback. A rejected answer does not count as an abstention. Scope agreement is reported separately.

Section-or-abstention matches rose from **6 of 18 to 10 of 18**. Evidence rejections fell from six to zero. The numbered version recovered four correct decisions from those six previous rejections and preserved all six previous section matches. On the 12 clear reviewed cases, the count rose from six to nine. The numbered version proposed a section in all five cases where the reference expected a fallback, so it is still a candidate generator and does not replace the existing final assignment logic. No production labels or Athena publication changed.

See the [paired comparison CSV](../sandbox/semiotic/news-isic-numbered-passages-2026-12-07/paired-comparison.csv) and [paired metrics](../sandbox/semiotic/news-isic-numbered-passages-2026-12-07/paired-summary.json). The comparison checks the two runs against the same artifact checksums and verifies that each numbered passage resolves to the exact extracted text at its stored HTML path and offsets.

## Reproduce

The loopback model was started on the worker. Use [the worker startup script](../start_news_isic_model.sh) there if it needs to be restarted. From the controller environment, using the current role and private EC2 route, run a new lowercase sandbox run directory:

```bash
.venv-athena/bin/python news_isic_benchmark_controller.py sandbox/semiotic/RUN
.venv-athena/bin/python news_isic_benchmark.py report \
  sandbox/semiotic/RUN/worker-candidates.jsonl \
  sandbox/semiotic/news-multipass-2026-12-07/news-readout.csv \
  sandbox/semiotic/RUN/isic-comparison.csv sandbox/semiotic/RUN/summary.json \
  --review sandbox/semiotic/RUN/reviewed-reference.csv
```

Pass `--handoffs FINLIGHT_HANDOFF PEOPLE_RSS_HANDOFF` to use another frozen two-source selection. `--prepare-only` stages admitted originals for blind review without calling the model. The inference stream is journaled per observation on the worker and can resume with an identical run name and configuration. The report uses the existing Calc-safe CSV formatter.
