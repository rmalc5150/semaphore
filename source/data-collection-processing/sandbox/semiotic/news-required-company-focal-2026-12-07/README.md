# Named-company basis sandbox replay

This pilot reused the four [previously reviewed articles](reviewed-reference.csv). The first [full two-pass diagnostic](article-results.csv) exposed two gaps. A translated company name could bypass the original-spelling check, and a wrong mention reference could block a company whose name was independently visible in the source.

The revised basis-first check (`news-shared-entity-passes@1.2.0`) was deployed on the sandbox worker. The [focused ISIC replay](company-basis-replay.csv) reused the same original article bodies and the previous 15 source-backed semiotic mentions. No semiotic calls or reference labels were changed in this replay. The experiment uses the same grounding and hold logic as the enabled shared-entity route.

- **Boji Medicine (博济医药)** was correctly cited by its original written name at `P1-S1` for the N proposal. The model's mismatched mention reference was ignored and the verified name span was staged as a missing mention.
- **3M** was found in `P2-S2` for the C manufacturing proposal. Here too the supplied reference did not match, and the original name was staged rather than attached to an unrelated entity.
- **Tower Semiconductor** was held because the rationale named an inventory organization but the answer provided no original company basis. The hold did not convert the incorrect L proposal into an actor classification.
- **Robotics Startup Radar** returned an activity-only K proposal and no focal name. The reviewed decision was source fallback, so the change did not fix editorial-focus or fallback judgment.

The [sandbox intake export](focused-entity-intake.csv) contains 17 unresolved evidence-backed mentions, up from 15, with the two additions marked `isic_focal_gap`. No canonical UUID or production classification changed. The measured section-and-scope or abstention count remained two of four. Automated tests cover a matching reference, wrong-pointer repair, exact original name validation, and holding an unsupported company rationale.
