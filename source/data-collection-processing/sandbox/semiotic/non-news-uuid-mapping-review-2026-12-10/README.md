# External identity and UUID mapping review

Read-only review on m7i `i-0bc32e0dd5683f801`. Checked 11 source occurrences against their exact committed originals and separate public authority records. They represent 10 distinct identifiers.

- Verified 7 unambiguous existing UUID bindings in the sandbox overlay. Repeated candidate rows on the same UUID count once. No registry status or lifecycle was changed.
- Ascendis Pharma and Canon have valid SEC issuer identifiers. Each also has a same-name organization row created from a different exchange listing. Both issuer UUIDs and the listing evidence are in the review file. Hold cross-source canonical decisions until the listing is treated as a listing and references are reconciled.
- SAM.gov corroborates the Sanofi Pasteur UEI. An exact UEI and scoped legal-name search did not produce a UUID. Do not assign the parent company or invent a UUID in the test.
- The exact-identifier readback returned a sandbox UUID for 8/11 reviewed mentions at the new review cutoff and 0 at their old archive cutoffs. These are known-control readbacks, not a live UUID precision estimate.
- The new verification timestamps are not backdated. Historical records can be labelled for retrospective error measurement, but the new overlay is not eligible for point-in-time graph features before this review.

## Recommended next sandbox test

1. Freeze the calibrated worker, source profiles, exact-original reader, clock policy and the verified-identity snapshot. Confirm available originals and keep any unavailable records in the owner queue. No editorial news in this run.
2. Sample about 1,200 new observations from 40–60 eligible sources on m7i, contingent on inventory coverage. Keep 600 for development, 300 for a calibration check and 300 as a blind holdout. Separate source document, event and near-duplicate groups. Report actual coverage by source and format. Include underperforming procurement routes and documents with no in-scope mention.
3. Target at least 200 fully annotated passages in the holdout and an independent panel of 100 UUID controls, including positives and abstentions. Compare native-purpose and ISIC fields separately, and preserve verified and associated ISIC labels as different fields. Score exact typed mention precision, recall and F1 per route. Score UUID precision, coverage and wrong-link rate on supplied mentions before the end-to-end replay.
4. Add a small prospectively observed UUID lane using originals acquired after the frozen review cutoff. Historical UUID testing keeps its original cutoff. Use both to tell identity coverage apart from extraction and linking quality.
5. Expand the batch only after reviewing procurement misses and the registry exclusions. Run whole-batch timing and memory on m7i. Review the sandbox outputs before any registry promotion or Athena publication.

[Decisions](mapping-decisions.csv) · [Sandbox bindings](verified-mapping-overlay.json) · [Timed lookup audit](control-readback.csv)
