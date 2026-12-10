# Historical dispatcher and worker right-sizing, 3 December 2026

The controller now defers specialist sources with a verified source-wide cooldown or with every remaining, accounted-for window waiting for its recorded retry time. It uses exact S3 checkpoint keys and a short cache of proven deferrals. It does not infer that an unattempted window is in cooldown. Existing queued invocations can move to the confirmed retry time if no worker holds their lease. The live dispatch log shows source-wide waits for bioRxiv/medRxiv, EPO and WTO Timeseries, and all-window waits for Hugging Face and US Census trade.

EDINET and Zenodo are considered first by the dispatcher and preferred for new C7 legacy claims. Older eligible work still gets a turn, and the one-lease-per-source and provider request gates remain unchanged.

The worker memory guard now follows the actual nested systemd cgroup. The live check tested both sides of the guard against a running worker's slice. The worker slice has a 5 GiB high mark and a 6 GiB ceiling, and admission of new worker jobs waits above 4.5 GiB. The 5 raw, 8 legacy and 8 public workers were all verified active. No executor count was increased.

## Resize and verification

- The instance is now `m6a.large` (2 vCPUs and 8 GiB), down from `m6a.xlarge` (4 vCPUs and 16 GiB). The first attempt rolled back when the instance-type readback lagged after modification. The retry waited for the readback before starting. Both stops happened only after active worker services and pending checkpoints were empty. The normal lifecycle resumed historical collection at 11:59 UTC, preserving today's original 23:36 UTC cutoff and the future wake policy.
- The 45-second sample immediately before the resize showed 28.2% CPU and about 16% of usable RAM in use. Two working samples after the resize showed 45.5% and 22.3% CPU, and 27.5% and 26.1% of usable RAM in use, respectively. Neither sample showed memory pressure or an OOM. These are short samples, not a full-cycle throughput comparison. Utilization remains below 90%.
- Zenodo reported two newly closed windows after the resize in the first checkpoint snapshot. The sampled 24 January 2024 window exhausted pagination with 1,398 records, added 48 in the attempt, and its final batch matched the stored checksum. UNIDO and CNINFO also advanced. EDINET had an active worker lease at 12:02 UTC, and no NHSBSA work was runnable or running.

No metadata jobs were enabled, and no provider quotas changed. Another memory-only reduction would not solve the CPU shortfall. The useful next experiment, if needed, is to add source-safe independent windows for providers with room in their quotas and measure completions, before reducing memory again.
