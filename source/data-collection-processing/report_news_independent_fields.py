"""Score separate ISIC, exact-span entity, declaration and tone tests."""
from argparse import ArgumentParser
from collections import Counter,defaultdict
import csv
import json
from pathlib import Path
import re
from statistics import median

from news_agent_paragraph import artifact_key, exact_surface, grouped_paragraphs
from news_independent_fields import TONES, html_boundary, ref
from news_isic_benchmark import read
from score_news_calibration import spreadsheet_value

THRESHOLD=.50
TONE_CLEAR=TONES[:-1]

def tsv(p):
    with p.open(newline='',encoding='utf-8') as f:return list(csv.DictReader(f,delimiter='\t'))

def many(s):return {artifact_key(v) for v in s.split('|') if v!='-'}
def pars(s):return {int(v) for v in s.split(',') if v!='-'}
def flag(n,d):return round(n/d,4) if d else None
def f1(tp,fp,fn):
    return {'tp':tp,'fp':fp,'fn':fn,'precision':flag(tp,tp+fp),'recall':flag(tp,tp+fn),'f1':flag(2*tp,2*tp+fp+fn)}
def metrics(name,pred,gold):
    return {'name':name,**f1(len(pred&gold),len(pred-gold),len(gold-pred))}
def exact_key(m):return tuple(m[k] for k in ('paragraph','start','end','type'))
def ml(x):return re.sub(r'\s+',' ',x.casefold()).strip()
def paragraph_id(p):return int(p.split('-')[0][1:]) if isinstance(p,str) and p.startswith('P') else None
def related(a,b):
    a,b=artifact_key(a),artifact_key(b)
    return bool(a and b and (a==b or min(len(a),len(b))>=5 and (a in b or b in a)))

def verify(full,subset,track):
    if len(subset)!=len(full) or {r['id']:r['artifact_sha256'] for r in subset}!={k:r['artifact_sha256'] for k,r in full.items()}:
        raise ValueError('missing_or_changed_original')
    for row in subset:
        if row['track']!=track or row['observation_id']!=full[row['id']]['observation_id']:raise ValueError('unexpected_result')

def isic_scores(root,docs,out):
    refs={r['id']:r for r in tsv(root/'isic-reference.tsv')}
    rows=[]
    metrics={}
    for lane in ('oracle','raw'):
        m=Counter()
        for r in out:
            k=r['id'];d=docs[k];ref_=refs[k];x=r[lane]
            codes=set(ref_['primary'].split('|'))-{'-'}
            correct_proof=paragraph_id(x.get('p')) in pars(ref_['evidence'])
            m.update({'articles':1,'classifiable':bool(codes),'no_content_expected':not codes,
                'definitions_top5':bool(codes&set(x.get('definitions_top5',[]))),
                'hybrid_top5':bool(codes&set(x.get('hybrid_top5',[]))),
                'model_correct':x.get('model_section') in codes,
                'grounded_correct':x.get('grounded_section') in codes and correct_proof,
                'correct_section_given_hybrid':x.get('model_section') in codes and bool(codes&set(x.get('hybrid_top5',[]))),
                'reached_reviewed_evidence':bool(pars(ref_['evidence'])&{paragraph_id(v) for v in x.get('packet',[])}),
                'valid_content_abstain':not codes and not x.get('grounded_section') and x.get('audit',{}).get('status')=='ok',
                'explicit_content_abstain':not codes and x.get('raw',{}).get('k')=='-',
                'wrong_content_on_no_content':not codes and bool(x.get('grounded_section')),
                'call_failures':x.get('audit',{}).get('status')!='ok',
                'source_route_needed':not x.get('grounded_section'),
                'qualified_actor_action_object':bool(x.get('parts'))})
            primary=x.get('grounded_section')
            refs2={s.split(':')[0]:pars(s.split(':')[1]) for s in ref_['secondary'].split(';') if ':' in s}
            pred2=x.get('secondary',[])
            m['secondary_expected']+=len(refs2.keys()-{primary})
            m['secondary_emitted']+=len(pred2)
            m['secondary_grounded_correct']+=len({y['k'] for y in pred2 if y['k']!=primary
                                                      and paragraph_id(y['p']) in refs2.get(y['k'],set())})
            rows.append({'id':k,'title':d['title'],'lane':lane,'expected':ref_['primary'],'reviewed_proof':ref_['evidence'],
                         'proof_read':','.join(x.get('packet',[])),'definitions_top5':' '.join(x.get('definitions_top5',[])),
                         'hybrid_top5':' '.join(x.get('hybrid_top5',[])), 'model_section':x.get('model_section'),
                         'grounded_section':x.get('grounded_section'),'selected_passage':x.get('p'),
                         'grounded_correct':x.get('grounded_section') in codes and correct_proof,
                         'source_route_needed':not x.get('grounded_section'),'expected_secondary':ref_['secondary'],
                         'pred_secondary':json.dumps(pred2),'reason':ref_['reason'],'audit':json.dumps(x.get('audit',{}))})
        metrics[lane]=dict(m)|{'grounded_accuracy':flag(m['grounded_correct'],m['classifiable']),
               'chooser_correct_given_top5':flag(m['correct_section_given_hybrid'],m['hybrid_top5'])}
    return metrics,rows

def entity_scores(root,docs,out):
    gold=json.loads((root/'entity-reference.json').read_text())
    support=json.loads((root/'entity-supplements.json').read_text())
    cols=[]; stats={}; role=Counter()
    for kind in ('exact_ner','with_supplements'):
        whole_p=set();whole_g=set(); per=defaultdict(lambda:[set(),set()])
        for rr in out:
            k=rr['id'];article=docs[k]; raws={p['id']:p['text'] for p in article['paragraphs']}
            inferred=[r for r in rr['extraction']['mentions'] if r['score']>=THRESHOLD]
            added=[x for x in support.get(k,[])]
            if kind=='with_supplements':
                # A verified spelling or source field can add a mention, but
                # does not infer an identity or replace a bigger model span.
                occupied={(m['paragraph'],i) for m in inferred for i in range(m['start'],m['end'])}
                for x in added:
                    span={(x['paragraph'],i) for i in range(x['start'],x['end'])}
                    if not (span&occupied):inferred.append(x);occupied|=span
            rmap={}
            for x in inferred:
                if raws[x['paragraph']][x['start']:x['end']]!=x['text']:raise ValueError('unreconstructible_mention')
                rmap[exact_key(x)]=x
            gmap={exact_key(m):m for m in gold[k]['mentions']}
            lang='zh' if re.search('[\u3400-\u9fff]',article['title'][:20]) else 'en'
            for key in rmap.keys()|gmap.keys():
                row=rmap.get(key) or gmap[key]
                result='tp' if key in rmap and key in gmap else 'fp' if key in rmap else 'fn'
                cols.append({'id':k,'lane':kind,'result':result,'paragraph':row['paragraph'],'span':row['text'],
                             'start':row['start'],'end':row['end'],'type':row['type'],'origin':row.get('origin','review')})
            whole_p.update((k,*key) for key in rmap);whole_g.update((k,*key) for key in gmap)
            per[lang][0].update((k,*key) for key in rmap);per[lang][1].update((k,*key) for key in gmap)
            if kind=='with_supplements':
                role_result=rr['gold_input_roles'].get('labels',{})
                for i,g in enumerate(gold[k]['roles'],1):
                    pred=role_result.get(f'M{i}')
                    role.update({'total':1,'labeled':bool(pred),'correct':pred in g['gold_role'].split('|'),
                                 'correct_and_found_by_ner':pred in g['gold_role'].split('|') and exact_key(g) in rmap})
        stats[kind]=metrics(kind,whole_p,whole_g)|{'by_language':{k:metrics(k,*v) for k,v in per.items()}}
    stats['roles']={**dict(role),'accuracy_with_correct_mentions':flag(role['correct'],role['total']),
                   'with_mention_detection':flag(role['correct_and_found_by_ner'],role['total'])}
    stats['articles']=len(out)
    return stats,cols

def strict_matches(doc,preds,refs,*,check_status=True):
    # Match a record once. Exact original anchor is necessary but more than
    # an isolated favorable adjective: status, speaker and voice must agree.
    used=set();match={}
    for i,pr in enumerate(preds):
        if not pr.get('q'):continue
        for j,g in enumerate(refs):
            if j in used or paragraph_id(pr['i']) not in pars(g['paragraphs']):continue
            if pr['m'] not in g['voice'].split('|') or (check_status and pr['z'] not in g['status'].split('|')):continue
            if not any(related(pr['s'],s) for s in g['speaker'].split('|')):continue
            if not any(ml(s) in ml(pr['q']) for s in g['anchor'].split('|')):continue
            match[i]=j;used.add(j);break
    return match

def tone_metrics(rows):
    g=Counter((x['gold'],x['pred']) for x in rows)
    per={}
    always={}
    for k in TONE_CLEAR:
        true=sum(n for (gold,_),n in g.items() if gold==k)
        false=sum(n for (gold,_),n in g.items() if gold!=k)
        if not true and not any(n for (gold,p),n in g.items() if p==k):continue
        tp=g[k,k]
        per[k]=f1(tp,sum(n for (gold,p),n in g.items() if gold!=k and p==k),true-tp)|{'support':true}
        always[k]=f1(true,false,0) if k=='neutral' else f1(0,0,true)
    # Do not average an unrepresented class as if it was evaluated.
    present=[k for k,v in per.items() if v['support']]
    return {'cases':len(rows),'macro_f1':round(sum(per[k]['f1'] or 0 for k in present)/len(present),4) if present else None,
            'always_neutral_macro_f1':round(sum(always[k]['f1'] or 0 for k in present)/len(present),4) if present else None,
            'not_represented':[k for k in TONE_CLEAR if k not in present],'per_class':per,'uncertain':sum(n for (_,p),n in g.items() if p=='uncertain')}

def claim_tone_scores(root,docs,out):
    refs=defaultdict(list)
    for r in tsv(root/'declarations-reference.tsv'):refs[r['id']].append(r)
    pt=json.loads((root/'tone-reference.json').read_text())
    tone_oracle=[];tone_e2e=[];claim_rows=[]; m={}
    audit_path=root/'declaration-adjudication.json'
    audit=json.loads(audit_path.read_text()) if audit_path.exists() else {}
    audit_used=set()
    for lane,field in [('raw','declarations'),('reviewed','reviewed_evidence_declarations')]:
        c=Counter()
        for r in out:
            k=r['id']; row=r[field]
            if row is None:continue
            g=[x for x in refs[k] if x['paragraphs']!='-']
            p=row['predictions']
            hits=strict_matches(docs[k],p,g)
            before_status=strict_matches(docs[k],p,g,check_status=False)
            rule=f'{lane}:{k}'
            if rule in audit:
                override={int(i):int(j) for i,j in audit[rule].items()}
                if not override.keys()<=set(range(len(p))) or not set(override.values())<=set(range(len(g))) or len(set(override.values()))!=len(override):raise ValueError(rule)
                hits=override;audit_used.add(rule)
            found=set(hits.values())
            selected={paragraph_id(s) for s in row['candidates']}
            c.update({'articles':1,'gold_records':len(g),'pred_records':len(p),'tp':len(hits),'fp':len(p)-len(hits),
                      'fn':len(g)-len(hits),'neg_articles':not g,'correct_negative':not g and not p,
                      'gold_proof_in_candidate_packets':sum(bool(pars(x['paragraphs'])&selected) for x in g),
                      'speaker_voice_claim_hits_before_status':len(before_status),
                      'call_failures':row['audit']['status']=='failed'})
            for i,pr in enumerate(p):
                match=hits.get(i)
                claim_rows.append({'id':k,'lane':lane,'index':i,'passage':pr['i'],'voice':pr['m'],
                      'speaker':pr['s'],'target':pr['t'],'status':pr['z'],'proposition':pr['q'],'match':match,
                      'missed_or_open_gold':json.dumps([x['anchor'] for j,x in enumerate(g) if j not in found],ensure_ascii=False)})
            if lane=='raw':
                for j,x in enumerate(g):
                    i=next((i for i,n in hits.items() if n==j),None)
                    target_ok=i is not None and any(related(p[i]['t'],s) for s in x['target'].split('|'))
                    val=r['raw_input_tone']['values'].get(f'T{(i or 0)+1}',{})
                    tone_e2e.append({'id':k,'gold':x['tone'],'pred':val.get('k','uncertain') if target_ok else 'uncertain',
                                     'included_declaration_and_target':target_ok,'original_cue':val.get('w') if target_ok else ''})
                for i,x in enumerate(pt.get(k,[])):
                    v=r['gold_input_tone']['values'].get(f'T{i+1}',{})
                    tone_oracle.append({'id':k,'gold':x['tone'],'pred':v.get('k','uncertain'),'original_cue':v.get('w'),
                                        'reviewed_anchor':x['anchor']})
        m[lane]=dict(c)|f1(c['tp'],c['fp'],c['fn'])
    if set(audit)!=audit_used:raise ValueError('unused adjudication record')
    return m,{'reviewed':tone_metrics(tone_oracle),'raw':tone_metrics(tone_e2e)},claim_rows,tone_oracle,tone_e2e

def output_csv(p,rows):
    if not rows:return
    with p.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        w.writerows({k:spreadsheet_value(v) for k,v in r.items()} for r in rows)

def main():
    a=ArgumentParser(description=__doc__);a.add_argument('output',type=Path)
    a.add_argument('--only',choices=['isic','entities','declarations'])
    p=a.parse_args()
    root=p.output
    corpus={ref(x):x for x in read(root/'fresh.jsonl')}
    ecorpus={ref(x):x for x in read(root/'entity-panel.jsonl')} if (root/'entity-panel.jsonl').exists() else {}
    methods={}
    for track in ('isic','entities','declarations'):
        if p.only and p.only!=track:continue
        traits=read(root/(track+'-run.jsonl')); docs=ecorpus if track=='entities' else corpus
        verify(docs,traits,track)
        durations=sorted(r['seconds'] for r in traits)
        methods[track]={'worker_median_per_article_s':median(durations),
                        'worker_p95_per_article_s':durations[(len(durations)*95+99)//100-1]}
        if track=='isic':
            m,rows=isic_scores(root,docs,traits);output_csv(root/'isic-scored.csv',rows);methods['isic']|=m
        elif track=='entities':
            m,rows=entity_scores(root,docs,traits);output_csv(root/'entities-scored.csv',rows);methods['entities']|=m
        else:
            claims,tone,cr,tr,te=claim_tone_scores(root,docs,traits)
            output_csv(root/'declarations-scored.csv',cr);output_csv(root/'tone-reviewed-scored.csv',tr)
            output_csv(root/'tone-raw-scored.csv',te)
            methods['declarations']|=claims;methods['tone']=tone
    name=p.only+'-metrics.json' if p.only else 'metrics.json'
    (root/name).write_text(json.dumps(methods,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(methods,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
