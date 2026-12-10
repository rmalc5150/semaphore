# ME-01 news calibration

The worker uses the pinned Qwen3.5-4B GGUF. This sandbox modifies prompts, response constraints and evidence handling. It does not train weights, assign production ISIC, create registry entities or publish graph edges.

The corpus contains 40 development and 20 held-out publisher originals. Six development cases are fixed canaries used to compare each round against the baseline. The remaining 34 widen the source and activity mix. Read the [review method](review-method.md) and [split manifest](split-manifest.json) for the article identities and archive hashes. The [holdout overlap audit](holdout-overlap-audit.json) checks canonical URL, archive hash, ID and near-duplicate body/title against prior news runs.

Use the local controller venv with `news_calibration.py controller CORPUS VARIANT OUTPUT --job RUN-ID` to run on the sandbox. The launcher asserts the private worker identity and verifies model checksum provenance. It streams one complete result per article, checks hashes and resumes an interrupted transfer without repeating completed predictions. Reference files stay on the controller.

## Completed calibration rounds

| Fixed six-article canary measure | Baseline | Round 1 | Round 2 | Round 3 |
| --- | ---: | ---: | ---: | ---: |
| Primary label with reviewed scope and passage, or appropriate abstention | 0/6 | 3/6 | 3/6 | 2/6 |
| Secondary with reviewed code, role and passage | 0/3 | 0/3 | 1/3 | 0/3 |
| Typed entity targets retrieved | 12/19 | 13/19 | 15/19 | 12/19 |
| Tone with reviewed label and passage | 0/6 | 2/6 | 3/6 | 2/6 |
| Validated English thesis with an exact locator | 5/6 | 5/6 | 6/6 | 6/6 |

- Round 1 selected activity and original evidence before taxonomy mapping and separated event outcome from author tone. Its entity gains were small and it still classified the roundup.
- Round 2 tightened company and entity evidence rules and required an author passage for framing. It recovered a Chinese article's English thesis, but one stakeholder quote continuation still supplied tone. Its best canary entity coverage and one grounded secondary were not universal gains.
- Round 3 carried attribution across split quotations, added checks for earnings-only and cross-industry editorial evidence, tightened the single-passage thesis rule, and checked explicit dateline roles. It correctly abstained on the roundup but missed four other correct primary assignments, mostly because output failed the section/activity validation. This is why the frozen third round is an experimental candidate, not a deployment choice.

[Canary scorecard](canary-scorecard.csv) · [Semantic review](semantic-review-canary.tsv)

Tone needed a simple comparator because neutral is acceptable on 16 of 20 holdout articles. Always predicting neutral gives 16/20 label matches, compared with 14/20 for round three. Citing the first eligible non-quoted passage makes the simple comparator 11/20 evidence matches, compared with 12/20 for round three. Round three got only one of four cases where neutral was not acceptable. The gain over the original model's mostly blank tone field is **coverage**, not evidence of robust sentiment discrimination.

## Paired result on 20 unseen originals

| Measured against the reviewed original | Baseline | Frozen round 3 |
| --- | ---: | ---: |
| Correct primary ISIC section, scope and passage, or correct abstention | 7/20 | 5/20 |
| Correct secondary section, role and evidence | 0/6 | 0/6 |
| Reviewed typed entity targets recovered | 40/78 | 47/78 |
| Reviewed entity targets emitted with incorrect types | 4 | 8 |
| Tone with reviewed label and passage | 0/20 | 12/20 |
| Thesis both accurate and fully supported by the selected passage | 4/20 | 6/20 |
| Framing both faithful to the author's presentation and supported by the selected passage | 6/20 | 4/20 |

Both variants finished all 20 originals and all retained character offsets reproduced against the frozen extracted text. This checks locator integrity, not claim validity. The independent semantic audit found chronology, time-period and attribution errors despite those valid offsets. The improved entity target recovery is not evidence of better entity precision or UUID resolution. The sources are concentrated in English and Chinese and references were assistant-reviewed, not independently adjudicated.

The recommended engineering decision is to keep these variants in the sandbox. Compare the entity and quote-provenance changes independently. For ISIC, test the stronger round-two approach with a clearer separation of activity, scope, section, and abstention before production. For tone, compare against the neutral baseline on a newly reviewed set balanced for non-neutral examples. Keep thesis and framing evidence as candidate annotations until a test supports their downstream use.

[Holdout scorecard](holdout-scorecard.csv) · [Semantic audit](semantic-review-holdout.tsv) · [Quality diagnostics](holdout-quality-diagnostics.json) · [Neutral tone comparator](tone-neutral-comparator.json)

## Development-wide check

The frozen third round also processed all 34 remaining development originals, separate from the repeated six and from the paired holdout. It recovered 70/91 reviewed typed entity targets and matched 25/34 tone labels with a reviewed passage. It matched only 6/34 primary ISIC decisions with the required scope and evidence, and 0/4 expected secondary labels. Manual review found 4/34 theses and 12/34 framing outputs both accurate and supported. This was a one-configuration check, not an estimate of lift.

[Development-wide scorecard](development-extension-scorecard.csv) · [Development semantic audit](semantic-review-development-extension.tsv) · [Entity examples](entity-case-audit.md)

All three calibration rounds, the 20 paired holdout articles, and the 34-article development check completed on the sandbox. All 87 targeted regression tests passed. The normal loopback model endpoint was restored and verified healthy. Nothing was published to live Athena or written to the entity registry.
