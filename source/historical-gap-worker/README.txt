OPTIMA OWNER-CONTROLLED HISTORICAL GAP WORKER
27 November 2026 UTC

Start with gap-review.tsv. Each row identifies the source, exact period, audit
reason and the existing historical collection method. Periods are start-inclusive
and end-exclusive. Sources you paused or shelved are not in the queue.

recorded_gap_recheck comes from attempted collection scopes in the November 26
gap audit. Check the current checkpoint before recapturing an old failure.
coverage_check comes from the edge of verified publication-date evidence.
Verify the publisher's calendar and archive before assuming a release is missing.
Annual, monthly or irregular publication does not mean there is a daily gap.
Dates marked Unverified are not evidence of missing coverage.

From /home/ec2-user/data-collection-processing:

  .venv-athena/bin/python -B -m constellation.owner_gap_worker list --category recorded_gap_recheck --limit 10
  .venv-athena/bin/python -B -m constellation.owner_gap_worker list --source 069
  .venv-athena/bin/python -B -m constellation.owner_gap_worker show JOB_ID

You can use the existing approved provider tools, the official publisher archive,
or a licensed manual export. Once you have the original, queue it with:

  .venv-athena/bin/python -B -m constellation.owner_gap_worker submit \
    --job JOB_ID --file /absolute/path/to/original \
    --source-url https://provider.example/official-public-reference \
    --start YYYY-MM-DD --end-exclusive YYYY-MM-DD \
    --note "How this original was obtained and which period it covers"

Use --publication-date YYYY-MM-DD only when the publisher supplies that date.
The declared interval describes the records being recovered. A revised archive
may have a later publication date. Use a public citation without access tokens.
Files bigger than a single S3 PUT should go through the existing bulk archive
intake, with the job ID noted so the receipt can be reconciled.

The timer polls every five minutes on the existing controller. Without a
submission it makes no AWS calls. It hashes the original, archives it in a
separate raw staging prefix, and writes a local and S3 receipt. This verifies the
bytes, not completeness of the date interval. Keep the gap open until the native
records, date coverage, and expected totals are reconciled. It does not publish
metadata or change existing collection checkpoints.

To pause without discarding handoffs:
  touch /home/ec2-user/historical-gap-worker/PAUSED
To resume:
  rm /home/ec2-user/historical-gap-worker/PAUSED

Durable local receipts are in receipts/. A failed handoff remains in inbox/ so
the original can be reviewed. The worker does not buy access or bypass quotas.
