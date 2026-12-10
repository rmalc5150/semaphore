# Original-evidence replay on the semiotic EC2 worker

The sandbox ran on `i-0bc32e0dd5683f801` (`m7i.xlarge`) in `~/semiotic-run/v11-replay-2026-12-02/data-collection-processing`. It reused the December 1 sample of 801 committed observation IDs. First it reproduced the controller baseline, then it replayed the same sample with the staged originals and verified the later parser changes on targeted subsets of the same IDs. No Athena or RDS records were changed. Native extraction and provenance were tested. Multilingual and LLM enrichment were not enabled in this replay.

## What had gone wrong

The [original diagnosis](summary.json) covers the 136 baseline failures. Every one of the 80 distinct linked S3 objects was readable at the byte level. Whether it was the *right* evidence was a different question.

| Initial disposition | Observations | What the worker found |
| --- | ---: | --- |
| Original exceeded the 8 MiB worker cap | 70 | Archive had the bytes. The worker needed a larger but bounded size limit, appropriate readers and exact record matches. |
| No substantive original linked | 47 | 20 Finlight discovery records, 20 ERA5 request receipts and 7 IFR images. The files could be opened but were not the claimed articles, grids or reports. |
| Other format, coverage or identity failures | 19 | Included missing reader routes, a methods PDF in place of a dataset, catalogue records with incorrect bindings and an ambiguous filing package. |

The worker staged 48 checksum-matched originals (about 684 MiB). The fixes cover exact worksheet and generator binding for EIA, HKEX announcement workbooks and bounded PDF reading, selected NIST/MHRA/EDINET PDFs, Hacker News and publisher-specific article HTML, native Trade Screening JSON and MLPerf repository tree provenance. BIS SDMX headers and CORDIS ZIP manifests qualify as intake only. A long HKEX PDF passed a bounded text and table replay and still reports partial page coverage. ILOSTAT's gzip-compressed RDS decoded to one table with 91,692 rows and nine columns. Its committed ID refers to the dataset, so the output is intake only and no sample statistic was selected. A Git blob mismatch or ambiguous attachment never qualifies on file availability alone.

## Recovery results and readout

| Outcome | Baseline | Worker replay |
| --- | ---: | ---: |
| Partial analytical metadata | 589 | 643 |
| Intake only | 76 | 104 |
| Total with output | 665 | 747 |
| Still blocked or not run | 136 | 54 |

The worker regained 82 observations without losing any prior outputs. The replay reached 20 outputs for 32 sources. The frozen cohort had 801 observations rather than the 1,080 sampling target, and this is not a full field-level review. All 747 outputs passed the mapped-source ISIC and typed ISIC provenance checks.

See the [verified cohort comparison](worker-comparison.json) and [per-source results](worker-comparison-by-source.csv). `processed_partial` means that some analytical fields were assigned with evidence. `intake_only` means that the dataset or catalogue could be identified without making document- or row-level claims. Neither implies full field accuracy. [Worker output rows](worker-results/worker-recovery/observations.jsonl) contain the evidence and assignment records for the full recovery pass. The [targeted replay](worker-results/worker-final-targeted/observations.jsonl), [long PDF replay](worker-results/worker-long-pdf/observations.jsonl) and [ILOSTAT RDS replay](worker-results/worker-ilostat-final/observations.jsonl) update individual IDs from that pass.

## Reacquire or use separate corroboration

| Cases | Route |
| --- | --- |
| Finlight and one Stack Exchange record | Treat feed excerpts as discovery. Capture the named publisher article or the exact public post body. If it cannot be retrieved, record the gap and attach any corroborating publication as separate evidence with its own source and dates. The pilot verified a [CNFIN publisher page](https://www.cnfin.com/yw-lb/detail/20261023/4485362_1.html) as an alternate candidate and a [Shenzhen Exchange issuer filing](https://disc.static.szse.cn/download/disc/disk03/finalpage/2026-10-23/1f2f6aae-dd30-463b-8ce8-d77bb31b7963.PDF) about the same event. Neither was substituted into the frozen cohort. [Download receipt](alternative-source-probes/receipt.json) |
| ERA5-Land | Reacquire the native grid for the same variables, times and area. Verify file identity before sending GRIB or NetCDF to a grid reader. A retrieval receipt is not a grid. [Copernicus official download](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-land?tab=download) |
| IFR World Robotics | Retrieve the matching full report or complete IFR press release. Check the year and release identity before admission. A different publication on the same topic can corroborate a claim without replacing the original report. [IFR publisher archive](https://ifr.org/ifr-press-releases) |
| Eurostat Comext | Retain the methods PDF as methodology evidence. Obtain the native data separately with the same dataset dimensions and vintage where available. [Official Comext SDMX route](https://ec.europa.eu/eurostat/web/user-guides/data-browser/api-data-access/api-getting-started/comext-database) |
| NIST, MLPerf and OpenDART | Bind the original NIST document or dataset package for each record. Retrieve MLPerf logs at the pinned commit and check their Git blob hashes before enrichment. For OpenDART, bind the exact receipt to the primary filing and its exhibits instead of selecting one of multiple PDFs. |

The [original case ledger](cases.json) distinguishes archive access, original-evidence availability and record-level binding. A file not linked in this archive was not presumed unavailable from its publisher.
