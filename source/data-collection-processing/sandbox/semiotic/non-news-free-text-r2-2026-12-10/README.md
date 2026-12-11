# Free-text mention calibration and archived cutoff recovery

m7i processed 199 windows from 32 non-news originals across 4 sources. One distinct passage per original was assistant-reviewed before inference, covering 57 exact typed occurrences. No record, exact original hash, event key or exact scored text was reused from the previous free-text pilot.

## Entity extraction
- Fresh V1 matched 17/57 with 68 extras (F1 0.239).
- Fresh V2 matched 16/57 with 49 extras and 41 misses (F1 0.262).
- The previous review panel was used for calibration. V2 matched 85/89 with 16 extras there (F1 0.895). Treat that as a replay, not fresh accuracy.
- V2 adds archive-local country vocabulary, source-specific acronym anchors, context-shaped places and citations, and generic-reference / overlap checks. Evidence keeps exact original text offsets.

## Timestamp recovery and independent UUID check
- Recovered 22/22 earlier cutoffs and 32/32 new cutoffs. The clock marks when the exact archived original was known to the pipeline. It is neither event time nor assumed publication time.
- Previous 4 source-backed identity controls after recovery: {'identifier_not_verified': 3, 'no_registry_row': 1}. Fresh 7 controls: {'identifier_not_verified': 7}.
- Independent name-only live outcomes: {'previous_pilot': {'unscorable': 4}, 'fresh_holdout': {'unscorable': 7}}. Missing, unverified or out-of-time registry evidence is not a link and is not counted as a wrong link.
- Passed 7 timestamp integrity fixtures and 14 UUID decision fixtures. RDS queries ran directly over TLS from m7i with the dedicated read-only reader. No registry or Athena writes.

[Span audit](span-audit.csv) · [Timestamp receipts and clock audit](timestamps.csv) · [UUID audit](uuid-audit.csv) · [All mentions](mention-output.csv)
