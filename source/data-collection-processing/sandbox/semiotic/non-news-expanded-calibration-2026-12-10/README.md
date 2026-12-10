# Expanded non-news metadata and evidence-graph test

The m7i worker i-0bc32e0dd5683f801 processed **3000 admitted originals** across **62 distinct sources** and **18 metadata profiles**. The 300-record holdout spans 58 sources. No previously scored record or explicit event group from the smaller pilot entered the holdout.

The candidate frame contained 3774 records. 3618 passed admission and deduplication. 150 were skipped for original binding or admissibility and are not counted as processed.

| Round | Records | Purpose controls matched | Entity role/name control F1 | Object or actor ISIC candidates |
| --- | ---: | ---: | ---: | ---: |
| round1 | 900 | 43/100 | 0.0 | 0 |
| round2 | 900 | 104/112 | 0.8274 | 25 |
| round3 | 900 | 116/116 | 0.8251 | 29 |
| verify | 300 | 23/23 | 0.7416 | 1 |

On the same untouched holdout, the source-only baseline matched 16/23 publication-purpose controls. The frozen calibration matched 23/23. These are agreement tests against explicit native record or disclosure fields, not a human-reviewed semantic accuracy benchmark.

The holdout entity control matched 33 of 56 annotated native role/name references. These controls do not measure full mention-span extraction or canonical UUID resolution.

The calibrated holdout retained 299/300 source-scope ISIC fallbacks. A fallback is a grouping label, not an evidence-backed activity classification. No production gate was passed on the strength of these controls alone.

The sandbox ledger contains 1233 evidence-linked edges, including 88 source-reported award connections. No available-at field supported a point-in-time award connection in this test. The synthetic non-news appointment check passed, but this cohort did not verify cross-source event-model lift.

## Files

- observation-tags.csv contains the flat tag readout and exact original references for all 3,000 rows.
- source-coverage.csv reports source-specific holdout denominators and evidence-edge counts.
- review-sample.csv contains all 300 verification records and a blank review-decision field.
- graph-edges.csv and graph-evidence.jsonl.gz provide the typed graph and locations in its originals.
- pilot-ledger.sqlite3 contains the replayable sandbox observations, assertions, graph and evidence tables.
- original-admission.csv distinguishes admitted, blocked and skipped frame records.
- test-summary.json contains all metrics, versions, and holdout baseline comparison.

All extraction, fitting, scoring, graph construction and integrity checks ran on m7i. The controller only relayed inputs and outputs. Nothing was written to production RDS or Athena.
