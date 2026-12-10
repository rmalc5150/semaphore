# News multipass sandbox

This replay uses the same committed observation IDs as the earlier December 5 coverage run. It reads from archived publisher originals on the semiotic EC2 worker. It does not publish to Athena or write to the People Registry.

Open [the news readout](news-readout.csv) in Calc with UTF-8 and comma as the separator. [The uncompressed field-by-field JSONL](news-tag-evidence.jsonl) includes the full field audit, original evidence locators, methods and missingness reasons. [The run totals](results.json) count unique observations separately from replay attempts. [The separate Qwen spot check](model-candidate-spot-check.csv) preserves model candidates from the earlier combined passes. The latest deterministic replay did not attempt to regenerate them.

## Why an original was marked “not reviewed”

The December 5 workbook's exact `full_original_identity_not_reviewed` status was an automated check. The runner could not prove that the staged artifact was the exact original for the committed observation. That status appeared on 24 non-news records. It did not indicate a completed human review or claim that a publisher original was unavailable.

News exposed different problems. All 50 Finlight observations lacked a direct publisher original in the top-level evidence list. A second lookup found 37 publisher HTML capture receipts in those same committed rows, 36 with one exact matching archived publisher reference before article-body checks. The old runner did not follow that path. People RSS had 17 archived Robohub originals whose article bodies were stored in a WordPress layout that the generic parser missed. A separate article contained an explicit access gate, so it was not treated as full evidence on replay.

## Replay outcome

Of 35 unique records, 33 were processed with partial coverage. The new route recovered all 17 previously blocked Robohub records and six of seven tested Finlight captures. The remaining Finlight original is a parser gap. The restricted People RSS story was skipped and has no analytical output. The audit and runner suite passed 45 tests.

The processed rows include 30 with ranked noun or agent candidates, 22 with typed entities, and three with addressed geography. Three ISIC results were supported by the article's activity and 30 used the configured source fallback. In one BioSpace interview, the object was gene therapy manufacturing (ISIC C), the discussed region was Ohio, and the publisher origin was Iowa. For a separate Investor Day release, the runner identifies New York City as the event location, not a market. 

## Passes

The [source pass plan manifest](source-pass-plans.json) resolves all 269 catalogue IDs to a route. The new publisher-news route is qualified only as a sandbox pilot for Finlight (011) and People RSS (013). Other profiles inherit their existing native processing routes. The [configuration](../../../config/metadata-multipass.v1.json) defines the news pass order and the publisher's HTML selector, proof rules and source-level overrides.

| Pass | Output and acceptance rule |
| --- | --- |
| Admit and parse the original | Match the archived publisher artifact to the committed observation with SHA-256 and an exact canonical URL or verified native article identifier. Extract the article paragraphs and locators. Discovery API records, feed text, and access-gated previews do not supply analytical tags. Separate a parser gap from missing or unverified evidence. |
| Identify and process language | Record the declared language and check it against admitted prose. Strongly corroborated detection can override a conflicting publisher template. Parse supported source languages with Stanza for original-language subjects, verbs, objects, and noun prominence. Preserve the original evidence span. Count English tokens directly or from verified English translations when the worker has a suitable translator. The bounded news replay attempts translation on at most two non-English passages per article. This is a coverage limit, not a claim of full-document token counts. Partial NLP budgets and unsupported languages remain visible. |
| Resolve activity and ISIC | Use the activity the article is about first, then an evidence-backed actor or exact registry industry, followed by the configured source fallback. Report the target and the supporting document span, registry assertion, or fallback entry separately. Never guess a division. The pilot uses narrow original-language rules rather than a full ISIC classifier. |
| Rank concepts and type entities | Rank grammatical subjects, objects and important nouns using headline weight, lead weight, repetition and grammatical role. Record descriptive modifiers and evidence spans. Emit a typed mention with its role independently of an optional exact registry link. Do not promote a name to a UUID. The prominence score measures attention in the text, not economic impact or tone. |
| Resolve geography and population | Track publisher origin, author professional location, and places discussed separately. Use explicit roles such as jurisdiction, project site, market, or event location. A place name alone is not a coverage assignment. Record an explicit reported population when supported. Publisher profiles require sources, such as the [BioSpace contact page](https://www.biospace.com/contact-us). |
| Generate thesis and tone | The optional local model proposes an English thesis of at most 19 words, a defining original quote and a supported tone. Reject unverifiable quotes and non-English theses. An English headline is only a deterministic candidate when original body text independently supports it. Candidates are not authenticated claims. |
| Audit | Record the value, evidence, method and missingness reason at field level. An unreadable or unverified original does not become processed. A validated but incomplete record remains `processed_partial`. |

## What is not qualified yet

- No live People snapshot was supplied for this run. The tested adapter needs a verified exact author profile URL, a point-in-time UUID match, and explicit professional or affiliation geography. It does not infer someone's residence, merge names, or write a new People row.
- The pilot is diagnostic, not a random accuracy assessment. In particular, a source fallback can satisfy routing while being the wrong label for the article's actual industry. Use a reviewed set of originals to measure article-object ISIC, typed-entity precision and recall, geographic role accuracy, and thesis support before enabling these passes broadly.
- Tables, commitments, setbacks, comparisons, and graph assertions remain subject to the existing profile contract. A news selection is not a test of those other formats and fields.
