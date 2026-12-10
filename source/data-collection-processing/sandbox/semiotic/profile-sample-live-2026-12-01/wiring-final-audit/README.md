# v1.1 inventory and parser retest

Replayed the exact same 801 committed observation IDs from the initial and retry draws. No fresh collection, registry writes, worker deployment, or Athena publication. The PDF replay sampled up to two text and table pages except when a reviewed template supplied a page selection. Limited coverage is explicit.

| Check | Before | After |
| --- | ---: | ---: |
| Analytical or intake outputs | 428 | 665 |
| Outputs with a profile-specific value | 49 | 595 |
| Outputs matching the source ISIC fallback | 428 | 665 |
| Outputs with verified typed ISIC provenance | 0 | 665 |
| Sources with 20 outputs | 19 | 25 |

A profile-specific value can be structural. It does not certify all other fields or model accuracy. The ISIC retest checked source-scope selection and provenance. Separate unit tests cover document, native-field, actor-registry, and emergency-policy evidence.

## Selected real-source improvements

| Source | Outputs before | Outputs after | Routes executed |
| --- | ---: | ---: | --- |
| people_rss | 0 | 19 | ME-01@1.1.0 |
| europe_pmc_fulltext | 20 | 20 | ME-03@1.1.0 |
| openalex_scholarly_graph | 0 | 20 | ME-04@1.1.0 |
| sec_companyfacts | 20 | 20 | ME-06@1.1.0 |
| edinet_filings | 0 | 20 | ME-07@1.1.0 |
| uk_mhra | 0 | 19 | ME-16@1.1.0 |
| caiso_prices | 0 | 20 | ME-20@1.1.0 |
| nist_robotics_methods | 0 | 19 | ME-09@1.1.0 |
| nist_robotics_documents | 0 | 17 | ME-09@1.1.0 |
| fred_alfred_series_and_vintages | 0 | 20 | ME-12@1.1.0 |
| usgs_earthquakes | 0 | 20 | ME-18@1.1.0 |
| taiwan_twse_mops_issuer_and_revenue_archives | 20 | 20 | ME-12@1.1.0, ME-25@1.1.0 |
| taiwan_customs_trade_statistics | 20 | 20 | ME-15@1.1.0 |
| market_source_238 | 0 | 8 | ME-24@1.1.0 |

## Remaining gaps

The sample still includes missing or unattested originals, unsupported variants, and documents that exceeded the replay budget. Finlight discovery responses are not admitted as full articles, and ERA5 API receipts are not treated as native grids. SAS XPORT is header intake only. The available frozen dataset still has 801 of the originally requested 1,080 records and does not add a second ME-03 source.

See the [source-by-source comparison](comparison-by-source.csv), [machine-readable totals](comparison.json), and [observation outputs](observations.jsonl).
