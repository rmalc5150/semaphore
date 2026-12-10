"""Verify the worker's multi-label replay and export each evidence-backed label."""
from collections import Counter
import csv
import json
from pathlib import Path

from news_isic_benchmark import EXPECTED_WEIGHT_SHA, numbered_passages, read
import sys
from report_metadata_sample50 import csv_cell

base=Path(__file__).resolve().parent
suffix=sys.argv[1] if len(sys.argv)>1 else ''
items={x['article']['observation_id']:x for x in read(base/f'frozen-isic-handoff{suffix}.jsonl')}
res={x['observation_id']:x for x in read(base/f'results{suffix}.jsonl')}
assert set(items)==set(res) and len(items)>0
expected={'fixture-three-distinct-activities':('L',{'C','D'}),
          'd78907c33b':('N',set()),
          '771d3f78b8':(None,set()),
          'cc7938ed6f':('C',set())}
table=[]
labels_table=[]
totals=Counter()
for oid, x in items.items():
    art=x['article']; pmap=numbered_passages(art); y=res[oid]
    assert y['artifact_sha256']==art['artifact_sha256'] and y['method']==(
        'news-shared-entity-passes@1.3.1' if suffix else 'news-shared-entity-passes@1.3.0')
    assert y['model_weights_sha256']==EXPECTED_WEIGHT_SHA and y['completion_calls']==1
    assert y['inventory'][:len(x['inventory'])]==x['inventory']
    p=y.get('industry') or {}
    chosen=p.get('model_status')=='anchored_candidate'
    rows=([{'industry':p,'focal':y['focal']}] if chosen else [])+y.get('secondary',[])
    assert len(rows)<=3 and (chosen or not rows)
    assert len({r['industry']['candidate_section'] for r in rows})==len(rows)
    inventory={m['mention_ref']:m for m in y['inventory']}
    for i,r in enumerate(rows,1):
        label=r['industry']; evidence=label['evidence']; focal=r['focal']
        passage=pmap[evidence['passage_id']]
        assert (evidence['artifact_sha256']==art['artifact_sha256'] and evidence['locator']==passage['locator']
                and evidence['quote_original']==passage['text'])
        if 'reference' in focal:
            ref=inventory[focal['reference']]
            assert ref['surface_text']==focal['company_name']
            cp=pmap[focal['company_passage_id']]
            assert focal['company_name'] in cp['text'] and focal['company_evidence']['locator']==cp['locator']
        labels_table.append({'article':art['title'],'rank':i,'section':label['candidate_section'],
            'scope':label['candidate_scope'],'activity':label['candidate_activity'],'reason':label['model_reason'],
            'support_passage':evidence['passage_id'],'support_text':evidence['quote_original'],
            'basis':focal['basis'],'company':focal.get('company_name'),'company_passage':focal.get('company_passage_id'),
            'focal_status':focal['status'],'archive_sha256':evidence['artifact_sha256']})
    primary_code=rows[0]['industry']['candidate_section'] if rows else None
    sec_codes={z['industry']['candidate_section'] for z in rows[1:]}
    ref, ref_sec=expected[oid if oid.startswith('fixture-') else oid[4:14]]
    primary_match=(primary_code==ref if ref else p.get('model_status')=='abstained')
    table.append({'article':art['title'],'record_type':'synthetic fixture' if oid.startswith('fixture-') else 'archived news',
        'primary':primary_code,'primary_status':p.get('model_status'),'expected_primary':ref or 'abstain',
        'primary_matches':primary_match,'secondary_sections':', '.join(sorted(sec_codes)),
        'expected_secondary':', '.join(sorted(ref_sec)),'secondary_set_matches':sec_codes==ref_sec,
        'rejected':json.dumps(y.get('rejected_labels',[]),ensure_ascii=False),'inference_seconds':y['seconds']})
    totals['completed_examples']+=1
    totals['primary_matches']+=primary_match
    totals['exact_secondary_sets']+=sec_codes==ref_sec
    totals['retained_labels']+=len(rows)
    totals['rejected_labels']+=len(y.get('rejected_labels',[]))
for filename, records in [(f'article-comparison{suffix}.csv',table),(f'label-evidence{suffix}.csv',labels_table)]:
    with (base/filename).open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows({k:csv_cell(v) for k,v in row.items()} for row in records)
(base/f'summary{suffix}.json').write_text(json.dumps(totals,indent=2)+'\n')
print(json.dumps(totals,indent=2))
