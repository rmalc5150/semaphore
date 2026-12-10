# Four previously untried articles on the shared-entity route

Four committed publisher originals from the December 5 archive were tested on EC2 `i-0bc32e0dd5683f801`. The selection excluded 47 observation IDs and their known original URLs and archive hashes from the earlier news pilots. The sample was intentionally small and diagnostic. Two articles came from Finlight and two from People RSS. Seven originals were checked for admission in preflight, and these four were scored before model inference. The others did not reach the model.

[Article results](article-results.csv) distinguish the reviewed section and scope, the experiment’s model candidate, and the existing sandbox ISIC assignment. [Entity intake](entity-intake.csv) retains the original text of names, entity type proposals, passage IDs, original archive digests, and resolution states. The [frozen review](reviewed-reference.csv) is an assistant assessment for this pilot, not an independently adjudicated gold set.

| Article | Reviewed decision | Model candidate |
| --- | --- | --- |
| Boji Medicine clinical research services | N, object | N, object. |
| Tower Semiconductor earnings | C, actor | L, object. Reporting corporate earnings does not establish securities-trading activity. |
| Robotics Startup Radar | Source fallback | K, actor. It treated the publisher's tracking/reporting as the industry in a multi-industry roundup. |
| 3M connectors and cable assemblies | C, object | C, object. |

All four completed the semiotic and ISIC calls, eight completions in total. The proposed section or abstention and its scope matched two of four references. The existing path kept its configured source fallback in all four cases, which was the expected outcome for the roundup. The test makes no production assignment changes.

The semiotic pass staged 15 original-span-backed mentions for resolution, and explicitly rejected seven other proposals. No verified UUID was attached. All four ISIC results reported no focal mention, so this run did not exercise reference reuse or the missing-mention path. Boji Medicine and 3M were absent from their own articles' staged inventories despite being prominent in the originals. This is a salience/recall gap, not a duplicate-insertion issue. Reimporting all records left the queue counts unchanged.

Three theses and four framing candidates passed output validation. No tone candidate passed. This does not validate their semantic accuracy. The Chinese article retained the original grammar and translation coverage flags. The model grounded its ISIC decision in the original-language article, not the translated token counts.

The [summary](summary.json) counts evidence validations and resolution outcomes. From the project directory, the local verification can be repeated with:
```bash
PYTHONPATH=. .venv-athena/bin/python sandbox/semiotic/news-shared-entities-unseen-2026-12-07/build-readout.py
```
