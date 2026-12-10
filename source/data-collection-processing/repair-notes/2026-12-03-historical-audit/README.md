# Historical capture health check, 3 December 2026

The audit checked 269 catalogue entries without starting Athena. It used the existing route registry, indexed reads of the operational RDS queue, exact S3 scheduler and capture checkpoints, and exact raw-object metadata. The checks do not list buckets or rescan raw archives. The `source-audit.tsv` also records manual reviews, worklist slots, and intentional holds. Raw samples are existence and size checks, not full-interval or artifact-content verification.

## Results

- Confirmed 220 linked, nonempty raw samples. Two linked samples on held sources were not read. Forty-seven catalogue entries had no linked sample in the overview. Fourteen of those were held. Among active sources the audit found 23 entries with neither an automated trace nor a linked sample, five entries with a route but no linked sample, and five with a narrower review already recorded. These warrant targeted reconciliation, not an assertion that raw data is absent.
- Found 98 version-matched drained-route receipts and 29 sources with only terminal specialist windows in their stored plans. The configured route windows and provider cadence still define the scope. The audit found 21 entries with a queued or retryable route, four active provider cooldowns and two sources whose latest specialist attempt failed.
- The ten selected plan entries (019, 021–026, 028, 029 and 031) each have a retrievable raw sample. ChiCTR and NMPA still have work queued. For the other eight, the configured route reports a drain or terminal windows. No individual release-history task was closed on that evidence alone.
- C7 stopped at 02:28 UTC as scheduled. Its 12-hour off period and existing 10-hour minimum-work threshold were left unchanged. The last controller estimate was about 26 hours of eligible work, so the next eligible wake is about 14:28 UTC, subject to a fresh threshold check. Historical authorization is enabled. The always-on worker was running. Its journals reported OpenDART at 6,181 rows into the January 2016 scope and three recent complete PortWatch days. Copernicus completed 135 windows in the recent 48-hour lookback but went into cooldown after a provider HTTP 500.
- Google Patents had 51 completed capture windows and April 2020 as the next month at 11:03 UTC. Finlight's dedicated archive service was active, with next discovery dates of 20 December 2016 and 4 April 2024 in the two ranges. These are capture checkpoints, not publication or full-text counts.

## Changes and follow-up

- The KAKEN reader now treats the confirmed count-only empty envelope as a deferral. The live service reported the specific deferral at 11:08 UTC. The cursor remains unchanged. The National Institute of Informatics confirmed its project search was returning zero results, including for known nonempty years. [Provider incident notice](https://support.nii.ac.jp/ja/news/kaken/20261203)
- The OpenAlex bridge now emits an explicit quota deferral when it reaches the existing UTC page cap. The regular 11:14 UTC run confirmed the new status. No cap, cursor or coverage rule changed. The inspected bridge had 20,000 archived rows for 4 November and had used all 2,100 bridge pages for 3 December.
- The unresolved items are in the 3 December appendix of `historical-backfill-weekday-plan.txt`. Important examples are the Hugging Face checkpoint conflict, ten unverified Census trade periods, source cooldowns and unchanged publication gaps. At the time of the audit the NHSBSA worklist hold and active scheduler disagreed. The owner's follow-up confirmed the pause. [Pause verification](../2026-12-03-nhsbsa-pause/verification.json)
- Existing paid-source holds, legacy metadata pause, and daily/historical ownership were left intact. No IAM change or manual worker restart is required for this audit.

## Repeat the inspection

From the repository on the controller, with its EC2 role available:

```bash
env -u AWS_PROFILE -u AWS_DEFAULT_PROFILE AWS_CONFIG_FILE=/dev/null \
  AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1 \
  .venv-athena/bin/python -B -m constellation.historical_backfill_audit \
  --output /tmp/optima-historical-audit --verify-objects
```

Omit `--verify-objects` for status-only runs. Use `--reuse-snapshot` to reclassify a saved operational snapshot without rereading the queue and scheduler checkpoints. The script does not mutate the queue, start providers, or send notifications.
