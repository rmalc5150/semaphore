# Three-round central-activity calibration

## Development 50 articles

| Policy | Grounded ISIC primary | Supported secondary | Source fallback | Typed entity hits | Speaker + voice | Speaker + voice + target | Clear non-neutral tone |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous paragraph votes | 11/50 | 1/10 | — | — | — | — | — |
| 1. Lead + activity | 3/50 | 0/10 | 40/50 | 52/163 | 0/12 | 0/12 | 0/1 |
| 2. Full body + ISIC notes | 1/50 | 0/10 | 40/50 | 55/163 | 0/12 | 0/12 | 0/1 |
| 3. Rerank + evidence checks | 2/50 | 0/10 | 45/50 | 55/163 | 0/12 | 0/12 | 0/1 |

The plain reranker before the explicit trade check produced 1 grounded primary matches. The check fired 1 times. The final configuration had -9 grounded primary matches compared with paragraph voting in this cohort.

Round 3 read 636 of 722 numbered passages successfully. It emitted 0 exact RDS identity mention links, 0 exact Company Universe links, and 0 eligible actor ISIC fallbacks.

[Articles and ISIC evidence](development-articles.csv) · [Entity mentions](development-entities.csv) · [Declarations and tone](development-declarations.csv)

## Fresh 20 articles

| Policy | Grounded ISIC primary | Supported secondary | Source fallback | Typed entity hits | Speaker + voice | Speaker + voice + target | Clear non-neutral tone |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous paragraph votes | 6/20 | 1/6 | — | — | — | — | — |
| 1. Lead + activity | 2/20 | 0/8 | 14/20 | 15/41 | 1/20 | 0/20 | 0/9 |
| 2. Full body + ISIC notes | 0/20 | 0/8 | 14/20 | 15/41 | 1/20 | 0/20 | 0/9 |
| 3. Rerank + evidence checks | 2/20 | 0/8 | 15/20 | 15/41 | 1/20 | 0/20 | 0/9 |

The plain reranker before the explicit trade check produced 2 grounded primary matches. The check fired 0 times. The final configuration had -4 grounded primary matches compared with paragraph voting in this cohort.

Round 3 read 288 of 325 numbered passages successfully. It emitted 0 exact RDS identity mention links, 0 exact Company Universe links, and 0 eligible actor ISIC fallbacks.

[Articles and ISIC evidence](holdout-articles.csv) · [Entity mentions](holdout-entities.csv) · [Declarations and tone](holdout-declarations.csv)

The independent tracks are diagnostics against selected, reviewed original evidence. Typed-entity scores are target recall, not an exhaustive entity precision estimate. Declaration matches measure speaker, voice, target, and tone against selected witnesses. They do not establish factual truth or certify every translated proposition. A source fallback is routing metadata and never counts as a correct content label.

[Method and file guide](README.md) · [RDS migration receipt](rds-industry-assertion-migration.json)
