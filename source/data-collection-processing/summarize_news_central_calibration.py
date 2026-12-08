"""Write the final review table only after both frozen news cohorts have been scored."""
from argparse import ArgumentParser
from pathlib import Path
import json

def table(d):
    base=d['paragraph_vote_baseline']
    r=['| Policy | Grounded ISIC primary | Supported secondary | Source fallback | Typed entity hits | Speaker + voice | Speaker + voice + target | Clear non-neutral tone |',
       '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
       f"| Previous paragraph votes | {base['grounded_primary_match']}/{base['articles']} | "
       f"{base['grounded_secondary_matches']}/{base['secondary_expected']} | — | — | — | — | — |"]
    labels={'1':'1. Lead + activity','2':'2. Full body + ISIC notes','3':'3. Rerank + evidence checks'}
    for key,label in labels.items():
        x=d[key]
        size=x['articles']
        r.append(f"| {label} | {x['grounded_primary_correct']}/{size} | "
                 f"{x['secondary_correct_grounded']}/{x['secondary_expected']} | {x['source_fallbacks']}/{size} | "
                 f"{x['typed_grounded_hits']}/{x['entity_targets']} | "
                 f"{x['speaker_and_voice_hits']}/{x['declaration_targets']} | "
                 f"{x['speaker_voice_and_target_hits']}/{x['declaration_targets']} | "
                 f"{x['grounded_nonneutral_hits']}/{x['eligible_nonneutral_targets']} |")
    return '\n'.join(r)

def main():
    p=ArgumentParser(description=__doc__);p.add_argument('directory',type=Path);a=p.parse_args()
    text=['# Three-round central-activity calibration','']
    for split,n in [('development',50),('holdout',20)]:
        d=json.loads((a.directory/(split+'-metrics.json')).read_text())
        if any(d[k]['articles']!=n for k in ('paragraph_vote_baseline','1','2','3')):
            raise ValueError('incomplete frozen split')
        text+=['## '+('Fresh 20 articles' if split=='holdout' else 'Development 50 articles'),'',
               table(d),'']
        x=d['3']
        b=d['paragraph_vote_baseline']
        text+=[f"The plain reranker before the explicit trade check produced {x['raw_rerank_grounded_primary_correct']} "
               f"grounded primary matches. The check fired {x['explicit_trade_checks']} times. "
               f"The final configuration had {x['grounded_primary_correct']-b['grounded_primary_match']:+d} grounded "
               f"primary matches compared with paragraph voting in this cohort.",
               '',
               f"Round 3 read {x['passages_read']} of {x['passages_total']} numbered passages successfully. "
               f"It emitted {x['registry_links']} exact RDS identity mention links, {x['company_registry_links']} "
               f"exact Company Universe links, and {x['registry_fallbacks']} eligible actor ISIC fallbacks.",
               '',
               f"[Articles and ISIC evidence]({split}-articles.csv) · [Entity mentions]({split}-entities.csv) · "
               f"[Declarations and tone]({split}-declarations.csv)",'']
    text+=['The independent tracks are diagnostics against selected, reviewed original evidence. '
           'Typed-entity scores are target recall, not an exhaustive entity precision estimate. '
           'Declaration matches measure speaker, voice, target, and tone against selected witnesses. '
           'They do not establish factual truth or certify every translated proposition. '
           'A source fallback is routing metadata and never counts as a correct content label.',
           '', '[Method and file guide](README.md) · [RDS migration receipt](rds-industry-assertion-migration.json)','']
    target=a.directory/'CALIBRATION-RESULTS.md'
    tmp=target.with_suffix('.tmp')
    tmp.write_text('\n'.join(text),encoding='utf-8')
    tmp.replace(target)
    print(target)
if __name__=='__main__':main()
