# EODHD historical OHLC repair — December 7, 2026

## Owner decision and final verification

The owner approved skipping the 33 contradictory price dates for `2325.TW`,
`ABB.MC`, and `DD.MX`. The exact dates and listing IDs are recorded as reviewed
price exclusions. All three scopes were removed from the OHLC retry ledger, so
the former December 14 retry no longer applies. The original responses and
failure manifests are retained. No provider support request is needed.

The final Athena readback confirmed **619 price rows and no excluded dates**.
The publication also verified **four dividend records**. Splits were queried
independently and the provider returned none for the three windows. Coverage
explicitly lists the reviewed missing prices. The 14:14 UTC health evaluation
cleared the OHLC alert without suppressing other market-coverage issues. The
saved scheduled snapshot at the time still predated this follow-up. All 107
targeted regression tests passed.

[Exact policy](../../config/market-reviewed-price-exclusions.json) · [Athena check](athena-check-reviewed-dates.sql) · [Athena readback](athena-readback-reviewed-dates.json) · [Health evidence](monitor-reviewed-dates.json)

## Initial recovery before review

`optima-market-collection.service` was running successfully. Its alert came
from three historical EODHD windows, each January 1, 2017 to January 1, 2018
exclusive. All three exact API replays returned byte-for-byte the same responses
as the archived failure evidence. These are source-quality gaps, not known
non-trading periods or a fault in the market service.

| Provider ticker | Bars returned | Prices verified in Athena | Dates withheld |
| --- | ---: | ---: | ---: |
| `2325.TW` | 269 | 268 | 1 |
| `ABB.MC` | 254 | 251 | 3 |
| `DD.MX` | 129 | 100 | 29 |
| Total | 652 | 619 | 33 |

The normal market publisher created three verified receipts. A separate Athena
query (`071b3b3a-8e2d-4783-baed-6e790a0d8677`) verified counts, unique dates, zero
invalid OHLC bars, zero quarantined dates included, and the explicit partial
coverage note in each partition. Use `optima_market_research.market_prices_windows`
and `optima_market_research.market_coverage_windows`. The valid-only recovery
used the original checksummed provider response. It did not add dividends or
splits, mark a full window complete, or treat these data as historical vintages.
The corrected full replay can use the same publication slot, avoiding duplicate
partitions. [Exact Athena check](athena-check.sql) · [Readback](athena-readback.json)

The gap ledger keeps the complete list of rejected dates and original failure
manifests. The affected scopes are eligible again on December 14 UTC under the
existing historical cadence and quota, without holding the entire listing or
claiming coverage. Recovery requires valid bars for the withheld dates, not a
response that silently omits them. The watchdog now reports the remaining data
quality issue under coverage with the affected symbols, not as a service
repair. The 14:04 UTC health report had no inspection errors and showed the
market service successful. [Health evidence](monitor-after.json)

The two historical collector modules were installed in the isolated C7 market
workspace under its normal runtime lock. The watchdog deployment changed only
the OHLC issue category and suggested action. No services were restarted and
no schedules, quota limits, or IAM settings changed.
All 104 targeted regression tests passed.

EODHD documents `adjusted_close` as a separate adjustment series, so it was
not substituted for the reported raw close. The earlier support draft is
retained as historical evidence only. [EODHD methodology](https://eodhd.com/help/methodology)
