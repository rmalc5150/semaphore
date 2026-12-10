# News agent thesis translation and ISIC activity gate

This is a paired sandbox replay of 20 verified, full original news articles. These articles served as the previous test set and are no longer an untouched holdout. It compares the new logic with saved outputs on the exact same archived evidence and ISIC taxonomy. Source and review checks use article hashes and original numbered passage spans. The references were reviewed for this sandbox, not independently adjudicated. The translation pipeline also ran over the prior 50 development articles as a coverage and stability check. There were no writes to Athena or the production entity registry.

## Agent theses

- Keep the existing agent, verb, entity mentions, tone and numbered witness. Translate the proposed source-language thesis separately with the local M2M100 418M INT8 model. Pass existing English candidates through without translation. Keep the original-script display name when no verified English alias is available.
- Store the proposal, translation model version and output, and any rejection reason. Check detected English, a 19-word maximum, supported numeric values and qualifying uncertainty cues. These checks do not prove semantic fidelity, so the reviewed test scores a thesis only when it captures the reviewed agent's main point and the body passage supports it.
- The 20-article replay produced 11 English candidates for reviewed target agents, up from 8. Eight were faithful and supported, up from seven. For the six Chinese articles, three previously grounded agents gained an English candidate and one of those candidates passed review. The other two missed the central point. In the 50 development articles the supported count stayed at 13 of 49 reviewed agent targets. The additional candidate merely said a company published a quarterly report, without its headline results or research changes. Agent, entity and tone fields remained identical across all 70 articles.

[Agent-level readout](holdout-agents.csv) · [Thesis review packet](holdout-thesis-review-packet.csv) · [Thesis review decisions](holdout-thesis-audit.tsv) · [Development review](development-thesis-audit.tsv)

## ISIC votes

- Read original numbered paragraphs in bounded Qwen3.5-2B windows. The gate judges activity separately from industry and distinguishes an evidenced existing or completed action, a specific future plan, a result without an action, background, and unclear evidence. A plan is retained in the audit but does not vote in this strict run.
- The admitting decision must identify a numbered span in the same paragraph. Multilingual E5 ranks only spans that the gate admitted. A paragraph still casts at most one vote. Keep two paired comparisons, one with raw frequency and one with centered scores and its previous separation and duplicate filters. Neither comparison uses source-level fallback to fill a content prediction.
- A 40-paragraph sample stratified by article and early versus later placement was selected and annotated before inspecting gate outcomes. That sample tests the admission rule independently of article-level ISIC scoring. The counts are diagnostic rather than a population estimate.

| ISIC test | Primary code matches | Primary with reviewed evidence | Secondary with reviewed evidence | Secondary emitted | Paragraph votes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Raw frequency | 10/20 | 8/20 | 2/6 | 39 | 439 |
| Raw frequency with activity gate | 9/20 | 6/20 | 2/6 | 32 | 282 |
| Centered scores, margin and deduplication | 9/20 | 7/20 | 1/6 | 27 | 261 |
| Centered scores, margin and deduplication with activity gate | 8/20 | 7/20 | 1/6 | 12 | 158 |

The gate admitted 282 of 439 paragraphs, a 36% reduction versus raw voting. All 46 windows completed with no malformed or missing decisions. In the 40 reviewed paragraphs, it admitted 12 of the 14 eligible paragraphs and rejected 15 of the 26 ineligible paragraphs. That is 52% precision, 86% recall, and 27 of 40 decisions agreeing with review. One company-and-ticker-only line was admitted, and a completed Series B was labeled as a future plan. The model also missed a paragraph reporting that researchers developed a prototype. The single article expected to abstain still received a content code in all four configurations.

On the two raw-frequency cases that lost reviewed grounding, the selected primary remained financial activities. The chosen witness moved outside the frozen reviewed paragraph list. The new witness reports named ETF sellers and transaction amounts, which is plausible financial-activity evidence and shows why the strict evidence metric is not an exhaustive judgment of validity. Separately, the code-only result also declined by one correct article in each paired comparison.

## Recommendation

Keep the translation stage in the sandbox with its language and evidence checks. Improve the original-language proposition before translation and validate named counterparties as well as the focal actor. A translation can be faithful to the extracted sentence while still missing the article's main point. Do not make the current activity gate a required production filter. In the next experiment require an explicit actor and operating predicate from the same span, check whether it asserts a completed/current action or only a proposal, and distinguish that action from any broader future event. Repeat the gate and classifier tests separately on fresh articles after freezing the change.

Across the two new ISIC runs and the separate thesis runs on 70 articles, 4,531 original evidence pointers reconstructed without mismatch. The 99 targeted regression tests passed. Five separate news operations tests could not read the local company-universe fixture under the workspace permissions.

[Paragraph votes and original evidence](holdout-paragraph-votes.csv) · [Gate review with decisions](holdout-gate-review.csv) · [ISIC comparison](holdout-isic-comparison.csv)
