"""Grade the two tracks against reviewed originals. Missing candidates never get credit."""
import argparse,csv,json
from collections import Counter
from pathlib import Path

from news_agent_paragraph import artifact_key,exact_surface
from news_isic_benchmark import read,numbered_passages
from score_news_calibration import spreadsheet_value


def lookup(path):
    with path.open(encoding='utf8',newline='') as f:
        rows=list(csv.DictReader(f,delimiter='\t'))
    refs={r['id']:r for r in rows}
    if len(refs)!=len(rows):raise ValueError('duplicate_reference_id')
    return refs


def paragraphs(ids):
    return sorted({int(x.split('-')[0].removeprefix('P')) for x in ids if x and x!='-'})


def subject_grade(result, ref):
    possible={artifact_key(n) for n in ref['names'].split('|')}
    approved=set(ref['subject_passages'].split(';'))
    matched=[a for a in result['agents'] if artifact_key(a['surface_text']) in possible]
    grounded=[a for a in matched if a['evidence']['passage_id'] in approved]
    tones=set(ref['tone'].split('|'))-{'uncertain'}
    tone_hits=[a for a in grounded if a['tone']['label'] in tones and a['tone'].get('evidence')]
    thesis=[a for a in grounded if a['thesis'].get('text')]
    return {'target_present':ref['names']!='-','target_retrieved':bool(matched),'target_grounded':bool(grounded),
        'target_grounded_by_ud':any(a['subject_span'] for a in grounded),
        'tone_eligible':bool(tones and ref['names']!='-'),'tone_match':bool(tone_hits),
        'target_thesis_candidate':bool(thesis), 'target_name':ref['names'],'target_tone':ref['tone'],
        'reference_subject_passages':ref['subject_passages'],'reference_thesis':ref['agent_thesis'],
        'agent_outputs':json.dumps(result['agents'],ensure_ascii=False),
        'named_entities':json.dumps(result['entity_candidates'],ensure_ascii=False),
        'rejected_agents':json.dumps(result['rejected_agents'],ensure_ascii=False),
        'language':result['language'],'inference_status':result['inference_status'],
        'submitted':len(result['submitted_passages']),'original_passages':result['original_passage_count']}


def isic_grade(result,ref):
    codes=set(ref['primary'].split('|'))-{'-'}
    pp=set(ref['primary_paragraphs'])
    p=result['primary']
    match=bool(p and p['section'] in codes or not codes and p is None)
    grounded=match and (p is None or any(q['paragraph'] in pp for q in p['evidence']))
    secondary=[(set(c.split('|')),set(loc)) for c,loc in ref['secondary']]
    if p and match:
        secondary=[(cs-{p['section']},loc) for cs,loc in secondary if cs-{p['section']}]
    elif not match and len(secondary)==2 and all(len(c)==1 for c,_ in secondary) and set.union(*(c for c,_ in secondary))==codes:
        # The two rows encode alternative ordering, not two expected secondaries.
        secondary=[(codes,secondary[0][1]|secondary[1][1])]
    impacts=[(s['section'],{q['paragraph'] for q in s['evidence']}) for s in result['secondary']]
    used=set()
    for code,loc in impacts:
        for i,(cs,expected) in enumerate(secondary):
            if i not in used and code in cs and loc & expected:
                used.add(i);break
    return {'primary_match':match,'grounded_primary_match':grounded,'expected_abstain':not codes,
        'valid_abstain':not codes and p is None,'content_when_abstain_expected':not codes and p is not None,
        'expected_primary':ref['primary'],'predicted_primary':p['section'] if p else '',
        'primary_votes':p['votes'] if p else 0,'tie_on_raw_frequency':bool(result.get('tie_on_raw_frequency')),
        'secondary_expected':len(secondary),'secondary_emitted':len(impacts),'grounded_secondary_matches':len(used),
        'predicted_secondary':';'.join(s['section'] for s in result['secondary']),
        'numbered_paragraphs':len(result['paragraph_votes']),
        'paragraphs_counted':sum(bool(q['vote']) for q in result['paragraph_votes']),
        'ranked':json.dumps(result['ranked'],ensure_ascii=False)}


def isic_refs(path,split):
    if split=='development':
        raw=lookup(path/'prior-development-reference.tsv')
        return {k:{'primary':v['primary'],'primary_paragraphs':paragraphs(v['industry_passages'].split(';')),
            'secondary':[(s.split(':')[0],paragraphs(s.split(':')[2].split(','))) for s in
                         v['secondary'].split(';') if s!='-']} for k,v in raw.items()}
    raw=lookup(path/'isic-holdout-reference.tsv')
    return {k:{'primary':v['primary'],'primary_paragraphs':[int(x) for x in v['primary_paragraphs'].split(';') if x!='-'],
           'secondary':[(s.split(':')[0],[int(k) for k in s.split(':')[1].split(',')]) for s in
                        v['secondary'].split(';') if s!='-']} for k,v in raw.items()}


def verified_refs(folder,split,track,articles):
    refs=lookup(folder/'agent-reference.tsv') if track=='agent' else isic_refs(folder,split)
    for k,article in articles.items():
        r=refs[k];ps=numbered_passages(article)
        if track=='agent':
            ids=set(r['subject_passages'].split(';'))-{'-'}
            if set(r['names'].split('|'))!={'-'} and (not ids<=ps.keys() or not any(
                    exact_surface(n,ps[i]['text']) for n in r['names'].split('|') for i in ids)):
                raise ValueError('review_passage_or_name_not_in_original:'+k)
        else:
            accepted={v['paragraph'] for v in ps.values()}
            if not set(r['primary_paragraphs'])<=accepted or any(not set(pp)<=accepted for _,pp in r['secondary']):
                raise ValueError('review_paragraph_outside_original:'+k)
    return refs


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    p.add_argument('split',choices=['development','holdout'])
    p.add_argument('track',choices=['agent','isic'])
    p.add_argument('--run',type=Path,action='append',default=[])
    p.add_argument('--csv',type=Path)
    p.add_argument('--partial',action='store_true')
    a=p.parse_args()
    originals={r['observation_id'][4:12]:r for r in read(a.folder/(a.split+'.jsonl'))}
    ref=verified_refs(a.folder,a.split,a.track,originals)
    if not a.run:
        print('Verified',len(originals),a.track,'references')
        return
    used=[]
    metrics={}
    for f in a.run:
        rows=read(f)
        obs={r['observation_id'][4:12] for r in rows}
        if len(obs)!=len(rows) or not obs<=originals.keys() or (not a.partial and obs!=originals.keys()):
            raise ValueError('run_coverage_does_not_match_frozen_originals')
        grade=subject_grade if a.track=='agent' else isic_grade
        summary=Counter()
        for r in rows:
            k=r['observation_id'][4:12]
            if r['artifact_sha256']!=originals[k]['artifact_sha256'] or r['track']!=a.track:
                raise ValueError('row_provenance_mismatch')
            d=grade(r['result'],ref[k])
            used.append({'variant':r['variant'],'id':k,'title':originals[k]['title'],**d})
            for key,val in d.items():
                if isinstance(val,(int,bool)):
                    summary[key]+=val
            if a.track=='agent':summary['llm_accepted_responses']+=int(d['inference_status']=='inferred')
        metrics[rows[0]['variant']]={'articles':len(rows),**summary}
    if a.csv:
        with a.csv.open('w',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(used[0]))
            writer.writeheader()
            writer.writerows({k:spreadsheet_value(v) for k,v in x.items()} for x in used)
        a.csv.with_suffix('.metrics.json').write_text(json.dumps(metrics,indent=2)+'\n')
    print(json.dumps(metrics,indent=2))


if __name__=='__main__':
    main()
