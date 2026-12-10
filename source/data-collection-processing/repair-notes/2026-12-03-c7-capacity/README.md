# C7 historical worker capacity check, 3 December 2026

`i-06241bd1c4e91c2fc` was stopped before the user-requested one-time start at 11:36:42 UTC. The existing lifecycle controller adopted the start and resumed historical workers at about 11:38 UTC. The instance is an `m6a.xlarge` with four vCPUs. Its historical-only and metadata-pause markers remain in place. The normal 12-hour cutoff for this session is 23:36 UTC, or earlier if eligible work is exhausted. The automated wake threshold and future schedule did not change.

## What is running

- All 21 configured executors were active (5 raw, 8 legacy, 8 public). Seven C7 historical leases were active at the 11:40 queue sample and none of the other queued invocations was immediately claimable at that instant. These are execution leases, not the complete list of source windows. The lifecycle controller counted 3,583 runnable specialist windows on adoption, led by EDINET (2,097) and Zenodo (1,203).
- Durable S3 manifests confirmed new records in five sampled attempts. EDINET added 6, Zenodo 150, DataCite 600, UNIDO 243, and CNINFO 4. Inherited and freshly committed record counts were compared before counting progress, and the sampled new batches passed SHA-256 readback. The sampled windows were still partial. See `fresh-checkpoint-verification.json`.
- At 11:42 UTC a separate Zenodo window for 23 November 2023 closed, bringing the completed-window count up by one. Its exhausted manifest matched the expected 1,384 records, and the final batch checksum matched storage. See `completed-window-proof.json`.
- No Finlight worker was active here. The old historical news route had 27 verified invocations in the 48 hours before the 2 December cutover and no successful invocations after it. The Finlight handoff is not an estimate of how many EC2 CPU-hours it freed.

## What now limits throughput

- After resume, CPU averaged 21.4% and 24.3% in the two live samples. About 12.7 GiB was available, the worker slice held about 2.0 GiB in the later sample, there was no sustained memory or I/O pressure, and there had been no OOM kill this boot. The preceding full session averaged 16.9% CPU across 145 five-minute CloudWatch samples. Neither memory nor CPU was full during these measurements.
- The previous post-transfer session recorded 7,109 successful invocations with verified checkpoints. Of those, 4,003 specialist invocations (56.3% of the total) reported no historical window outcome. That is distinct from the 284 unique specialist windows reported complete. The largest groups of empty invocations were bioRxiv/medRxiv, Hugging Face, WTO Timeseries, Census, DataCite and EPO. Provider cooldowns, per-window retries and source serialization should be checked before adding instance capacity.
- The live per-worker memory admission check points at a nonexistent flat cgroup path. The actual systemd cgroup is nested under `constellation.slice`. The slice still has enforced 11 GiB high and 13 GiB maximum memory limits. Fix and test the admission path before raising worker concurrency.

The next efficiency step is to avoid queuing specialist invocations before eligible retry times and prioritize runnable windows, then remeasure actual completions rather than lifecycle successes. No worker counts, provider limits, instance size, or timers were changed.
