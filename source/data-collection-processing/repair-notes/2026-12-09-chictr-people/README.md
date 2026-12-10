# ChiCTR throttling and people-feed access — December 9, 2026

## People collector

The three alerts shared one cause. Fierce Biotech denied the biotech RSS
request with HTTP 403. The feed subprocess returned 1, which failed the
service even though the eight other feeds and the archive lane continued.
The publisher's biotech and all-stories RSS links both returned HTTP 403
when tried directly from the collector host.
[Publisher RSS directory](https://www.fiercebiotech.com/fiercebiotechcom/rss-feeds)

A denial from the RSS URL itself is now recorded as a publisher-specific
partial capture with its original failed manifest, snapshot date, and
24-hour retry deadline. The service still fails on unexpected errors.
No access checks were bypassed. A later current feed is not evidence that
an unavailable earlier snapshot was recovered.

The 20:30 UTC replay exited successfully. Eight other feed manifests were
already complete. The archive lane committed a fresh, three-record manifest
at 20:31:07 UTC. Fierce Biotech remains blocked, with its next retry eligible
December 10 at 20:30 UTC. No intervention is needed unless this feed is
required, in which case an approved feed or archive from the publisher is
needed.

## ChiCTR daily

Decodo returned 429 twice while ChiCTR was requesting page 2 for the
September 24 window. The retry for the separate September 25 window passed
the throttle that morning and ended at the ordinary page cap.

A terminal 429 now pauses subsequent ChiCTR daily universe epochs until the
same saved deadline. The bounded same-request retry, page limits, quotas,
and schedules are unchanged. Other sources are not paused by this ChiCTR
gate. [Decodo's 429 guidance](https://decodo.com/faq/error-codes/error-429)

The one-window September 24 replay refreshed a changed registry snapshot,
committed two checksum-verified listing pages at 20:32 UTC, and left the
cursor at page 3. It received no 429. The window is still partial at the
ordinary page cap, with no matching September 24 trials in those pages.

The health report checked at 20:32:46 UTC had no inspection errors. A fresh
evaluation cleared the ChiCTR 429 and both people-service exit alerts. Of
the four reported alerts, only the Fierce Biotech feed 403 remains. The saved
scheduled watchdog snapshot was older at the time of verification.
[Verified receipts and alert evaluation](verification.json)

All 123 targeted tests passed.
