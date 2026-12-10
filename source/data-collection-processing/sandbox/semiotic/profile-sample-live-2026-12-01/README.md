# v1.1 metadata assignment sample — 2026-12-01 UTC

Target was **54 distinct sources and 1,080 observations**. The primary-profile plan names 53 sources because ME-03 has only one assigned source. The sample selected **801** committed observations. Of these, **428** produced partial analytical or intake metadata. **38** sources supplied 20 selected observations, and **19** produced 20 outputs. This does not qualify v1.1 for production.

| Metric | Count |
| --- | ---: |
| Selected observations with any checksum-verified artifact staged | 730 |
| Partial analytical observations | 380 |
| Intake-only observations | 48 |
| Blocked or failed at v1.1 | 162 |
| Not run because the original was absent, ambiguous, not attested, or over budget | 211 |
| Sources / profiles with any output | 24 / 18 |

## What the test checked

- **Source fallback selection:** 428/428 outputs matched the configured inventory section at source scope, with no fabricated division. The sandbox audit supplied the source mapping explicitly. This did not test whether the runner loads the inventory itself, or judge object/actor classification.
- **Typed ISIC provenance:** 0/428 outputs contained the new typed evidence field. The legacy locator references resolved, but the missing field fails the new contract.
- **Profile-specific coverage:** 49/428 outputs populated at least one field declared as specific to their profile. This is a fill check, not a claim about accuracy. The batch did not run generative models or adjudicate claims, language and table fields against a gold set.
- **Selection:** The fixed seed orders candidate jobs and distinct dataset/provider record IDs. The current frame was bounded to at most 120 recent published receipts per source and at most 36 verified job reads. Eight sources used a bounded index candidate frame after the recent query timed out. This is seeded sampling from those frames, not a uniform sample of all historical records. Each selected observation retained its original commitment and archive linkage. No missing records were replaced with synthetic fixtures. No publication or registry writes were made.

- **Parser limits:** The production-independent sandbox workbook, PDF, and archive budgets apply.

## Profile coverage

| Runner profile | Sources in plan | Selected | Parsed or intake | Blocked / not run |
| --- | --- | ---: | ---: | ---: |
| ME-01 Full news article | finlight / people\_rss | 40 | 0 | 40 |
| ME-02 Press release or public announcement | international\_federation\_of\_robotics\_world\_robotics / hkex\_news | 40 | 15 | 25 |
| ME-03 Scholarly full-text XML | europe\_pmc\_fulltext / no second assigned source | 20 | 20 | 0 |
| ME-04 Scholarly discovery to full text | openalex\_scholarly\_graph / crossref\_proceedings | 40 | 20 | 20 |
| ME-05 Original SEC submission | sec\_edgar / market\_source\_250 | 20 | 20 | 0 |
| ME-06 XBRL statements and facts | sec\_companyfacts / edinet\_filings | 40 | 20 | 20 |
| ME-07 Issuer or ownership disclosure package | south\_korea\_fss\_opendart / cninfo\_mainland\_china\_company\_disclosures | 40 | 33 | 7 |
| ME-08 Official PDF document or report | iea\_pvps\_solar\_deployment\_reports / japan\_pmda | 40 | 1 | 39 |
| ME-09 Official HTML document | nist\_robotics\_methods / nist\_robotics\_documents | 40 | 0 | 40 |
| ME-10 Clinical, regulatory, or legal record | wto\_quantitative\_restrictions\_api / wto\_eping\_sps\_tbt\_notifications | 40 | 40 | 0 |
| ME-11 Procurement and awards | ted\_notices / usa\_spending | 40 | 40 | 0 |
| ME-12 Time series and statistical API | fred\_alfred\_series\_and\_vintages / imf\_portwatch\_shipping\_activity | 40 | 20 | 20 |
| ME-13 SDMX datasets | eurostat\_comext\_goods\_trade / bis\_sdmx\_api | 17 | 11 | 6 |
| ME-14 Native API or structured records | nih\_reporter / zenodo\_research\_artifacts\_and\_usage | 40 | 40 | 0 |
| ME-15 Delimited dataset | trade\_screening / taiwan\_customs\_trade\_statistics | 40 | 20 | 20 |
| ME-16 Workbook or native tabular report | eia\_battery\_generators / uk\_mhra | 40 | 0 | 40 |
| ME-17 Bulk release package | brazil\_senatran\_vehicle\_fleet / european\_commission\_cordis | 12 | 8 | 4 |
| ME-18 Geospatial feature or grid | usgs\_earthquakes / copernicus\_era5\_era5\_land | 40 | 0 | 40 |
| ME-19 Catalogue or repository index | mlperf\_results / cms\_payments\_catalog | 40 | 20 | 20 |
| ME-20 Market, trade, shipping, or holdings data | caiso\_prices / eodhd\_market | 40 | 20 | 20 |
| ME-21 Patent publication or prosecution record | google\_patents\_bigquery / epo\_ops\_patent\_legal\_events | 40 | 40 | 0 |
| ME-22 Social post, comment, or discussion | market\_source\_169 / market\_source\_167 | 3 | 0 | 3 |
| ME-23 Advertising and creative evidence | meta\_ad\_library\_api / tiktok\_commercial\_content\_api | 0 | 0 | 0 |
| ME-24 Survey and specialty data format | ilostat\_labor\_statistics / market\_source\_238 | 9 | 0 | 9 |
| ME-25 Entity registry and organization directory | taiwan\_twse\_mops\_issuer\_and\_revenue\_archives / eodhd | 40 | 40 | 0 |
| ME-26 Web or network capture | market\_source\_172 / market\_source\_160 | 0 | 0 | 0 |
| ME-27 Mixed data and publication release | iea\_global\_ev\_data\_explorer\_and\_outlook / market\_source\_211 | 0 | 0 | 0 |

The machine-readable [source coverage](coverage-by-source.csv) records shortfalls and collection reasons. The [summary](combined-summary.json) has the field checks. Full observation journals are in the [initial audit](audit/observations.jsonl) and the [retry audit](retry/audit/observations.jsonl).
