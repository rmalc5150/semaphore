# C7 historical-backfill forecast, 3 December 2026

At 14:35 UTC, C7 (`i-06241bd1c4e91c2fc`, `m6a.large`) was running on its historical-only schedule. The queue had five active leases and nine claimable invocations. These are execution requests, not the underlying source windows. The latest verified receipts for all 39 assigned specialist routes reported 29 configured routes drained, 5,666 windows remaining across 10 routes, and 3,399 conservatively runnable at the snapshot. Deliberately paused and transferred lanes are outside these figures.

Under uninterrupted 12-hour run and 12-hour rest cycles, approximately 345 C7 running hours remain before the historical authorization expires at 23:59:59 UTC on December 31. That is an optimistic upper bound, because the 10-hour wake threshold, startup and checkpoint drain time, and provider cooldowns can reduce it. Today's scheduled cutoff is 23:36 UTC.

| Source | Remaining | Runnable | Completed after 12:33 UTC | Rate per running hour | Rate needed by December 31 |
| --- | ---: | ---: | ---: | ---: | ---: |
| EDINET | 2,237 | 2,092 | 3 | 1.47 | 6.48 |
| Zenodo | 1,341 | 1,166 | 12 | 5.89 | 3.89 for the full remaining queue, if runnable |
| EPO OPS | 1,088 | 0 | 0 | No current completion rate | 3.15 after recovery |

The rate samples span about two running hours after the Zenodo concurrency trial ended. EDINET's broader sample was 65 completions in 48 wall-clock hours, also below the roughly 79 completions per calendar day needed at present. Recent EDINET window failures include invalid document formats and missing originals. Zenodo's 1,166 runnable windows would take roughly 198 C7 hours at the measured serial pace. That is conditional on comparable window sizes and no new delays. The other 175 windows need a separate recovery path, mostly to refresh stale source counts. EPO OPS was in cooldown at the snapshot. Its 131 completions in the previous seven calendar days would also fall short of the 1,088 remaining, and 890 current failed windows had a recent 404 result. Several smaller routes are also waiting on provider retries or repairs.

The full backlog is not on target. The useful next steps are to address EDINET's document failures and verify a faster path to close complete dates, and to reconcile EPO's repeated 404s before bulk retrying. The configured route cutoffs are mainly in October or November and are not a claim of complete January 2016–December 2026 historical coverage. No worker, schedule, or capture configuration was changed for this snapshot.

Evidence is in `live.json`. The completed EDINET and Zenodo samples in `verified-completion-samples.json` both matched their exhausted manifests, expected record counts and selected raw batch checksums. No Athena queries or bucket listings were used.
