# Replaying the calibration

Run only in the ME-01 sandbox. The exact article archive hashes and reference files are frozen separately for each cohort. Source originals, not discovery abstracts, were used. The two new input pools yielded 121 admitted rows from 200 committed records. Skips and unreadable originals were not scored. After exclusions and duplicate checks, 40 originals were assigned to development and 20 to the holdout.

Two stage outputs are retained. The first stage reads the original text for entity mentions, author tone, thesis and framing. Its mention inventory goes into the second stage for ISIC. These are candidate outputs. The focal, secondary, economic_guard, rejected_labels, and field evidence structures retain the provenance. A rule trace includes the model proposal before any deterministic change.

The baseline and first canary round used the regular one-slot sandbox endpoint. The next rounds and paired holdout used the same worker and weights, with a temporary three-slot loopback endpoint. No weights were fitted. Timing medians are not directly comparable across these runtime configurations. The runtime cap admits or skips the complete input. It does not silently truncate article passages.

- news_calibration.py replays the numbered original and verifies the pinned model checksum and artifact IDs.
- score_news_calibration.py verifies reviewed passage IDs, scores exact anchors and accepted role-aware labels, and writes article rows and counts.
- semantic-review-*.tsv keeps judgment of paraphrase meaning and proof separate from field presence and offset integrity.
- test_news_calibration.py covers attribution across split quotations, exact mentions, company evidence repair and the narrow article evidence guards.
- restore_news_calibration_worker.sh stops the temporary loopback process only while idle and restores the normal sandbox endpoint. It does not stop the EC2 instance.

An article can establish that something was reported, not that it independently happened. Do not publish these model interpretations as documented edges or merge canonical identity records from this experiment.
