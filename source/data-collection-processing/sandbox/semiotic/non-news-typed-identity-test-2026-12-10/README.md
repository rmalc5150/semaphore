# Sandbox identity-resolution test

m7i checked 48 frozen cases and passed 48. The cases cover exact source IDs, reviewed listing chains and targeted boundary checks. This is an integration test on known controls, not a population accuracy estimate.

- Re-read 11 exact committed originals. At their archive cutoffs there were no links from the new review. At the review cutoff, 10 linked to existing issuer UUIDs and one remained UEI-only.
- The expanded live RDS search covered five authoritative Sanofi names plus UEI, CAGE and West Virginia registration. None returned a matching Sanofi Pasteur / Sanofi Vaccines US UUID in the searched namespaces. The parent search did return registry rows, and the resolver did not use them as a substitute.
- Ascendis Pharma and Canon resolve by CIK to their existing issuer UUIDs. B3 A1SN34 and BMV CAJ N resolve to different, exchange-scoped listing keys. The instruments are separate ISIN keys. The legacy EODHD organization UUIDs were not reused as listing UUIDs.
- The typed graph contains the reviewed listing-to-instrument relations and source-backed underlying issuer relations. It does not assert current trading status. All of its new edges are excluded from the historical cutoffs.
- Hard negatives cover both same-name issuer/listing collisions, adjacent fund series, a wrong venue, missing venue, conflicting verified UUIDs, wrong entity type and identifier scope, the parent-company name, missing time and unanchored identifiers.
- No UUIDs were made or merged. RDS and Athena were not written, and the larger sandbox job was not started.

[Case results](case-results.csv) · [Typed graph](typed-evidence-graph.json) · [Sandbox bindings](sandbox-bindings.json)
