# v1.1 metadata runner — sandbox implementation and fallback policy

The [field contract](metadata-processing-profile-contract.md) supplies the versioned profile rows and allowed field names. `metadata_profile_runner.py` executes those routes against staged, checksum-matched source originals. The committed-handoff mode reads the existing metadata job receipts and rows. It does not need a prior semiotic graph. It is a local sandbox runner and does not change the source inventory, query live Athena, or publish results.

## Metadata labeling worker

Run metadata extraction, labeling, model inference, calibration, and batch validation on the m7i worker `i-0bc32e0dd5683f801`. Use `metadata_profile_worker_controller.py` for the established controller-to-worker connection and verify the instance ID before running a job. The controller may fetch and checksum-stage originals and relay results when the worker has no public egress. Keep labeling and evidence evaluation on the worker.

## Defaults and fallbacks

| Area | Resolution order | If unresolved |
| --- | --- | --- |
| Raw evidence | Use the admitted provider original or complete native record. A source rule can identify a content region, a sheet, or a specific member without changing the original. Discovery profiles can describe an index, but cannot analyze its excerpt as the original. | Skip missing or unverified originals and send the observation to the source owner’s controller queue. Report an unreadable original separately as a parser issue. Never switch silently to a headline, abstract, or provider wrapper. A valid image-only PDF can retain structural metadata and flags that OCR is needed. |
| ISIC Rev. 5 | Use evidence-backed object activity first, then actor activity in the original or a valid point-in-time registry assertion for the exact actor UUID. If neither supports a code, use the section mapped for the catalogue ID and source key in the inventory. | A source assignment has no division and records the inventory entry as its evidence. Reserve provisional section **K** for an unusable or absent mapping and flag it as a policy default. A known source with no valid mapping is also a registry validation error. |
| Entity identity | Reuse a verified, type-consistent UUID for a supported exact identifier. The starter namespaces are CIK, LEI, NCT and IMO. If the normalized identifier is supported but not verified, emit a repeatable candidate UUID without promoting it. | No link for an absent or malformed identifier. No name-only promotion or RDS write. Other contract entity types remain available for later adapters. |
| Language and text | Use reliably declared language where available. Count normalized tokens for admitted, declared-English prose. Preserve the text area and language declaration as evidence. | Do not guess language, fabricate English tokens, or replace a missing thesis with a title. Record detection, translation, or language enrichment as required where the adapter is not connected. |
| Geography and population | Use a verified publisher profile for origin and separate native evidence for the addressed place or population. | Unverified publisher location is null. Empty geographic or population arrays mean no supported assignment, not worldwide or all people. |
| Dates and counts | Preserve valid dates, source precision and reported zeroes. Use ingestion time only for collection time. | Missing dates, amounts, units, denominators, and confidence remain null or empty. Do not substitute a capture time for publisher release or invent midnight. |
| Commitments, setbacks, and forecasting context | Use explicit, admitted evidence and the allowed group for that profile. Structured inputs need an explicit source-specific mapping. Dated forecasting-context records require verified availability. A Group L commitment or setback requires a located original quote and an attributable actor. | Missing evidence stays missing. Ineligible groups are not applicable. No inferred promise from a forecast, no inferred setback from falling numbers, and no synthetic claim links. |
| Publication | The sandbox stops after processing or intake. | `publication.status=not_published`. Local success does not imply an Athena commit or readback. |

The fallback policy is identified in the output as `metadata-fallbacks@1.1.0`. Field records store the assignment method and related evidence, or a missingness reason. Retaining an unfilled field does not imply the source did not report it.

## ISIC provenance and source mapping

The [field contract](metadata-processing-profile-contract.md#isic-assignment-evidence-and-precedence) distinguishes the classification target (`isic_scope`) from the assignment method (`isic_assignment_basis`) and its evidence origin (`isic_assignment_evidence[]`). Record the original quote and span for a document assignment, the native coordinate for a structured assignment, or the exact entity UUID and dated assertion ID for a registry assignment. A source fallback points to the matching catalogue ID and source key in [data-source-overview.txt](../../data-source-overview.txt) and records the mapping version `source-isic-fallbacks@1.0.0`. Keep the original evidence IDs alongside the typed evidence records.

| Lookup result | How to record it |
| --- | --- |
| Content supported | Scope is `object` or `actor`. Record the specific text, native field, or registry assertion supporting the selected activity. A division is allowed only with support. |
| Source fallback | Scope is `source`, basis is `configured_source_fallback`, and evidence kind is `source_registry`. Record the catalogue ID, source key, mapping version, and reason why content did not qualify. The division is null. A catalogue entry mapped to **K** is still a specific source mapping. |
| Emergency default | Scope is `source`, section is **K**, division is null, and basis is `provisional_source_routing_default`. Evidence kind is `routing_policy`. Flag `provisional_source_isic` and record why no valid inventory entry could be applied. |

**Sandbox implementation.** The runner validates every catalogue fallback and resolves it by catalogue ID plus source key. It records the inventory checksum and mapping version in typed `source_registry` evidence. For admitted records it also emits typed `document_text`, `native_field`, `entity_registry`, or `routing_policy` evidence as applicable. A matched inventory entry takes precedence over a hand-coded source default. The emergency K route remains available for uncatalogued sources. The inventory change has not been deployed to production.

The separate non-news [entity-depth sandbox](../sandbox/semiotic/non-news-entity-depth-2026-12-10/README.md) adds `isic_verified`, `isic_associated[]`, and `isic_source_group` without changing the v1.1 output. The sandbox verifies a primary from an exact original review, collects grounded activity candidates with their separate scopes, and never promotes a source fallback. This replay tests source-native entity extraction on m7i and stages mentions and industry assertions only in a sandbox ledger.

The [non-news free-text pilot](../sandbox/semiotic/non-news-free-text-entities-2026-12-10/README.md) separates exact typed-span recall from registry UUID accuracy on supplied mentions. Native IDs provide an independent UUID reference for the name-only resolver. Synthetic controls are not pooled with live accuracy, and an unverified or out-of-time identifier does not count as a registry link.

For this pilot, `python3 free_text_entity_controller.py registry-probe` checks the m7i's private TLS connection and its three registry table permissions. On launch, the controller reads the dedicated `metadata-engine/semiotic-registry-reader` secret from Secrets Manager and passes it to the worker's process over private SSH. The worker runs SQL directly with the `semiotic_registry_reader` login. It has SELECT on `entities`, `entity_names`, and `entity_identifiers` only. The password is not saved to disk on either host. The existing worker and controller logins are unchanged.

The [second free-text pilot](../sandbox/semiotic/non-news-free-text-r2-2026-12-10/README.md) keeps the calibrated and fresh scores separate. On m7i, it can recover an as-of cutoff from a timezone-qualified retrieval timestamp for the exact checksum-bound original. A receipt-bound labelled timestamp is a later upper-bound fallback if the retrieval clock is unavailable. Treat neither clock as the original publication date or event time. Preserve the clock basis, original hash and committed receipt reference with any point-in-time UUID test. This is a sandbox overlay, not a rewrite of the committed metadata.

The [source-profile verification](../sandbox/semiotic/non-news-free-text-profile-verify-2026-12-10/profile-audit.csv) compares the second-pass rules and specialized procurement, filing, and trade-notice rules on 20 disjoint originals. The profile rules remain experimental. Use the paired scores on that panel, not a numerical comparison between panels with different source and entity mixes.

The [typed identity verification](../sandbox/semiotic/non-news-typed-identity-test-2026-12-10/README.md) exercises exact source identifiers, issuer/listing separation, external-only parties, and historical eligibility. The next sandbox can load its frozen bindings with `semiotic_typed_identity.py`. Use an exchange-scoped key for a listing, an ISIN key for an instrument, and an existing UUID only for its reviewed issuer. Legacy listing-derived organization UUIDs remain audit evidence. Do not rewrite their production type or merge them in this sandbox. The checks did not start a larger run.

## What the first pass validates

- **27 native-format fixture cases** check one grounded profile-specific value each. They cover HTML, XML, JSON, SEC SGML, PDF, delimited files, XLSX, ZIP, GeoJSON and WARC. A second fixture per route checks that unsupported material cannot pass. These are smoke tests, not full field-level or production qualification.
- Shared tests cover object-first ISIC precedence and source fallback, publisher versus addressed geography, stable candidate and observation IDs, protected originals, SHA-256, native context admission, and preservation of a reported zero.
- [Archived run](../sandbox/semiotic/profile-contract-v1.1/archived-run.json) replays four previously committed examples with the new runner. The IFR press release yielded 3 pages, the MIIT HTML was admitted as an official document, the FRED observation returned 122.6503 for DTWEXBGS, and the IEA PVPS report yielded 16 pages. All four are explicitly `processed_partial`. No findings about fields outside these checks are implied.

The runner still needs coverage for unsupported native variants, original retrieval gaps, field-level model adjudication, and production graph publication. The archived four do not validate model accuracy or publication. The later news multipass sandbox described below connects original-evidence admission, existing NLP, and field-specific evidence checks for ME-01.

## Native mappings and format routing

The new source mappings bind an observation to its original row, feature, fact, or response member before assigning provider fields. They cover sampled Crossref and OpenAlex discovery, JATS identifiers, SEC company facts, USGS feature collections, FRED series and vintages, IMF PortWatch, WTO records, award and catalogue records, BigQuery patents, TWSE, and EODHD. CAISO ZIP rows retain the archive member and interval coordinates. UK MHRA orphan-register CSV rows can be located despite the preamble and Windows-1252 encoding. EDINET PDF originals follow the inventory's ME-07 secondary route and never generate XBRL facts. TWSE monthly revenue uses ME-12 and binds the company and reporting month before assigning measurements. NHANES SAS transport support is intake-only and does not decode participant rows.

The runner does not promote a snippet into full news, turn a job receipt into an ERA5 grid, or interpret an image attachment as a full press release. A format fix is not a substitute for missing originals. The audit can bound PDF text and table pages, in which case it records partial coverage rather than implying that every page was analyzed.

## Reproduce on the controller

From `data-collection-processing`:

```bash
.venv-athena/bin/python -m unittest test_metadata_profile_runner -v
.venv-athena/bin/python metadata_profile_runner.py \
  --committed-handoff sandbox/semiotic/pilot-v1.2-handoff/handoff.json \
  --artifact-root sandbox/semiotic/pilot-v1.2-handoff/archive \
  --source-profiles sandbox/semiotic/profile-contract-v1.1/archived-source-profiles.json \
  --output /tmp/metadata-profile-v1.1-replay.json
```

The handoff directory name refers to the earlier capture pass. The processing runner and routes invoked above are v1.1.0. Use a new output filename each time so prior evidence is not overwritten.

## Fixed-cohort retest

Compare the [801-record replay](../sandbox/semiotic/profile-sample-live-2026-12-01/wiring-final-audit/README.md) with the original sampling report. The replay used the exact same observation IDs. It is a coverage and provenance check, not model adjudication or production eligibility.

The [EC2 original-evidence replay](../sandbox/semiotic/profile-sample-live-2026-12-01/original-diagnosis-2026-12-02/README.md) reuses those same IDs and reports archive access, recoverable parser problems and missing or unbound originals separately. The worker sandbox can raise `OPTIMA_SANDBOX_ORIGINAL_MIB` to 64 for this replay. Partial PDF page budgets stay visible in coverage flags and no archive receipt or image is promoted to full source evidence.

The sandbox worker uses a separate [pinned wheel set](../sandbox/semiotic/profile-sample-live-2026-12-01/original-diagnosis-2026-12-02/ilostat-wheel-sha256.txt) for ILOSTAT RDS. It validates the gzip expansion, RDS signature and native table schema in a bounded subprocess. A dataset-level ID admits the schema and row count as intake only. Per-observation enrichment requires a committed row identity.

## Source-configured news multipass sandbox

The [multipass configuration](../config/metadata-multipass.v1.json) selects an ordered pass plan for the exact catalogue source and routes ME-01 HTML by publisher. Finlight and People RSS are discovery routes, not article evidence. Admit an archived publisher original only after checksum and article identity verification. Recover original Finlight publisher HTML from a matching committed capture receipt where available. A publisher page with an unreadable body is a parser gap. A feed excerpt, access-gated body, or unverified original cannot supply analytical tags.

The pilot separates the article's activity from the actors' registered industries and the source fallback. It records rhetorical prominence as a traceable ranking of original-language nouns and agents, and separately records typed mentions and proven registry links. Publisher origin, verified author professional location and geographic coverage are separate fields. Deterministic thesis extraction requires an original English title corroborated by the admitted article body. The optional model thesis must be English, at most 19 words, and anchored to a defining quote in the original. Neither the language model result nor a mention is an authenticated fact by itself.

See the [news pilot, readout, and limitations](../sandbox/semiotic/news-multipass-2026-12-07/README.md). The controller command takes a fresh run directory with committed handoffs and supports `--multipass --only 011 013` (or one source with `--only 013`). The existing native-profile route is unchanged for other profiles. A successful replay can resolve a matching item in the owner queue. It does not touch production datasets, the People Registry, or Athena.

The optional [combined news model and entity intake](news-joint-model-and-entity-intake.md) reuses the admitted article's passages for ISIC, thesis, tone, framing, and typed entity mentions in one local completion. It leaves final ISIC precedence and deterministic language counts intact, and writes evidence-backed entity hypotheses to a sandbox intake database instead of minting registry identities.

## Owner review for missing originals

The authoritative list lives on controller `i-070bab0b09f794629` in `state/semiotic-original-review/owner-review.sqlite3`. Open [the TSV view](../state/semiotic-original-review/owner-review.tsv) to see one row per observation ID. It gives the source owner the reason, exact provider and committed IDs, source/archive references, and next action. A replay updates a matching row without duplicating it or overwriting owner notes. The list was seeded with the 54 unresolved original-evidence cases from the fixed-cohort replay.

- The runner emits `skipped_original_review` for a missing, wrong, or unverified original. It does not emit a processed timestamp, analytical observation, or graph node for that item. A separate row may still be processed in the same job.
- A linked original absent from worker staging is initially `not_run`. The controller checks project archive references and adds owner work only if all relevant references return not-found. A readable object, access error, parser limit, or timeout does not count as a missing original. A legitimate native catalogue record may still be admitted at catalogue grain without being mislabelled as the full publication.
- The source owner should restore or link the exact original and record the repair. A related publisher source is separate evidence with its own identity. `ready_for_replay` records the owner’s handoff, not processing or publication. The runner must still validate the corrected original.

Run the worker from the controller so the job’s JSONL outbox is imported to the controller before the command reports success. Use a unique run ID. The worker-side paths are relative to the deployed sandbox checkout unless absolute.

```bash
.venv-athena/bin/python metadata_profile_worker_controller.py run committed RUN_ID \
  --committed-handoff WORKER_HANDOFF --source-profiles WORKER_PROFILES \
  --artifact-root WORKER_ORIGINALS
.venv-athena/bin/python metadata_profile_worker_controller.py sync committed RUN_ID
.venv-athena/bin/python metadata_original_review.py mark-staged OBSERVATION_ID \
  --reference 's3://BUCKET/EXACT_ORIGINAL_KEY' --note 'Bound the verified original to the committed record'
```

Use `run audit` and `sync audit` for the sampling audit. If a connection is interrupted, `sync` is safe to repeat and leaves completed outputs intact. The worker retains its outbox for recovery. The controller stores the canonical queue locally and does not update collection, RDS, or Athena status.
