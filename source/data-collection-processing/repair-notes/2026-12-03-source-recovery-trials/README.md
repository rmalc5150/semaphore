# EDINET and EPO OPS historical recovery trials

The changes were installed on C7 in the two isolated historical workspaces under their normal runtime locks. There was no instance or service restart, no daily or metadata change, and no change to provider quotas or to the 12-hour lifecycle. All 21 collection workers were active at the post-install check. The affected offline suites passed 68 tests.

## EDINET

The three selected failed dates each advanced by six inventory entries from the existing cursor. The committed batches verified offsets 51 → 57 (22 February 2017), 70 → 76 (7 June 2017), and 39 → 45 (19 November 2021), for 18 new inventory records. Two later filings in those new records contained six archived original formats. Neither a provider message nor an inventory-only record was counted as a recovered original.

Each of the three originally stalled filing IDs returned three structured provider `404` responses inside HTTP `200`. Nine per-format repair receipts were directly verified against the archived responses and recorded checksums. The three windows are still partial. The trial demonstrates checkpoint progress past missing originals, not an improved full-window closure rate. It does not repeat a targeted priority override once a window has advanced.

## EPO OPS

The one-time EPO canary was installed and verified dormant during cooldown. It can first run on the normal historical invocation after 18:00:52 UTC on December 3, and expires at 23:20 UTC. It uses the usual source lease and quota. The sequence starts with an archived successful legal reference, then probes up to seven references from exact stalled cursors. It can spend up to two additional requests to verify a bibliographic identity where OPS reports no legal data. It archives the provider's XML fault category and response evidence, without bulk requeueing or marking any historical window complete.

There is no live EPO result yet. The canary will write its exact result under the historical route's `executions/epo-legal-404-canary-receipt.json` key when it runs. The C7 smoke test confirmed that the existing worker can load the canary when eligible and that it does not run early.
