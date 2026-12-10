"""Flat numbered-evidence readouts for reviewing the two sandbox tracks."""
from argparse import ArgumentParser
import csv
import json
from pathlib import Path

from news_isic_benchmark import numbered_passages,read
from score_news_calibration import spreadsheet_value


def export(path,rows):
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows({k:spreadsheet_value(v) for k,v in row.items()} for row in rows)


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('corpus',type=Path)
    p.add_argument('isic',type=Path)
    p.add_argument('agent',type=Path)
    p.add_argument('output',type=Path)
    a=p.parse_args()
    orig={r['observation_id']:r for r in read(a.corpus)}
    def common(r):
        art=orig[r['observation_id']]
        if art['artifact_sha256']!=r['artifact_sha256']:
            raise ValueError('evidence_artifact_mismatch')
        return {'observation_id':r['observation_id'],'title':art['title'],'url':art['url'],
                'artifact_sha256':art['artifact_sha256'],'variant':r['variant']}
    para=[]
    for r in read(a.isic):
        src=numbered_passages(orig[r['observation_id']])
        val=r['result']
        for q in val['paragraph_votes']:
            top=q['shortlist'][0]
            para.append({**common(r),'paragraph':q['paragraph'],'voted_section':q['vote'],'ignored_reason':q['not_counted_reason'],
                'activity_admitted':q.get('activity_admitted'),
                'activity_gate':json.dumps(q.get('activity_gate',[]),ensure_ascii=False),
                'top_section':top['section'],'relative_weight':top['relative_weight'],
                'passage_id':top['passage_id'],'evidence_text':src[top['passage_id']]['text'],
                'final_primary':(val['primary'] or {}).get('section'),
                'final_secondary':'|'.join(x['section'] for x in val['secondary'])})
    agents=[]
    for r in read(a.agent):
        result=r['result']
        for q in result['agents'] or [{}]:
            t=q.get('tone',{}); thesis=q.get('thesis',{}); proof=q.get('evidence',{})
            agents.append({**common(r),'language':result['language'],'agent_ref':q.get('agent_ref'),
                'agent':q.get('surface_text'),'entity_kind':q.get('entity_kind'),
                'entity_mention_ref':q.get('entity_mention_ref'),'predicate':q.get('predicate'),
                'grammatical_role':q.get('grammatical_role'),
                'subject_passage':proof.get('passage_id'),'subject_evidence':proof.get('quote_original'),
                'english_thesis':thesis.get('text'),'thesis_reason':thesis.get('reason'),
                'thesis_translation':json.dumps(thesis.get('translation',{}),ensure_ascii=False),
                'tone':t.get('label'),'tone_passage':t.get('evidence',{}).get('passage_id'),
                'tone_evidence':t.get('evidence',{}).get('quote_original'),'tone_missing_reason':t.get('reason'),
                'model_status':result['inference_status'],
                'supplied_passages':len(result['submitted_passages']),'original_passages':result['original_passage_count'],
                'rejected_subject_candidates':json.dumps(result['rejected_agents'],ensure_ascii=False)})
    export(a.output.with_name(a.output.name+'-paragraph-votes.csv'),para)
    export(a.output.with_name(a.output.name+'-agents.csv'),agents)


if __name__=='__main__':
    main()
