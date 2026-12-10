# December 1 collection alert repairs

## SAM.gov

The reported `sam_daily_request_budget` was the local conservative 10-request limit, not an API denial. The existing collector defers the source after the limit. The deployed watchdog now treats both SAM admission limits as expected waits and keeps API errors and stalled progress visible. The regular 13:05 UTC check removed the budget incident. No request limit or source credential changed.

Two successful runs on December 1 completed the November 22 and 28 scheduler scopes with 6,803 and 3,864 records. S3 batch verification passed for both. These are overlapping provider-lookback scopes, not a count of unique new notices or a claim that both windows are Athena-verified.

## ChiCTR

The September 21 reconciliation was deferred behind a September 22 forward scan. A live year-wide listing changed from 21,922 to 21,923 entries during the retained failure. That invalidated the saved offset. The scheduler now alternates pending ChiCTR dates and forward work within the existing budget. It never clears a pending date merely because it was attempted in that invocation.

The exact September 21 replay refreshed the old cursor and saved two verified listing pages on December 1. Neither page contained a trial registered on September 21, so the window remains partial. The live 2026 listing had 2,211 pages at replay. The collector still requires consistent pagination and does not assert coverage from an empty bounded run. Later Decodo rate limiting, if still active after the replay, is a separate issue from the initial listing drift.

## Finlight

The November 27 reconciliation for the Chinese-language semiconductor scope failed after three pages on a moving whole-day offset. [Finlight v2 documents ISO timestamps in the from/to filters](https://docs.finlight.me/en/v2/rest-endpoints). The normal retry now uses bounded six-hour segments for the specific failed Finlight daily scope, with the same task ID and unchanged per-run and daily caps. It retains the old runs, verifies ordered article identity and publication timestamps on resume, requires an explicit empty page for each segment, and excludes overlapping boundary records before testing uniqueness. The full date is queued for publication only when all configured scopes have completed.

The deployed changes passed 142 targeted tests. No paused sources were resumed.


## Final replay and monitoring evidence

- The saved Finlight failure contained 51 distinct links, two of which repeated links from previously committed pages. The segmented retry exhausted all four slices and saved **349 records** in the affected scope. All eight November 27 scopes were checked, and 16 underlying batches passed checksum and count verification. The news collector exited successfully with code 0.
- The window was queued for Athena publication. There is no matching verified publication receipt yet. The normal news publisher is held by the existing historical-only worker policy.
- Monitoring now checks the news window's queue entry, completed scope manifests and current checkpoints before recognizing collection recovery. SAM's 13:05 UTC watchdog check was live. Read-only evaluation of the fresh 13:17 UTC S3 overview found none of the old news or SAM incidents active, without sending notifications.
- The fresh health report explicitly shows ChiCTR's September 21 date still pending at its bounded page limit. Its scheduler alternates pending and forward work. A stable date-scoped route or original registry export is needed if the year-wide listing continues invalidating cursors.
