# Issuer annual-filing archive pass

Run date 2026-12-10 UTC. The input is the frozen 2,795-company remainder of the EODHD registration and industry review. It excludes 96 candidates staged by the preceding bulk and CPU pass. All issuer matching, document parsing, activity evidence selection and ISIC staging ran on `i-0bc32e0dd5683f801`. The controller queried existing AWS tables and relayed checksum-verified S3 objects to the worker. No new publisher originals were downloaded and no RDS rows were written. After the full OpenDART scan timed out, a targeted discovery retry requested regulator identifiers only, separate from the archived evidence.

## Readouts

| File | Contents |
| --- | --- |
| `issuer-summary.csv` | One row per frozen company UUID, including the outcome and reason. |
| `staged-isic-candidates.csv` | Evidence-backed candidates for review with the original locator, scope, dates, and ISIC Rev. 5 code. |
| `staged-isic-candidates.jsonl` | Same candidates with all selected passages, original references and extracted segment rows. |
| `archive-original-gaps.csv` | Original missing and unreadable filing outcomes, with an explicit archive repair disposition. |
| `annual-filing-evidence.jsonl` | Filing-level outcomes, numbered activity passages, locators and native segment rows where extracted. Includes held records. |
| `issuer-identifier-matches.csv` | Issuer UUID to native filing identifier and identity basis, including held links. |
| `source-archive-coverage.csv` | Route counts and completed source checks. Filing counts are not company counts. |
| `opendart-exact-archive.csv` | Exact OpenDART filing IDs from the verified identity routes, with native and repair-receipt lookup results. |
| `cvm-issuer-matches.csv` | Exact legal-name and Brazil listing matches from the two archived CVM DFP packages. These statements do not establish principal business activity on their own. |
| `run-summary.json` | Counts, worker identity and write scope. |
| `query-audit.json` and `metadata-query-audit.json` | Athena read receipts and covered searches. |

`original_missing` means an annual-filing index or snapshot was found but no verified archive original was resolved, or the exact archived key returned a confirmed not-found response. It does not mean the publisher no longer has the filing. `original_unreadable` means an original reference existed but its bytes could not be read or validated, or the parser could not extract enough original text. `activity_still_unclear` also covers historical-only and multi-activity cases where a current primary industry is not supported. `issuer_identity_needs_review` is distinct from a missing or unreadable document, and `annual_filing_not_found` is distinct from `issuer_id_unresolved`.

Within each source and verified issuer route, the worker selects the latest indexed annual report for which it can resolve an archived original reference. It does not quietly substitute a later filing date, conflate consolidated and separate-entity activities or infer a primary industry from the exchange venue. More recent index-only filings stay visible as gaps. It preserves `null` for unrecorded publication dates and keeps a report year separate. Segment tables are carried through as native rows and evidence, not silently treated as a normalized share of revenue or assumed to determine primary ISIC. The archived prior-pilot receipts can have a report year without an exact filing date.

The controller and worker modules live in the project root. Do not route this pass to t3. The candidate files above are review-stage artifacts only.


## Replaying this pass

Run `issuer_annual_archive_controller.py` from the project root. `prepare` freezes the routed issuer list on the worker. `query` submits or resumes the source-scoped Athena reads. `collect` is a nonblocking query receipt refresh. `plan` merges query results, exact matching archive captures, and their source receipts on m7i. `originals` transfers only the selected original bytes after S3 checks. `evaluate` parses and stages candidates on m7i. The optional `cvm` step reads the two known DFP packages for identity purposes. The optional `dart-bridge` step requests only named-regulator index metadata and resolves exact receipt IDs in S3. Its archive report is scoped to the corporate IDs corroborated by the provider's listing registry. Report rules in `segment-review-rules.json` apply only to an exact prior-capture checksum and only after the stated PDF lines match the original.
