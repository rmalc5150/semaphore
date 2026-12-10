# News agent and paragraph calibration

This experiment keeps the outputs separate from the production ME-01 runner, registry and Athena jobs. It uses two independent decision paths.

1. **Agents, tone and thesis.** Parse grammatical subjects and predicates where local Stanza assets support the article language. Use exact original spans and retain whether a subject has active or passive voice. Give the private 2B model a bounded packet of numbered evidence passages and parser anchors to propose named entities and up to three distinct central subjects, including candidates in Chinese where a local dependency parser was not staged. Each agent has its own English proposition and its own tone label toward that agent in the author's wording. Stakeholder speech can support an attributed proposition, but cannot by itself establish the author's tone. Model-only subject links are labeled as such. The whole verified body is the source of the packet. Packet coverage is reported separately and unselected paragraphs are not silently treated as reviewed by the LLM.
2. **ISIC votes.** Score every eligible original paragraph against all 22 ISIC Rev. 5 sections using the installed multilingual E5 weights. If numbering splits a long paragraph, its component spans can support a label but the paragraph still casts at most one vote. Use raw vote count to choose the primary and rank up to two secondaries. Mark ties and use mean relative score then section code only as tie-breakers. Record filtered votes, duplicate handling and original numbered proof. A source-level production fallback remains separate. E5 softmax scores are relative weights, not empirically calibrated probabilities.

The sample used two committed publication frames and a read-only refresh to expand the candidate pool. An initial proposed split was never scored. The revised freeze excludes exact duplicate URLs and artifacts, near-duplicate titles and bodies, and manually identified same-event coverage. Development contains 50 seeded previously reviewed articles. Holdout contains 20 further verified originals excluded from known prior news benchmarks, 14 English and 6 Chinese. These are diagnostic samples with assistant-authored references, not independent human adjudication. Each agent reference measures recall of a reviewed central subject, not exhaustive entity precision.

The three agent scoring tests reuse one frozen Qwen observation per article for comparable qualification. The extractive dependency baseline performs no Qwen inference. Each of the three ISIC tests uses the same paragraph embeddings and changes only vote qualification or section score normalization. Selection and configuration are frozen before running the final test.

## Development tests on 50 originals

| Agent and proposition test | Grounded reviewed subjects | Faithful English theses with supporting evidence | Matching tone with an eligible passage |
| --- | ---: | ---: | ---: |
| 1. Dependency subjects and short source sentences | 24/49 | 7/49 | 24/49 |
| 2. Qwen candidates with exact name and verb checks | 29/49 | 13/49 | 28/49 |
| 3. Grammar check and backfill, targeted tone prior, and thesis guardrails | 30/49 | 13/49 | 29/49 |

An always-neutral decision on the same subjects exactly reproduced the tone match count in each run. The third run found five reviewed Chinese subjects in the right passage, but did not return a qualifying English thesis for any of the 12 Chinese targets. The raw records show that the model often wrote Chinese propositions despite the English instruction. None of the 2 non-neutral-only reviewed subjects received the correct tone.

| Paragraph-vote test | Grounded primary | Grounded secondary | Secondary labels emitted | Paragraphs that voted |
| --- | ---: | ---: | ---: | ---: |
| 1. All eligible paragraphs vote | 11/50 | 1/10 | 91 | 682 |
| 2. Reject low-separation votes and deduplicate paragraphs | 9/50 | 0/10 | 26 | 288 |
| 3. Center section similarities on the development distribution | 16/50 | 0/10 | 38 | 402 |

All three guessed a content section on the seven development examples where the reviewers expected abstention. The biography of Louisa Helms illustrates why frequency alone is unsafe. Six education votes beat the other sections even though the article is a career profile. In the engineering pipeline, role coverage and evidence of a substantive operating activity should be eligibility checks for paragraph votes, rather than weights on economic influence.

[Development agent comparison](development-agent-comparison.csv) · [Development ISIC comparison](development-isic-comparison.csv) · [Development thesis audit](development-thesis-audit.tsv)

## Frozen final test on 20 unseen originals

| Agent test | Grounded reviewed subjects | Faithful, supported English theses | Matching tone with eligible passage |
| --- | ---: | ---: | ---: |
| Parser and extractive baseline | 10/20 | 2/20 | 10/20 |
| Exact LLM candidates | 13/20 | 7/20 | 13/20 |
| Grammar + evidence policy | 13/20 | 7/20 | 13/20 |

All three subject pipelines emitted only neutral or uncertain tone. Always neutral on the same captured subjects would have matched the same score. The round-three policy recovered three of six Chinese subjects, but zero of six had an eligible English thesis. Round three kept the same reviewed target recall as round two while increasing the number of held-out targets backed by exact dependency subject and verb evidence from 8 to 10. Candidate theses still need semantic checks. The JGLO thesis said it added companies to the portfolio, which suggests opening positions and was not supported by the selected passage.

| Paragraph-vote test | Grounded primary | Grounded secondary | Secondary labels emitted |
| --- | ---: | ---: | ---: |
| All eligible paragraphs vote | 8/20 | 2/6 | 39 |
| Separation threshold and deduplication | 2/20 | 0/6 | 20 |
| Centering with margin and deduplication | 7/20 | 1/6 | 27 |

Centering improved the development score but lost to the simplest vote on the held-out primary and secondary counts. Neither approach is ready to replace the production industry routing. First test whether a paragraph actually describes a substantive economic action of a central participant, rather than an example, a quoted forecast, or background. Then tally votes only over support that qualifies. For agent theses, translate or summarize from an explicitly detected language separately from extracting the original subject. Preserve named-agent tone evidence, but do not treat the current neutral-only result as a sentiment feature.

The provenance check reconstructed 9,882 development and 5,907 held-out evidence pointers with no mismatch. That establishes source linkage, not factual or rhetorical correctness. All 92 targeted regression tests passed. No production Athena records or registry entities changed.

[Holdout agents and their evidence](holdout-agents.csv) · [Holdout paragraph votes](holdout-paragraph-votes.csv) · [Agent comparison](holdout-agent-comparison.csv) · [ISIC comparison](holdout-isic-comparison.csv) · [Thesis audit](holdout-thesis-audit.tsv)
