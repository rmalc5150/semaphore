# Central activity, entity roles and declarations

This is an isolated ME-01 sandbox experiment on archived, full publisher articles. It does not update Athena, the entity registry, or the processing contract. The 50 development originals reuse the previous development frame. The 20 new evaluation originals were frozen before being sent to a model, with archive SHA-256 and exact, near-duplicate, and known-story checks against previous scored originals. Sixteen are English and four are Chinese. The original-based references are diagnostic and assistant-authored, not an independent adjudication.

## Three calibration rounds

| Round | ISIC | Entity and declaration coverage |
| --- | --- | --- |
| 1. Lead and exact activity | Identify a central actor, action and object. Use the E5 section-name baseline for a supported lead activity. No paragraph votes and no content secondaries. | Evidence from the lead window, exact named mentions, local source-language declarations and separately recorded translations. |
| 2. Full article and notes | Enlarge the evidence scope and use E5 vectors that include the Rev. 5 notes. Add a separate secondary only if a candidate independently describes another activity. | Inventory speakers, targets, counterparties and other named mentions across every numbered window. Exact same source can count as a mention, an actor, or a speaker depending on the claim. |
| 3. Rerank and qualify | Give the private Qwen model the E5 shortlist and inclusion and exclusion guidance. Require a numbered witness, limit the output to one primary and two distinct secondaries, and ask for the closest alternative and why it was not selected. | Reuse the same full-body inventory. Separately qualify source and journalist attribution, quote boundaries, status, confidence about numbers and uncertainty, and tone toward a target. An unsupported tone is uncertain. |

These are nested policies applied to the same pinned capture, not three model retrainings. Two preliminary development pilots were stopped after they exposed problems with shared prompts. One allowed irrelevant industry candidates into shortlist ranking; the smaller shared prompt over-suppressed ISIC proposals. The final capture therefore gives ISIC activity its own prompt before the independent all-window inventory and declaration pass. It preserves the LLM's proposal only if the actor, action and object all occur exactly in the same numbered span. E5 finds label candidates, never casts votes in the new path.

The same-section labels are deduplicated, and fallback routing is reported independently. A verified, as-of, self-reported registry assertion for a clear central actor outranks source fallback. The RDS `metadata_engine.entity_industry_assertions` table was created on December 8 after the initial pilot found it missing. Both calibration cohorts use the table at the lookup stage. It was empty at deployment. If no eligible assertion exists, the source-level fallback is recorded as such. Exact name lookup is read-only and requires a verified type-compatible identity. A verified Company Universe ID may be linked in its distinct company namespace but does not stand in for an RDS industry assertion. No hearsay, ambiguous name, generated UUID, or provisional entity is promoted. [Migration receipt](rds-industry-assertion-migration.json)

The third round also runs a narrow fund-trading check, added after a development article received section D even though the LLM's own explanation correctly identified an ETF securities transaction. It requires both a trading-focused headline and a numbered actor/action/object witness attesting the same fund or security. The exact original model decision is retained and exported separately. The check does not turn a bare ticker, a company's underlying products, or a passing price mention into financial activity.

The declaration tests distinguish three source voices. A journalist reporting that a company took an action is not the company's declaration. A directly or indirectly attributed assertion is a candidate about what that speaker said, not a verified event. When English translation is needed, it follows extraction and preserves a link to the original-language proposition and numbered source; it does not supply evidence or tone.

## What is included in this branch

- [Calibration results](CALIBRATION-RESULTS.md) and aggregate metrics for the [50 development articles](development-metrics.json) and [20 fresh articles](holdout-metrics.json).
- The calibration runner, review tools, tests, and [RDS migration](../../../schemas/rds-entity-industry-assertions.sql).
- Source bindings, checksums for the frozen corpora and references, and the RDS migration receipt.

The article bodies, per-article evidence and model readouts, frozen review records, registry exports, and the extracted ISIC notes packet remain in the EC2 sandbox folder at `/home/ec2-user/data-collection-processing/sandbox/semiotic/news-central-activity-2026-12-08/`. They are not in this branch. Replaying the exact run requires those files and the staged local model assets on the semiotic worker. The checksum files document the full run inputs, including retained files.

Unit tests can run without cloud access in the project's Python environment:

```sh
python -m unittest test_news_central_activity test_news_activity_translation test_news_agent_paragraph
```

The reviewed scores are experimental. Evidence verification reconstructs offsets into the original extraction but does not prove semantic fidelity.
