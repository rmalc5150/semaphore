# November 28 monitor inspection SMS

S3 alert history shows that the 06:05:38 UTC SMS was caused by the daily audit's follow-up health exporter attempting to write an optional batch cache under its read-only workspace mount. The daily audit had already succeeded, with 15 Athena queries and sampled S3 evidence covering seven manifests and 332 objects. The standalone health report cleared the incident by the 06:35 UTC watchdog check.

The audit hook now invokes the health exporter with `--read-only-cache`. It can reuse matching durable cache entries and still verifies objects that miss the cache. It publishes the same S3 health report, including real inspection errors. The standalone health service remains the cache writer. The audit's writable paths and schedule are unchanged. The repository service template and installed command override both carry the change.

The targeted monitoring suite passed 52 tests. No capture jobs were restarted.

The live replay passed 15 fresh Athena queries and S3 checks for seven manifests and 389 objects. The follow-up published a clean health report at **10:01:41 UTC** under the existing strict sandbox. The audit unit finished normally at **10:01:59 UTC**. Read-only evaluation of the fresh report did not reproduce the high incident. See `original-alert.json`, `audit-after.json` and `health-after.json`.
