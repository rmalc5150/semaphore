# December 5 ChiCTR gateway throttling

The December 5 throttled request was Decodo's gateway response while requesting
registry listing page 2 for the September 22 collection window. Its prior
manifest had one committed page. The September 21 reconciliation had a separate
retained December 4 429 at listing page 3.

The gateway wrapper now keeps the parsed Retry-After value without logging the
provider body or credentials. ChiCTR's listing can retry the exact request once
per window attempt after a 45–60 second cooldown, using the existing HTTP
admission limit. A longer hint or another 429 leaves the checkpoint partial and
records a retry time (at least 15 minutes, longer if Decodo specifies it). The
same date is not retried before that timestamp. The usual page cap, shared locks
and daily schedule are unchanged. [Decodo's 429 guidance](https://decodo.com/faq/error-codes/error-429)

Verification uses the current terminal manifest, shared checkpoint head,
immutable page receipt, and checksum-verified raw listing HTML. Successful
listing pages may still contain no records from the requested September window.
The replay does not mark the date complete until normal pagination and coverage
checks pass.

## Live verification

- The September 21 and 22 replays each saved two checksum-verified listing
  pages and left the next cursor at page 3. Neither replay received a 429.
  Both windows remain `partial` with `page_limit` because those pages contained
  no trial records registered in the requested date ranges. See
  [verified scopes](verified-scopes.json).
- The refreshed health report at 10:12:48 UTC evaluated with no active ChiCTR
  429. The saved scheduled watchdog snapshot was still from 10:05:39 UTC and
  preceded the replays. See [monitor evidence](monitor-after.json).
- All 86 tests passed across the gateway, regulatory collector, collection
  operations, and health repair suites.
