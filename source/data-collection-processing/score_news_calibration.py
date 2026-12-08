"""Score frozen document references separately from qualitative adjudication."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import re
from statistics import median
import unicodedata

from news_isic_benchmark import numbered_passages, read
from news_joint_model import SHARED_ENTITY_TYPES


def key(value):
    return ' '.join(unicodedata.normalize('NFKC',value).casefold().replace('’',"'").split())


def split(value, delim=';'):
    return value.split(delim) if value and value!='-' else []


def spreadsheet_value(value):
    if isinstance(value,str) and len(value.strip())>1 and value.lstrip()[:1] in ('=','+','-','@'):
        return "'"+value
    return value


def refmap(path):
    with path.open(newline='',encoding='utf-8') as f:
        rows=list(csv.DictReader(f,delimiter='\t'))
    result={x['id']:x for x in rows}
    if len(result)!=len(rows):
        raise ValueError('duplicate review IDs')
    return result


def exact_entity_target(name, body):
    # Match Latin name boundaries but allow unsegmented CJK text.
    a=r'(?<![a-z0-9_])' if name[0].isascii() and name[0].isalnum() else ''
    z=r'(?![a-z0-9_])' if name[-1].isascii() and name[-1].isalnum() else ''
    return bool(re.search(a+re.escape(key(name))+z,key(body)))


def verify(article, gold):
    passages=numbered_passages(article)
    ids=set(passages)
    for col in ('industry_passages','tone_passages'):
        if not set(split(gold[col])) <= ids:
            raise ValueError(f'bad reviewed {col} for {gold["id"]}')
    for record in split(gold['secondary']):
        _,_,acceptable=record.split(':')
        if not set(acceptable.split(',')) <= ids:
            raise ValueError(f'bad secondary passages for {gold["id"]}')
    for target in split(gold['entity_targets']):
        names,kind=target.split('~')
        if kind not in SHARED_ENTITY_TYPES or not any(
                exact_entity_target(n,p['text']) for n in names.split('/') for p in passages.values()):
            raise ValueError(f'missing reviewed entity {target!r} for {gold["id"]}')


def grade(article, gold, data):
    out=data['result']; p=out.get('industry',{})
    sec=out.get('secondary',[])
    sem=out.get('semiotics',{})
    tc=sem.get('tone',{})
    entities=out.get('entities',{}).get('accepted',[])
    parts=numbered_passages(article)
    k=gold['id']
    if data['observation_id'][4:12]!=k or article['artifact_sha256']!=data['artifact_sha256']:
        raise ValueError('review/inference mismatch')
    def evidence_exact(proof, expected=None):
        if not proof or proof.get('artifact_sha256')!=article['artifact_sha256']:
            return False
        passage=parts.get(proof.get('passage_id'))
        if not passage:
            return False
        loc=proof['locator']; base=passage['locator']
        i=loc['extracted_char_start']-base['extracted_char_start']
        j=loc['extracted_char_end']-base['extracted_char_start']
        return (loc.get('path')==base.get('path') and 0<=i<j<=len(passage['text'])
                and proof['quote_original']==passage['text'][i:j]
                and (expected is None or proof['quote_original']==expected))
    model_proofs=[x['evidence'] for x in (p,*sem.values(),*(r['industry'] for r in sec)) if x.get('evidence')]
    invalid_proofs=sum(not evidence_exact(v) for v in model_proofs)+sum(
        not evidence_exact(x.get('evidence'),x['surface_text']) for x in entities)
    valid=p.get('model_status')=='anchored_candidate'
    primary=p.get('candidate_section','') if valid else ''
    abstain=p.get('model_status')=='abstained'
    want=gold['primary']!='-'
    pm=(primary in split(gold['primary'],'|') if want else abstain)
    scope=p.get('candidate_scope', 'abstain' if abstain else '')
    proof=p.get('evidence',{}).get('passage_id','')
    scope_ok=pm and scope in split(gold['scope'],'|')
    anchor_ok=scope_ok and (abstain or proof in split(gold['industry_passages']))
    want_sec=[]
    for label in split(gold['secondary']):
        code,role,passages=label.split(':')
        acceptable=set(code.split('|'))
        if pm and len(acceptable)>1:
            acceptable.discard(primary)
        if acceptable:
            want_sec.append((acceptable,role,passages.split(',')))
    matches=[]
    label_matches=[]
    for row in sec:
        x=row['industry']
        s=x['candidate_section']
        role='actor' if x['candidate_scope']=='actor' else 'secondary_activity'
        xproof=x['evidence']['passage_id']
        if any(s in codes for codes,_,_ in want_sec):
            label_matches.append(s)
        if any(s in codes and role==r and xproof in pp for codes,r,pp in want_sec):
            matches.append(s)
    named={(key(e['surface_text']),e['entity_type'],e['entity_subtype']) for e in entities}
    expected=[]; covered=[]; type_error=[]; matched=set()
    for target in split(gold['entity_targets']):
        names,kind=target.split('~')
        expected.append(names.split('/')[0])
        t,st=SHARED_ENTITY_TYPES[kind]
        aliases=set(map(key,names.split('/')))
        hits={m for m in named if m[0] in aliases}
        typed={m for m in hits if m[1]==t and (m[2]==st or st is None)}
        if typed:
            covered.append(expected[-1]);matched|=typed
        elif hits:
            type_error.append(expected[-1])
    tone=tc.get('label','uncertain' if tc.get('status')=='abstained' else '')
    tok=tone in split(gold['tone'],'|')
    tpass=tc.get('evidence',{}).get('passage_id','')
    q=sem.get('thesis',{}); fr=sem.get('framing',{})
    focal=out.get('focal',{})
    return dict(id=k,variant=data['variant'],source=article['source_key'],headline=article['title'],
                expected_primary=gold['primary'],primary=primary,primary_status=p.get('model_status'),
                expected_scope=gold['scope'],scope=scope,industry_passage=proof,
                industry_original_excerpt=p.get('evidence',{}).get('quote_original',''),
                primary_match=pm,scope_match=scope_ok,anchored_primary_match=anchor_ok,
                expected_abstain=not want,correct_abstain=not want and abstain,
                false_content_on_abstain=not want and valid,
                primary_company_status=focal.get('status'),
                primary_company_ref=focal.get('reference'),
                primary_company_passage=focal.get('company_passage_id'),
                primary_model_reason=p.get('model_reason'),
                expected_secondary=gold['secondary'],actual_secondary=';'.join(
                    x['industry']['candidate_section']+':'+x['industry']['candidate_scope']+':'+
                    x['industry']['evidence']['passage_id'] for x in sec),
                secondary_expected=len(want_sec),secondary_actual=len(sec),
                secondary_section_hits=len(label_matches),secondary_grounded_hits=len(matches),
                entity_targets=len(expected),entity_targets_found=len(covered),entity_unique_emitted=len(named),
                entity_type_errors=len(type_error),entity_rejected=out.get('entities',{}).get('rejected',0),
                entity_hit=';'.join(covered),entity_missed=';'.join(x for x in expected if x not in covered),
                entity_output=';'.join(f"{e['surface_text']}~{e['entity_subtype'] or e['entity_type']}@{e['evidence']['passage_id']}"
                                       for e in entities),
                entity_extra_unique=len(named-matched),expected_tone=gold['tone'],tone=tone,tone_passage=tpass,
                tone_original_excerpt=tc.get('evidence',{}).get('quote_original',''),
                tone_match=tok,anchored_tone_match=tok and (tone=='uncertain' or tpass in split(gold['tone_passages'])),
                thesis=q.get('text',''),expected_thesis=gold['thesis_reference'],
                thesis_passage=q.get('evidence',{}).get('passage_id',''),thesis_status=q.get('status'),
                thesis_original_excerpt=q.get('evidence',{}).get('quote_original',''),
                framing=fr.get('text',''),expected_framing=gold['framing_reference'],
                framing_passage=fr.get('evidence',{}).get('passage_id',''),framing_status=fr.get('status'),
                framing_original_excerpt=fr.get('evidence',{}).get('quote_original',''),
                seconds=out.get('seconds',0),completion_calls=out.get('completion_calls',0),
                rejected_labels=json.dumps(out.get('rejected_labels',[]),ensure_ascii=False),
                evidence_integrity_failures=invalid_proofs,
                model_error=out.get('error',''))


def summarize(rows):
    counts=Counter()
    for r in rows:
        for col in ('primary_match','scope_match','anchored_primary_match','expected_abstain','correct_abstain',
                    'false_content_on_abstain','secondary_expected','secondary_actual','secondary_section_hits',
                    'secondary_grounded_hits','entity_targets','entity_targets_found','entity_unique_emitted',
                    'entity_type_errors','entity_rejected','entity_extra_unique','tone_match','anchored_tone_match',
                    'completion_calls','evidence_integrity_failures'):
            counts[col]+=r[col]
        for f in ('thesis','framing'):
            counts[f+'_anchored']+=r[f+'_status']=='anchored_candidate'
        counts['worker_errors']+=bool(r['model_error'])
    return {'articles':len(rows),**counts,'worker_median_seconds':round(median(r['seconds'] for r in rows),2)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('articles',type=Path)
    p.add_argument('review',type=Path)
    p.add_argument('--result',type=Path,action='append',default=[])
    p.add_argument('--output',type=Path)
    p.add_argument('--require-complete',action='store_true')
    a=p.parse_args()
    refs=refmap(a.review)
    originals={r['observation_id'][4:12]:r for r in read(a.articles)}
    if originals.keys()!=refs.keys():
        raise ValueError('review corpus coverage mismatch')
    for k in refs:
        verify(originals[k],refs[k])
    out=[]
    for run in a.result:
        inference=read(run)
        seen=set()
        for r in inference:
            k=r['observation_id'][4:12]
            if k in seen:
                raise ValueError('duplicate inference '+k)
            seen.add(k)
            out.append(grade(originals[k],refs[k],r))
        if a.require_complete and seen!=refs.keys():
            raise ValueError('incomplete result file '+str(run))
    if out:
        metrics={v:summarize([r for r in out if r['variant']==v]) for v in sorted({x['variant'] for x in out})}
        print(json.dumps(metrics,indent=2))
        if a.output:
            with a.output.open('w',newline='',encoding='utf-8') as f:
                w=csv.DictWriter(f,fieldnames=list(out[0]))
                w.writeheader()
                w.writerows({k:spreadsheet_value(v) for k,v in row.items()} for row in out)
            a.output.with_suffix('.metrics.json').write_text(json.dumps(metrics,indent=2)+'\n')
    else:
        print('Verified',len(refs),'source-reviewed references')


if __name__=='__main__':
    main()
