# v1.1 sampling audit — 2026-12-01 UTC

Requested acceptance population is 27 profile families × 2 distinct catalogue sources × 20 distinct observations per source = 1,080 observations. The code under test is the v1.1 sandbox runner. Source assignments in the catalogue still use v1.0.0 names, and only the family is carried across for this test. No routing assignment or runtime code was changed.

The AWS session reported it had expired, so no new production rows or archived originals were fetched. The local audit validates retained inputs only. The fixed seed hashes the catalogue ID and native dataset plus record identifier after deduplication. It selects a reproducible random ordering from the retained pool. It does not claim to sample all committed history. Missing originals stay in the audit and are not replaced by headlines, abstracts, fixtures or generated evidence.

| Check | Observed result |
| --- | --- |
| Source coverage | 53 named candidates for 54 requested slots. ME-03 has only Europe PMC full text. The second source slot is explicitly unassigned. |
| Local retained sample | 55 selected distinct observations. 9 reached the runner. Eight parsed partially and one Climate TRACE response was blocked because the payload did not match the expected geospatial feature shape. |
| Archived evidence access | 46 selected cases were not run. Their original was not locally available, ambiguously bound, above the byte budget, not an attested full original, or a target document rather than the discovery record for that profile. See the observation journal. |
| Source ISIC fallback | 8/8 emitted the configured inventory section at source scope, no division. This run injects the mapping from the edited inventory so it does not confuse the source fallback with the runner's generic K default. |
| Typed ISIC provenance | 0/8 emitted the contract's new typed evidence array. The code still emits legacy evidence references. All nine executed rows passed integrity and reference checks. |
| Accuracy scope | This is a structural and source-fallback audit, not accuracy validation for every per-profile field or model-generated label. No source yet supplied 20 runnable examples locally. |
| Writes | Only local sandbox files. No writes to Athena, S3, or the entity registry. |

- [Local source coverage](sources.csv)
- [Candidates for the authenticated run](next-live-candidates.csv), ranked to favor at least 20 previously observed Athena rows and saved raw-evidence links
- [Observation journal](observations.jsonl)
- [Totals and checks](summary.json)

For the next run, authenticate to AWS, verify each source cohort from the current committed job ledger, and stage the chosen originals by checksum. Use a defined committed population and the fixed seeded ranking within each source, keeping observed shortfalls and admission failures explicit. Supply the resulting handoff(s) and original archive(s) with the audit options. Resolve ME-03 with a second verified full-text XML feed before counting it. ME-23 and ME-27 candidates do not currently have verified archive examples in the inventory, so their 20-per-source quotas remain unproven even after authentication.
