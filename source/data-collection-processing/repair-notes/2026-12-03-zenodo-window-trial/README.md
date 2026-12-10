# Historical backfill concurrency trial

Run on `i-06241bd1c4e91c2fc` on 3 December 2026, UTC. Only the isolated Zenodo historical worker participates. The EDINET collector, other C7 executors, and the daily and metadata controls keep their existing behavior. The daily Zenodo route shares the same rate gate but does not run parallel windows.

Zenodo publishes a limit of 30 search requests per minute and 2,000 total guest requests per hour. The trial applies a three-second, cross-host admission interval to both configurations, which allows at most 20 admissions per minute and 1,200 per hour for the governed clients. Paired windows have distinct checkpoints and non-overlapping date ranges. Each invocation has one scheduler writer and keeps the existing route lease, page budget, and scheduler retry rules. An HTTP limit or server error stops peer admissions, and memory guardrails fall back to serial. [Zenodo API limits](https://developers.zenodo.org/#rate-limiting)

The trial uses four five-minute blocks, with one, two, two, and one eligible windows in flight. The serial bookends reduce the effect of source variation over time. A started wave can checkpoint after a phase boundary and is attributed to the phase that started it. The 20-minute canary expires automatically. Counts use new exhausted windows with checkpoint-verified execution receipts, not partial attempts or rereads of already complete windows. Committed pages and request counts help interpret short-term changes in window mix. Hourly rates are normalized from the measured time, not measured across entire hours.

Backups of pretrial worker files are under `/opt/constellation/legacy-repair-backups/2026-12-03-zenodo-window-trial` on C7. The deployment did not restart any worker. Verification read exact S3 keys and targeted queue rows. It did not run Athena or list S3 buckets.

## Results

| Mode | Measured schedule time | Verified invocations | Completed windows | Windows per hour equivalent | Committed pages | Pages per active collector minute |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| One window | 10 min | 2 | 1 | 6 | 74 | 14.2 |
| Two independent windows | 10 min | 3 | 5 | 30 | 123 | 16.5 |

The two-window run committed about 16% more pages per active collector minute. The fivefold completion-rate difference came from six completed windows total, different date windows, and less waiting between measured parallel invocations. Treat it as a positive signal, not a sustained drain-rate estimate. All six complete manifests passed exhaustion and count checks. One raw batch from each phase with completed work matched its stored checksum. No provider failures or OOM events were observed. The lowest Zenodo remaining-limit reading was 11 in the parallel blocks. Short whole-host measurements showed 17–32% CPU and 33–34% RAM in the parallel blocks.

The temporary trial marker was removed after expiry. The worker is back to serial operation with the shared three-second Zenodo request gate. EDINET continued unchanged, and metadata is still paused. A longer matched test should compare windows nearer the same stage of pagination before using two-window mode as the default.
