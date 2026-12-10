"""Verify the frozen fresh-news replay and produce CSVs with auditable matches."""
from pathlib import Path
import csv
from collections import Counter
from hashlib import sha256
import json
import sqlite3

from news_entity_intake import COLUMNS, candidate_rows, candidates_from_files, save_candidates
from news_isic_benchmark import read, numbered_passages
FIRST_FULL_VERSION='news-shared-entity-passes@1.1.0'
from report_metadata_sample50 import csv_cell

ROOT=Path(__file__).resolve().parent

def write(path,columns,rows):
    with path.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns)
        w.writeheader()
        w.writerows({k:csv_cell(v) for k,v in r.items()} for r in rows)

def index(rows):
    rows=list(rows)
    out={r['observation_id']:r for r in rows}
    assert len(out)==len(rows)
    return out

def main():
    pinned=json.loads((ROOT/'frozen-inputs.json').read_text())
    originals,ref=(ROOT/n for n in ('selected-originals.jsonl','reviewed-reference.csv'))
    for path,key in ((originals,'selected_originals_sha256'),(ref,'review_sha256')):
        assert sha256(path.read_bytes()).hexdigest()==pinned[key]
    corpus=index(read(originals))
    inputs=sorted((ROOT/'rows').glob('*.jsonl.gz'))
    journal=index(candidates_from_files(inputs))
    with ref.open(encoding='utf-8',newline='') as f:
        review=index(csv.DictReader(f))
    assert set(journal)==set(corpus)==set(review)==set(pinned['ids'])
    report=[]
    expected_db={}
    totals=Counter()
    focal_counts=Counter()
    per_type=Counter()
    prior_dir=ROOT.parent/'news-shared-entities-unseen-2026-12-07'
    with (prior_dir/'article-results.csv').open(encoding='utf-8',newline='') as f:
        prior=index(csv.DictReader(f))
    assert set(prior)==set(corpus)
    for oid,source in corpus.items():
        record=journal[oid]
        out=record.get('record_output') or {}
        ref=review[oid]
        assert source['paragraphs'][int(ref['review_paragraph'])-1]['text'].count(ref['review_span'])==1
        trace=out.get('shared_entity_model_trace') or {}
        proposal=out.get('isic_model_candidate') or {}
        evidence={e['evidence_id']:e for e in out.get('evidence',[])}
        pmap=numbered_passages(source)
        db_rows=list(candidate_rows(record))
        if record['status']=='processed_partial':
            assert out['publication']['status']=='not_published'
            assert out['artifacts'][0]['sha256']==source['artifact_sha256']
            if trace:
                assert trace['version']==FIRST_FULL_VERSION
                assert trace['paragraphs']==len(source['paragraphs']) and trace['passages']==len(pmap)
                assert trace['completion_calls']==trace['semiotic_completion_calls']+trace['isic_completion_calls']
                totals['model_calls']+=trace['completion_calls']
                totals['completed_two_passes']+=trace['semiotic_call_status']==trace['isic_call_status']=='validated_fields'
                got=out.get('entity_model_mentions') or []
                assert len(got)==len(db_rows)==trace['accepted_entity_mentions']
                semi=[m for m in got if m['mention_source']=='semiotic_inventory']
                gaps=[m for m in got if m['mention_source']=='isic_focal_gap']
                assert len(semi)==trace['semiotic_inventory_count'] and len(gaps)<=1
                focal=proposal.get('focal_mention_id')
                focal_status=proposal.get('focal_mention_status')
                if focal_status in ('reused','staged_missing'):
                    matched,=(m for m in got if m['mention_id']==focal)
                    assert matched['mention_source']==('semiotic_inventory' if focal_status=='reused' else 'isic_focal_gap')
                    assert proposal['assignment_basis_kind']=='named_company_activity'
                    legal=pmap[proposal['focal_company_passage_id']]
                    assert proposal['focal_company_name'] in legal['text']
                    assert evidence[proposal['focal_company_evidence_id']]['locator']==legal['locator']
                else:
                    assert not focal and not gaps
                    if trace.get('isic_focal_status')=='unresolved_required':
                        assert not proposal and trace.get('industry_status')=='held_for_focal_basis'
                focal_counts[trace.get('isic_focal_status') or 'not_returned']+=1
            totals['processed_partial']+=1
        else:
            totals['not_processed']+=1
        for row in db_rows:
            assert row[0] not in expected_db
            assert row[2]==source['artifact_sha256']
            proof=pmap[row[6]]
            loc=json.loads(row[5])
            orig=source['paragraphs'][proof['paragraph']-1]['text']
            begin,end=loc['extracted_char_start'],loc['extracted_char_end']
            assert orig[begin:end]==row[7] and loc['path']==proof['locator']['path']
            assert proof['locator']['extracted_char_start']<=begin<end<=proof['locator']['extracted_char_end']
            expected_db[row[0]]=row
            per_type[row[9]]+=1
        if proposal:
            loc=evidence[proposal['evidence_id']]['locator']
            proof=pmap[proposal['passage_id']]
            assert loc==proof['locator']
        target=ref['review_section']
        matched=(proposal.get('section')==target if target else trace.get('industry_status')=='abstained')
        scope_matched=matched and (not target or proposal.get('scope')==ref['review_scope'])
        final_matched=((out.get('isic_section')==target and out.get('isic_scope') in {'object','actor'}) if target
                       else out.get('isic_scope')=='source')
        totals['model_section_or_abstain_matches']+=matched
        totals['model_section_and_scope_matches']+=scope_matched
        totals['existing_path_section_or_fallback_matches']+=final_matched
        totals['rejected_entity_proposals']+=trace.get('rejected_entity_mentions') or 0
        for k in ('thesis','tone','framing'):
            totals['anchored_'+k]+=trace.get('semiotic_statuses',{}).get(k)=='anchored_candidate'
        ref_id=proposal.get('focal_mention_id')
        focal_name=expected_db[ref_id][7] if ref_id else None
        status={f['field_path']:f for f in out.get('field_records',[])}
        report.append({
            'source':record['source_key'], 'article':source['title'],'status':record['status'],
            'observation_id':oid,'publisher_url':source['url'],'archive_sha256':source['artifact_sha256'],
            'original_language':(out.get('article_language_routing') or {}).get('processing_language'),
            'review_section':target or 'source fallback','review_scope':ref['review_scope'],
            'review_evidence':ref['review_span'],'review_note':ref['review_note'],
            'previous_model_isic':prior[oid]['model_isic'],'previous_model_scope':prior[oid]['model_scope'],
            'previous_focal_status':prior[oid]['focal_status'],
            'model_isic':proposal.get('section'),'model_scope':proposal.get('scope'),'model_status':trace.get('industry_status'),
            'model_activity':proposal.get('activity'),'model_reason':proposal.get('reason'),
            'model_evidence_passage':proposal.get('passage_id'),
            'model_evidence':pmap.get(proposal.get('passage_id'),{}).get('text'),
            'model_section_match':matched,'model_section_scope_match':scope_matched,
            'existing_isic':out.get('isic_section'),'existing_isic_scope':out.get('isic_scope'),
            'focal_status':trace.get('isic_focal_status'),'focal_name':focal_name,'focal_mention_id':ref_id,
            'focal_basis':trace.get('isic_focal_basis'),'focal_company_name':proposal.get('focal_company_name'),
            'focal_company_passage_id':proposal.get('focal_company_passage_id'),
            'held_isic_section':trace.get('held_isic_section'),'held_isic_scope':trace.get('held_isic_scope'),
            'held_isic_reason':trace.get('held_isic_reason'),
            'english_thesis':(out.get('english_thesis') or {}).get('text'),
            'thesis_status':status.get('english_thesis',{}).get('status'),
            'tone':(out.get('tone') or {}).get('label'),'framing':(out.get('rhetorical_framing') or {}).get('text'),
            'entity_mentions':len(db_rows),'entity_rejections':trace.get('rejected_entity_mentions'),
            'inventory_cap_reached':trace.get('entity_mention_limit_reached'),
            'token_count_rows':len(out.get('token_counts') or []),'role_count_rows':len(out.get('role_counts') or []),
            'svo_rows':len(out.get('svo') or []),'model_wall_seconds':trace.get('seconds'),
            'coverage_flags':' | '.join(out.get('coverage_flags') or []),
        })
    queue=ROOT/'entity-mention-intake.sqlite3'
    with sqlite3.connect(queue) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()==('ok',)
        saved=db.execute('SELECT '+','.join(COLUMNS)+' FROM entity_mention_intake ORDER BY observation_id,name_original').fetchall()
    assert {r[0]:r for r in saved}==expected_db
    q_count=Counter(r[12] for r in saved)
    assert save_candidates(queue,candidates_from_files(inputs))==dict(q_count)
    write(ROOT/'article-results.csv',list(report[0]),report)
    write(ROOT/'entity-intake.csv',COLUMNS,[dict(zip(COLUMNS,r)) for r in saved])
    summary={'records':len(corpus),**totals,'focal_status':dict(focal_counts),
             'previous_focal_status':dict(Counter(r['focal_status'] for r in prior.values())),
             'previous_model_section_or_abstain_matches':sum(r['model_section_match']=='True' for r in prior.values()),
             'staged_mentions':len(saved),
             'entity_resolution':dict(q_count),'entity_types':dict(per_type),'reimport_unchanged':True}
    (ROOT/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))

if __name__=='__main__':
    main()
