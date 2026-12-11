# Entity-depth and two-tier ISIC sandbox pilot

Ran on m7i i-0bc32e0dd5683f801 with 372 unseen verification observations and no news. None were used in the earlier scored pilots. Source bytes match the archived SHA-256 and accepted committed receipt.

## Holdout results

- Native entity type, normalized-name and available role controls matched 401/401 against 96/401 on the previous extractor. The new rules missed 0 controls and added 0 unexpected names within scored roles.
- The four focused source routes matched 299/299 native controls. The old 300-record holdout, now used only as a regression set, matched 56/56 against 33/56 with the corrected WTO type rubric.
- Native controls do not measure unlabelled text mentions or end-to-end UUID resolution.
- FDA matching binds the full record hash inside the API result array. FEI is stored as related establishment evidence, not a legal-entity UUID.
- WTO matching binds the native notice ID and the notifying-member field. A country is a place, the EU is an intergovernmental organization, and jurisdictions merely mentioned in the prose are not promoted to notifier.
- SEC filing subjects and filing parties remain distinct in the extraction. The independent index verifies party presence only for selected proxy and merger forms, not the individual filing role.

## ISIC layers

- Verified primary is null for 372/372 fresh records. There are 3 separate source-review examples on prior development originals. They are not part of the new score.
- Associated is an array with evidence and scope per entry. 129 fresh records have at least one association and 0 have several.
- The source grouping stays separate and is never promoted to a verified company industry.

SQLite integrity and foreign keys passed. Only a sandbox ledger was written. No production RDS or Athena writes.
