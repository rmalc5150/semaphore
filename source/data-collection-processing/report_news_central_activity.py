"""Grade independent ISIC, entity and attribution targets; export traceable flat readouts."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path

from news_agent_paragraph import artifact_key, grouped_paragraphs
from news_isic_benchmark import read
from report_news_agent_study import isic_grade, isic_refs
from score_news_calibration import spreadsheet_value

def tsv(p):
    with p.open(newline='',encoding='utf-8') as f:return list(csv.DictReader(f,delimiter='\t'))

def keyed(rows,key=lambda r:r['id']):
    x={key(r):r for r in rows}
    if len(x)!=len(rows):raise ValueError('duplicate_key')
    return x

def choices(s):return {artifact_key(q) for q in s.split('|') if q and q!='-'}
def numbers(s):return {int(p) for p in s.split(',') if p!='-'}
def match(value,option):return artifact_key(value or '') in choices(option)

def grade_isic(i,acts,ref):
    prim=i['primary']; is_doc=prim['assignment_path']=='document_text'
    code=prim['section'] if is_doc else None
    possible=set(ref['primary'].split('|'))-{'-'}
    hit=bool(code in possible)
    grounded=bool(hit and prim['evidence']['paragraph'] in ref['primary_paragraphs'])
    expected=[(set(k.split('|'))-{code},set(pg)) for k,pg in ref['secondary']]
    expected=[(k,pg) for k,pg in expected if k]
    taken=set()
    for s in i['secondary']:
        for j,(candidate,pars) in enumerate(expected):
            if j not in taken and s['section'] in candidate and s['evidence']['paragraph'] in pars:
                taken.add(j);break
    available={(r['section'],a['evidence']['paragraph']) for a in acts
               for r in a['with_notes'][:5]+a['title_only'][:1]}
    return {'label_present':int(bool(prim['section'])),'eligible_for_content':int(bool(possible)),
            'content_primary_correct':int(hit),'grounded_primary_correct':int(grounded),
            'correct_content_abstain':int(not possible and not is_doc),'content_when_should_abstain':int(not possible and is_doc),
            'correct_grounded_or_abstain':int(grounded or not possible and not is_doc),
            'source_fallbacks':int(prim['assignment_path']=='source_registry'),
            'registry_fallbacks':int(prim['assignment_path']=='entity_registry'),
            'grounded_isic_candidate_in_e5':int(any(c in possible and p in ref['primary_paragraphs'] for c,p in available)),
            'secondary_expected':len(expected),'secondary_emitted':len(i['secondary']),
            'secondary_correct_grounded':len(taken)}

def grade_entities(mentions,refs):
    stats=Counter()
    for r in refs:
        found=[m for m in mentions if match(m['surface_text'],r['name'])]
        typed=[m for m in found if m['entity_type'] in r['types'].split('|') and
               (r['paragraphs']=='-' or m['evidence']['paragraph'] in numbers(r['paragraphs']))]
        roles=[m for m in typed if set(m['roles'])&set(r['roles'].split('|'))] if r['roles']!='-' else []
        stats.update({'entity_targets':1,'entity_name_hits':bool(found),'typed_grounded_hits':bool(typed),
                      'entity_roles_reviewed':r['roles']!='-','entity_role_hits':bool(roles)})
    stats.update({'emitted_entity_mentions':len(mentions),'registry_links':sum(bool(m['registry'].get('entity_uuid')) for m in mentions),
                  'company_registry_links':sum(bool(m.get('company_registry')) for m in mentions),
                  'named_entity_later_window_hits':sum('inventory_pass' in m['stages'] and 'central_pass' not in m['stages'] for m in mentions)})
    return stats

def similar(a,b):
    aa,bb=artifact_key(a),artifact_key(b)
    return aa==bb or min(len(aa),len(bb))>=6 and (aa in bb or bb in aa)

def grade_declaration(items,ref):
    info=Counter({'declarations_emitted':len(items),'declared_non_neutral':sum(
                 x['tone']['label'] not in ('neutral','uncertain') for x in items),
                 'english_propositions':sum(bool(x.get('translation',{}).get('english')) for x in items),
                 'translated_propositions':sum(x.get('translation',{}).get('status')=='translated' for x in items)})
    if not ref:return info,[]
    def voice(x):
        return x['voice'] in ref['voice'].split('|')
    p=[x for x in items if x['evidence']['paragraph'] in numbers(ref['paragraphs'])]
    speaker=[x for x in p if (not x['speaker'] if ref['speaker']=='-' else
             bool(x['speaker'] and any(similar(x['speaker']['surface_text'],s)
                                       for s in ref['speaker'].split('|'))))]
    named=[x for x in speaker if voice(x)]
    target=[x for x in named if x['target'] and any(similar(x['target']['surface_text'],s) for s in ref['target'].split('|'))]
    status=[x for x in named if x['status'] in ref['status'].split('|')]
    tone=[x for x in target if x['tone']['evidence'] and x['tone']['label'] in ref['tone'].split('|')]
    clear_nonneutral=not (set(ref['tone'].split('|'))&{'neutral','uncertain'})
    info.update({'declaration_targets':1,'declaration_paragraph_hits':bool(p),'speaker_and_voice_hits':bool(named),
                 'speaker_voice_and_target_hits':bool(target),'speaker_voice_and_status_hits':bool(status),
                 'eligible_nonneutral_targets':clear_nonneutral,'grounded_tone_hits':bool(tone),
                 'grounded_nonneutral_hits':bool(tone and clear_nonneutral),
                 'always_neutral_tone_hits_same_targets':bool(target and 'neutral' in ref['tone'].split('|'))})
    return info,named

def check_evidence(o,pp,proof):
    if not proof:return
    src=pp[proof['passage_id']]
    loc=proof['locator']
    start=loc['extracted_char_start']-src['locator']['extracted_char_start']
    stop=loc['extracted_char_end']-src['locator']['extracted_char_start']
    if (proof['artifact_sha256']!=o['artifact_sha256'] or proof['paragraph']!=src['paragraph'] or
        loc.get('path')!=src['locator'].get('path') or not 0<=start<stop<=len(src['text']) or
        src['text'][start:stop]!=proof['quote_original']):
        raise ValueError(f"unreconstructible evidence {o['observation_id']} {proof['passage_id']}")
 
def verify(o,v):
    pp,_=grouped_paragraphs(o)
    seen=set()
    for a in v['activities']:
        check_evidence(o,pp,a['evidence'])
        for e in a['parts'].values():
            check_evidence(o,pp,e)
            if e['passage_id']!=a['evidence']['passage_id']:raise ValueError('detached_activity_parts')
    for a in [v['isic']['primary'],*v['isic']['secondary']]:
        if a['section'] in seen:raise ValueError('duplicate_ISIC_label')
        seen.add(a['section'])
        if a['assignment_path']=='document_text':
            if not a.get('evidence'):raise ValueError('content_without_evidence')
            check_evidence(o,pp,a['evidence'])
        elif a.get('evidence'):raise ValueError('fallback_misrepresented_as_content')
    if len(seen)>3:raise ValueError('more_than_three_ISIC')
    ids={r['mention_ref']:r for r in v['entity_mentions']}
    for a in ids.values():check_evidence(o,pp,a['evidence'])
    for d in v['declarations']:
        check_evidence(o,pp,d['evidence'])
        for k in ('speaker','target','tone'):
            if not d[k]:continue
            check_evidence(o,pp,d[k]['evidence'])
            if ref:=d[k].get('mention_ref'):
                if ids[ref]['evidence']!=d[k]['evidence']:raise ValueError('declaration_entity_evidence_conflict')
        if (d['voice']=='journalist_reporting')!= (d['speaker'] is None):
            raise ValueError('journalist_and_source_attribution_mixed')
        if d['tone']['label']!='uncertain' and (not d['target'] or not d['tone']['evidence']):
            raise ValueError('targetless_or_ungrounded_tone')

def write(p,rows):
    if not rows:return
    with p.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        w.writerows({k:spreadsheet_value(v) for k,v in r.items()} for r in rows)

def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('study',type=Path)
    p.add_argument('data',type=Path)
    p.add_argument('prior',type=Path)
    p.add_argument('split',choices=['development','holdout'])
    p.add_argument('--partial',action='store_true')
    p.add_argument('--pilot',action='store_true')
    a=p.parse_args()
    def short(r):return r['observation_id'][4:12]
    src=keyed(read(a.study/(a.split+'.jsonl')),short)
    raw=keyed(read(a.data),short)
    if not raw.keys()<=src.keys() or not a.partial and raw.keys()!=src.keys():
        raise ValueError('coverage_needs_frozen_cohort')
    if a.split=='development':
        ir=isic_refs(a.prior,'development')
        er=defaultdict(list)
        for line in tsv(a.prior/'prior-development-reference.tsv'):
            for target in filter(lambda t:'~' in t,line['entity_targets'].split(';')):
                name,kind=target.rsplit('~',1)
                er[line['id']].append({'name':name.replace('/','|'),'types':
                   {'company':'organization','ticker':'financial_listing'}.get(kind,kind),'paragraphs':'-','roles':'-'})
    else:
        ir={}
        for r in tsv(a.study/'holdout-isic-reference.tsv'):
            ir[r['id']]={'primary':r['primary'],'primary_paragraphs':numbers(r['paragraphs']),
                         'secondary':[(k,numbers(p)) for s in r['secondary'].split(';') if s!='-' for k,p in [s.split(':')]]}
        er=defaultdict(list)
        for r in tsv(a.study/'holdout-entities-reference.tsv'):er[r['id']].append(r)
    dr=keyed(tsv(a.study/(a.split+'-declarations-reference.tsv')))
    prior_base=a.prior/'development-isic-1-frequency.jsonl'
    baseline={r['observation_id'][4:12]:r['result'] for r in read(prior_base)} if a.split=='development' else {}
    out=defaultdict(list)
    stats=defaultdict(Counter)
    for oid,row in raw.items():
        o=src[oid]
        if row['observation_id']!=o['observation_id'] or row['artifact_sha256']!=o['artifact_sha256']:
            raise ValueError('outcomes_not_same_original')
        if freq:=row.get('paragraph_vote_baseline') or baseline.get(oid):
            score=isic_grade(freq,ir[oid])
            stats['paragraph_vote_baseline'].update({'articles':1,**{k:v for k,v in score.items()
                                                        if isinstance(v,(int,bool))}})
        for key,v in row['rounds'].items():
            verify(o,v)
            primary=v['isic']['primary']
            grade=grade_isic(v['isic'],v['activities'],ir[oid])
            if key=='3':
                uncorrected=primary.get('model_primary_before_check') or primary
                raw_grade=grade_isic({'primary':uncorrected,'secondary':[]},v['activities'],ir[oid])
                grade['explicit_trade_checks']=int(bool(primary.get('model_primary_before_check')))
                grade['raw_rerank_grounded_primary_correct']=raw_grade['grounded_primary_correct']
            e=grade_entities(v['entity_mentions'],er[oid])
            d,maybe=grade_declaration(v['declarations'],dr.get(oid))
            stats[key].update({'articles':1,**grade,**e,**d,
                               'passages_read':v['coverage']['passages_read'],
                               'passages_total':v['coverage']['passages_total'],
                               'scan_window_failures':v['coverage']['scan_window_failures'],
                               'activity_packets_failed':sum(w['status']!='ok' for w in row['audit'].get('activity',[])),
                               'has_qualified_activity':bool(v['activities']),
                               'has_closest_alternative_and_explanation':bool(primary.get('closest_alternative') and
                                   primary.get('reason') and key=='3')})
            act=next((x for x in v['activities'] if x['activity_id']==primary.get('activity_id')),{})
            common={'id':oid,'title':o['title'],'round':key,'original':o['url']}
            out['articles'].append({**common,'expected_primary':ir[oid]['primary'],'isic_primary':primary['section'],
              'primary_path':primary['assignment_path'],'primary_passage':primary.get('evidence',{}).get('passage_id'),
              'decision_method':primary.get('decision_method'),
              'raw_model_primary':(primary.get('model_primary_before_check') or {}).get('section'),
              'actor':act.get('actor'),'action':act.get('action'),'object':act.get('object'),
              'closest_alternative':primary.get('closest_alternative'),'why':primary.get('reason'),
              'evidence_original':primary.get('evidence',{}).get('quote_original'),
              'secondary':json.dumps(v['isic']['secondary'],ensure_ascii=False),
              **grade,**e,**d,**v['coverage']})
            for x in v['entity_mentions']:
                out['entities'].append({**common,'surface_name':x['surface_text'],'type':x['entity_type'],
                   'roles':'|'.join(x['roles']),'entity_uuid':x['registry']['entity_uuid'],'registry_status':x['registry']['status'],
                   'company_id':(x.get('company_registry') or {}).get('company_id'),
                   'company_registry_release':(x.get('company_registry') or {}).get('registry_release'),
                   'passage':x['evidence']['passage_id'],'stages':'|'.join(x['stages']),
                   'raw_path':x['evidence']['locator'].get('path')})
            for x in v['declarations']:
                t=x.get('translation',{})
                out['declarations'].append({**common,'reference_target_proposition':dr.get(oid,{}).get('proposition'),
                   'reference_speaker_and_voice_match':x in maybe,'speaker':(x['speaker'] or {}).get('surface_text'),
                   'voice':x['voice'],'target':(x['target'] or {}).get('surface_text'),'status':x['status'],
                   'proposition_original':x['proposition_original'],'english':t.get('english'),
                   'translation_status':t.get('status'),'tone':x['tone']['label'],
                   'tone_wording':(x['tone']['evidence'] or {}).get('quote_original'),
                   'passage':x['evidence']['passage_id'],'original_passage':x['evidence']['quote_original']})
    prefix=a.split+('-pilot' if a.pilot else '')
    for k,v in out.items():write(a.study/(prefix+'-'+k+'.csv'),v)
    s={k:dict(v) for k,v in stats.items()}
    (a.study/(prefix+'-metrics.json')).write_text(json.dumps(s,indent=2)+'\n')
    print(json.dumps(s,indent=2))
if __name__=='__main__':main()
