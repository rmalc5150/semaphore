"""Compare shared-versus-separate Qwen calls on a frozen reviewed news subset."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from news_isic_benchmark import EXPECTED_WEIGHT_SHA, MODEL, numbered_passages, read
from news_joint_model import VERSION, SEPARATE_VERSION
from report_metadata_sample50 import csv_cell
from report_news_isic_passage_replay import indexed, is_match

FIELDS=('thesis','tone','framing')


def verify_proof(article,proof,passages):
    span=passages[proof['passage_id']]
    if (proof['artifact_sha256']!=article['artifact_sha256'] or proof['locator']!=span['locator']
            or proof['quote_original']!=span['text'] or proof['paragraph']!=span['paragraph']):
        raise ValueError('nonreproducible_passage_evidence')


def field_out(summary,key):
    return summary.get(key) or {'status':'not_returned'}


def report(folder):
    pins=json.loads((folder/'frozen-inputs.json').read_text())
    refs=folder/'reviewed-reference.csv'
    raw=folder/'reviewed-articles.jsonl'
    for p,key in ((refs,'review_sha256'),(raw,'corpus_sha256')):
        if sha256(p.read_bytes()).hexdigest()!=pins[key]:
            raise ValueError('changed_frozen_inputs')
    with refs.open(encoding='utf-8',newline='') as f:
        review=indexed(list(csv.DictReader(f)))
    corpus=indexed(read(raw))
    results=indexed(read(folder/'paired-results.jsonl'))
    if not set(pins['ids'])==set(review)==set(corpus)==set(results):
        raise ValueError('incomplete_or_changed_comparison_cohort')
    rows=[]
    stats={k:Counter() for k in ('separate','joint')}
    elapsed={k:[] for k in stats}
    pairs=Counter()
    for oid in pins['ids']:
        control=results[oid]['separate']
        joint=results[oid]['joint']
        source=corpus[oid]
        if (source['admission']!='admitted' or results[oid]['artifact_sha256']!=source['artifact_sha256']
                or results[oid]['model']!=MODEL or joint.get('method')!=VERSION
                or control['semiotics'].get('method')!=SEPARATE_VERSION
                or {joint['model_weights_sha256'], control['industry']['model_weights_sha256'],
                    control['semiotics']['model_weights_sha256']} != {EXPECTED_WEIGHT_SHA}):
            raise ValueError('runs_do_not_match_frozen_model_and_article')
        ref=review[oid]
        pmap=numbered_passages(source)
        row={'observation_id':oid,'headline':source['title'],'reference_section':ref['review_section'],
             'reference_scope':ref['review_scope'],'review_note':ref['review_note'],'run_order':results[oid]['order']}
        for key,payload in [('separate',control),('joint',joint)]:
            industry=payload.get('industry') or {}
            if key=='separate':
                sem=payload['semiotics'].get('semiotics',{})
            else:
                sem=payload.get('semiotics',{})
            elapsed[key].append(payload['seconds'])
            stats[key]['completion_calls']+=payload['completion_calls']
            matched=is_match(industry or {'model_status':'not_returned'},ref)
            stats[key]['isic_section_or_abstention_matches']+=matched
            stats[key]['isic_section_and_scope_or_abstention_matches']+=is_match(
                industry or {'model_status':'not_returned'},ref,scope=True)
            stats[key]['isic_candidates_on_expected_fallbacks']+=(
                ref['review_scope']=='abstain' and industry.get('model_status')=='anchored_candidate')
            stats[key]['isic_valid_candidates']+=industry.get('model_status')=='anchored_candidate'
            if key=='joint':
                if payload.get('passages')!=len(pmap):
                    raise ValueError('joint_body_coverage_mismatch')
            elif industry.get('passages_submitted')!=len(pmap) or payload['semiotics'].get('passages')!=len(pmap):
                raise ValueError('separate_body_coverage_mismatch')
            if proof:=industry.get('evidence'):
                verify_proof(source,proof,pmap)
            for name,v in {'seconds':payload['seconds'],'matches':matched,'isic_status':industry.get('model_status'),
                           'section':industry.get('candidate_section'),'scope':industry.get('candidate_scope'),
                           'activity':industry.get('candidate_activity'),
                           'isic_passage':(industry.get('evidence') or {}).get('passage_id')}.items():
                row[key+'_'+name]=v
            for field in FIELDS:
                outcome=field_out(sem,field)
                field_status=outcome['status']
                stats[key]['anchored_'+field]+=field_status=='anchored_candidate'
                ev=outcome.get('evidence') or {}
                if ev:
                    verify_proof(source,ev,pmap)
                row[key+'_'+field+'_status']=field_status
                row[key+'_'+field]=(outcome.get('label') if field=='tone' else outcome.get('text'))
                row[key+'_'+field+'_passage']=ev.get('passage_id')
                row[key+'_'+field+'_original_text']=ev.get('quote_original')
        pairs['joint_only_matches']+=row['joint_matches'] and not row['separate_matches']
        pairs['separate_only_matches']+=row['separate_matches'] and not row['joint_matches']
        pairs['joint_faster']+=row['joint_seconds']<row['separate_seconds']
        rows.append(row)
    report={'articles':len(rows),'expected_fallbacks':sum(r['review_scope']=='abstain' for r in review.values()),
            'paired':dict(pairs)}
    for key,metrics in stats.items():
        report[key]={**metrics,'median_seconds':round(median(elapsed[key]),3),'total_seconds':round(sum(elapsed[key]),3)}
    report['median_paired_seconds_saved']=round(median(r['separate_seconds']-r['joint_seconds'] for r in rows),3)
    with (folder/'combined-comparison.csv').open('w',encoding='utf-8',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows({k:csv_cell(v) for k,v in row.items()} for row in rows)
    (folder/'summary.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    report(p.parse_args().folder)
