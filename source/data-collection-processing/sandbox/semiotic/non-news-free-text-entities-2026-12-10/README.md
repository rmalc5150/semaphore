# Non-news free-text entity and registry UUID pilot

Ran on m7i i-0bc32e0dd5683f801. Read 94 prose windows from 22 committed originals; an assistant reviewed one fixed passage per original before the inference run.
No editorial news. This tests a limited set of source text routes, not whole-document human review. Exact repeated text is scored separately in the sensitivity view. No production writes.

## Mention extraction

GLiNER alone matched 38/89 reviewed occurrences with 72 extras (F1 0.382).
The evidence union matched 63/89 with 51 extras and 26 missed (F1 0.621).
The evidence union adds exact source-name anchors and source-shaped identifiers, and filters generic roles. Spans retain original SHA-256 and native JSON or SEC byte locators. Cases without a name remain valid negatives.
Human-independent adjudication and full-document recall remain unmeasured.

## Registry UUID linking

Read-only registry status: read_only_available. Verified native-ID UUIDs were available for 0/4 live identity controls. Name-only oracle outcomes: {'unscorable': 4}.
The source-ID-assisted variant is a routing diagnostic, not independent UUID accuracy: {'unscorable': 4}. RDS candidates, collisions and out-of-time names are not canonical links.
Controlled tests passed 14/14. They are separate from live UUID accuracy.
End-to-end 440 extracted mention candidates. Registry states: {'no_registry_row': 428, 'missing_availability_cutoff': 12}.

[Span audit](span-audit.csv) · [UUID audit](uuid-audit.csv) · [All extracted mentions](mention-output.csv) · [Metrics](metrics.json)
