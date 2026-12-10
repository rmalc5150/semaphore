# One read for news industry, semiotics, and entity mentions

The sandbox ME-01 worker admits and parses each complete archived publisher article through the existing source-specific parser. It retains the original-language body, locators, and checksum. The new `--joint-news-model` route gives the local Qwen3.5‑4B one view of the complete extracted body and one set of numbered passages. It asks for one structured completion containing:

- A section-level ISIC Rev. 5 candidate with object/actor scope and a supporting passage, or an abstention.
- An English thesis, author tone and a short framing description. Each has a separate evidence field. Author tone cannot use a passage marked as a quotation block.
- Up to eight salient named mentions for people, companies, other organizations, products, places, facilities, projects and studies. Each needs a passage ID and an exact source name. The worker validates that name within the cited passage and computes its own character offsets. The trace reports whether the model reached the mention cap.

The same admitted body goes to the existing language tools for token and dependency counts, SVO records and noun/agent prominence. Those are not LLM estimates. The model never returns canonical UUIDs, and none of its output replaces the final deterministic ISIC assignment or source fallback. Existing parser and NLP coverage limits remain visible.

## Entity intake

[The metadata registry schema](../schemas/rds-metadata-engine-mysql.sql) requires a pre-existing UUID for `resolution_candidates`. A newly surfaced name is not yet a verified identity, so the controller writes the evidence to a separate `entity_mention_intake` table in the sandbox SQLite database. Each mention retains the artifact checksum, original name, type, evidence identifier, passage ID, exact locator, model method and the original's availability time. Replays are idempotent.

The importer can reuse a UUID already independently verified for the **same exact source occurrence**. Otherwise it stages `needs_resolution` with no UUID. Separate articles are not merged merely because the names match. The [RDS migration](../schemas/rds-news-entity-mention-intake.sql) defines the corresponding unresolved-mention table and an optional foreign key to a verified registry entity. It is not applied to production. Nothing in this sandbox inserts verified canonical rows, updates the People Registry, or publishes to Athena.

## Separate passes with one entity inventory

`--shared-entity-news-model` is the two-call alternative. Both calls reuse the same admitted article body and numbered passages. The first call handles thesis, tone, framing and the initial typed entity inventory. The second receives that inventory as article-local references such as `M1` and proposes ISIC. It can select an existing mention, select none for a non-entity activity, or flag **one missing focal name** with its original passage. It has no second bulk-extraction field.

The runner resolves an existing reference to the saved mention ID. If the missing-name exception points to an existing occurrence, it reuses that mention rather than creating a second row. If it is new and text-backed, it goes into the same sandbox intake with a distinct provenance marker. A verified occurrence can link to a registry UUID later. Unsupported or conflicting references do not change the inventory. The two-pass mode also recognizes explicit ticker wording when checking a selected name. That changes an evidenced ticker such as `AGLT` from a proposed product to a listing mention, without resolving it to a registry identity.

```bash
.venv-athena/bin/python metadata_sample50_controller.py SANDBOX_RUN \
  --multipass --shared-entity-news-model --workers 1 --only 013
```

Both modes use the existing source-fallback and deterministic-counting logic. The number of Qwen calls and the focal-mention result are recorded in `shared_entity_model_trace`. The combined one-call benchmark below was not repeated as part of this two-call handoff.

The [two-article replay](../sandbox/semiotic/news-shared-entities-2026-12-07/shared-pass-replay.csv) kept the existing manufacturing and financial section assignments, with one semiotic call and one ISIC call per original. Both ISIC outputs classified activities without requiring a named focal entity. The [one intake](../sandbox/semiotic/news-shared-entities-2026-12-07/entity-intake.csv) has 13 source-backed unresolved mentions, all from the semiotic inventory, including `AGLT` as an exchange listing. Reimporting these articles did not create additional rows. Automated fixtures cover reusing a populated focal reference, staging a genuinely missing name, and rejecting unsupported references.

### Named-company basis gate

The sandbox's `news-shared-entity-passes@1.2.0` prompt now asks the model to declare its basis before generating the label. If the rationale depends on a named company's own activity, in either object or actor scope, the company must have its original written name and a body passage containing it. The runner can reuse a matching mention or put one missing typed mention into the same sandbox intake. If the supplied reference points to a different entity, the runner ignores that pointer and uses the validated original name to look up or stage the mention. It does not infer a canonical identity. If the company proof is inadequate, the proposal is held and the existing assignment is unaffected.

An activity that does not depend on a named company can still have no focal entity. As an additional check, the sandbox holds activity-only answers when their explanation uses certain explicit company cues, including some translated names that cannot be matched to an original-language span. This is a guard on the proposal protocol, not a comprehensive test of semantic classification. Replay results separate the full [early diagnostic](../sandbox/semiotic/news-required-company-focal-2026-12-07/article-results.csv) from the [basis-first ISIC comparison](../sandbox/semiotic/news-required-company-focal-2026-12-07/company-basis-replay.csv), which holds the same four already-extracted article bodies and prior semiotic inventories fixed.

### One primary and up to two secondaries

The `news-shared-entity-passes@1.3.1` sandbox output adds `isic_model_primary` and `isic_model_secondary[]`. The old `isic_model_candidate` is a compatibility alias of the primary. The primary is a supported object activity when one qualifies, with the actor's own operating activity available otherwise. A secondary is another supported activity or a distinct documented actor activity. Each label stores its scope, role, section, numbered evidence passage, and any required company attribution.

The runner checks each submitted label individually, discards repeat sections or identical activity descriptions, and retains at most two secondaries. Each named-company basis uses the original-span check and can reuse or flag a mention in the same intake. An explicit abstention cannot leave secondary labels behind. No source fallback is inserted into the content-label array. Existing deterministic assignments, including their source fallback, remain intact. A valid passage location is not a guarantee that the proposed industry is substantively correct.

A company reference can omit the copied company name and basis passage when the original company name from the validated mention appears in the selected activity passage. The runner recovers the exact surface and passage from its own evidence. An unrelated organization reference cannot use this shortcut.

## Comparison and use

The [paired model test](../sandbox/semiotic/news-isic-joint-2026-12-07/) uses eight already reviewed news originals from the frozen passage benchmark. Each article runs once with combined ISIC and semiotics and once with separate calls that use the same body and tasks, alternating order to reduce warm-run bias. The benchmark measures the change in model time and agreement with the old review, not paper-wide accuracy. It does not include entities in the timing comparison. Entity extraction plus the intake DB is checked in a separate [end-to-end sandbox replay](../sandbox/semiotic/news-joint-worker-smoke-2026-12-07/).

One completion reduced the eight-article model time from 468.984 to 422.691 seconds, about 10%. Both routes matched four of eight reviewed ISIC sections or abstention decisions. Including object-versus-actor scope, the comparison was four matches for separate calls and three for joint. Both produced a candidate on all three cases reviewed as fallback. Joint returned five theses that passed the English, word-count and location checks, versus seven for separate calls. It returned six anchored tone candidates versus four for separate, and both returned eight framing candidates. These are field-validation counts, not guarantees of semantic accuracy. In particular, the joint model described a career-profile subject as a CEO even though the source explicitly corrected her title to principal. Keep the combined mode opt-in while its labels and summaries still need semantic verification.

The two-article end-to-end replay used one completion per original with entities enabled, preserved both existing ISIC assignments, and retained deterministic token, dependency and SVO counts. It stored 13 source-grounded mentions, including Samantha Piteri-Molina, Ajinomoto, Agility Robotics and Peggy Johnson. All 13 are `needs_resolution`, with no canonical UUID minted. An idempotent replay kept the same count. One exact mention, `AGLT`, was wrongly proposed as a product rather than a ticker, illustrating why a verified name span is not proof of type or identity. See the [entity intake export](../sandbox/semiotic/news-joint-worker-smoke-2026-12-07/entity-intake.csv) and [model comparison](../sandbox/semiotic/news-isic-joint-2026-12-07/combined-comparison.csv).

Run the enabled sandbox route on selected ME-01 sources from the controller:

```bash
.venv-athena/bin/python metadata_sample50_controller.py SANDBOX_RUN \
  --multipass --joint-news-model --workers 1 --only 013
```

`--entity-db` selects a different SQLite path. The default is `entity-mention-intake.sqlite3` in the sandbox run directory. Use `--model-docs` if the replay should apply Qwen to fewer articles than the frozen handoff contains. The controller writes the sandbox DB after importing the worker output.
