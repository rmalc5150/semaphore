# What the entity readout shows

The calibrated variant retrieves 47 of the 78 typed targets, compared with 40 before calibration. It also shows more wrong types on reviewed targets, 8 versus 4. There were 17 responses that reached the eight-mention request cap, compared with 16 before calibration. Those caps do not prove that an output exhausted the useful named entities in the article.

| Example | Useful difference | Remaining graph consequence |
| --- | --- | --- |
| Dream API original in Chinese | Correctly recovered Dream Labs, 觅蜂科技, Dream API and Dream-1. The baseline only matched Dream API with the expected type. | One strong result for original-script names and the distinction between companies and products. |
| ABB Robotics and SoftBank acquisition block | Retrieved both transaction parties. | All seven retained mentions were versions or occurrences of the same two names. The regulatory authority was missed. Mention frequency should not crowd out a participant or imply additional graph nodes. |
| SOXX holdings change | Both runs saw the fund name as a surface span. | The baseline labeled the fund as a company, and round three called it an organization and AMD a product. Use distinct types for fund instruments, listings, and issuers. The thesis also confused larger existing positions with new positions. |
| Percepto and Axion | Matched all five reviewed entities, compared with three at baseline. | Mentions still require registry resolution and evidence for any proposed role or relationship. |

The next entity test should score role coverage and distinct referents before optional repeats. Keep all supporting mention locations as evidence, without counting repeated mentions as additional distinct identities. Also audit the types of market instruments, agencies, trials and products independently. We have not measured exhaustive entity precision against an independently adjudicated corpus.
