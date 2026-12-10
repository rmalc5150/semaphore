"""Verify real article-pipeline output and export the sandbox entity intake."""
import argparse
import csv
import json
from pathlib import Path
import sqlite3

from news_entity_intake import COLUMNS, candidate_rows, candidates_from_files
from news_isic_benchmark import numbered_passages, read
from news_joint_model import ENTITY_VERSION
from news_shared_entity_model import VERSION as SHARED_VERSION
from report_metadata_sample50 import csv_cell


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('run',type=Path)
    ap.add_argument('original_corpus',type=Path)
    ap.add_argument('baseline_csv',type=Path)
    ap.add_argument('--shared-entities',action='store_true',help='Verify the sequential semiotic-to-ISIC handoff.')
    args=ap.parse_args()
    corpus={x['observation_id']:x for x in read(args.original_corpus)}
    with args.baseline_csv.open(encoding='utf-8',newline='') as stream:
        baseline={r['observation_id']:r for r in csv.DictReader(stream)}
    results=list(candidates_from_files(sorted((args.run/'rows').glob('*.jsonl.gz'))))
    expected={}
    smoke=[]
    for result in results:
        if result['status']!='processed_partial':
            raise ValueError('real_original_not_processed')
        out=result['record_output']
        trace=out['shared_entity_model_trace' if args.shared_entities else 'joint_news_model_trace']
        oid=out['observation_id']
        if (trace['version']!=(SHARED_VERSION if args.shared_entities else ENTITY_VERSION)
                or trace['completion_calls']!=(2 if args.shared_entities else 1) or trace['status']!='validated_fields'
                or out['publication']['status']!='not_published'
                or out['isic_section']!=baseline[oid]['isic_section'] or out['isic_scope']!=baseline[oid]['isic_scope']):
            raise ValueError('joint_inference_or_existing_assignment_not_verified')
        pmap=numbered_passages(corpus[oid])
        assert trace['passages']==len(pmap)
        assert out.get('token_counts') and out.get('role_counts') and out.get('svo')
        industry=out.get('isic_model_candidate') or {}
        if args.shared_entities:
            assert trace['semiotic_call_status']==trace['isic_call_status']=='validated_fields'
            assert trace['semiotic_completion_calls']==trace['isic_completion_calls']==1
            shared={m['mention_id']:m for m in out['entity_model_mentions']}
            semi=[m for m in shared.values() if m['mention_source']=='semiotic_inventory']
            gaps=[m for m in shared.values() if m['mention_source']=='isic_focal_gap']
            assert len(semi)==trace['semiotic_inventory_count'] and len(gaps)<=1
            assert len(semi)+len(gaps)==len(shared)==trace['accepted_entity_mentions']
            ref=industry.get('focal_mention_id')
            status=industry.get('focal_mention_status')
            if status in {'reused','staged_missing'}:
                assert ref in shared
                assert shared[ref]['mention_source']==('isic_focal_gap' if status=='staged_missing' else 'semiotic_inventory')
            else:
                assert ref is None and not gaps
        for row in candidate_rows(result):
            mid=row[0]
            if mid in expected:
                raise ValueError('repeat_accepted_model_mention')
            named=pmap[row[6]]
            p=corpus[oid]['paragraphs'][named['paragraph']-1]
            loc=json.loads(row[5])
            start,end=loc['extracted_char_start'],loc['extracted_char_end']
            original=p['text'][start:end]
            if (row[2]!=corpus[oid]['artifact_sha256'] or original!=row[7] or
                    not named['locator']['extracted_char_start']<=start<end<=named['locator']['extracted_char_end']):
                raise ValueError('entity_does_not_match_archived_article_body')
            expected[mid]=row
        smoke.append({'observation_id':oid,'headline':out.get('document',{}).get('title_original'),
                      'completion_calls':trace['completion_calls'],'wall_seconds':trace['seconds'],
                      'token_count_rows':len(out['token_counts']),'role_count_rows':len(out['role_counts']),
                      'svo_rows':len(out['svo']),'isic_unchanged':out['isic_section'],
                      'model_isic':industry.get('section'),
                      'focal_mention_status':industry.get('focal_mention_status'),
                      'focal_mention_id':industry.get('focal_mention_id'),
                      'thesis':(out.get('english_thesis') or {}).get('text'),
                      'tone':(out.get('tone') or {}).get('label'),
                      'framing':(out.get('rhetorical_framing') or {}).get('text'),
                      'entity_candidates':trace['accepted_entity_mentions'],
                      'entity_rejected':trace['rejected_entity_mentions']})
    with sqlite3.connect(args.run/'entity-mention-intake.sqlite3') as db:
        if db.execute('PRAGMA integrity_check').fetchone()!=('ok',):
            raise ValueError('failed_entity_db_integrity_check')
        stored=db.execute('SELECT '+','.join(COLUMNS)+' FROM entity_mention_intake ORDER BY observation_id,name_original').fetchall()
    if not expected or {r[0]:r for r in stored}!=expected:
        raise ValueError('entity_db_does_not_match_article_outputs')
    for filename, header, rows in (
        ('entity-intake.csv',COLUMNS,[dict(zip(COLUMNS,r)) for r in stored]),
        ('shared-pass-replay.csv' if args.shared_entities else 'combined-smoke.csv',list(smoke[0]),smoke),
    ):
        with (args.run/filename).open('w',encoding='utf-8',newline='') as stream:
            w=csv.DictWriter(stream,fieldnames=header);w.writeheader()
            w.writerows({k:csv_cell(v) for k,v in row.items()} for row in rows)
    counts={'records':len(smoke),'completion_calls':sum(r['completion_calls'] for r in smoke),
            'staged_mentions':len(stored),'verified_uuid_matches':sum(r[13] is not None for r in stored)}
    if args.shared_entities:
        counts.update(focal_reuses=sum(r['focal_mention_status']=='reused' for r in smoke),
                      focal_gaps=sum(r['focal_mention_status']=='staged_missing' for r in smoke),
                      ticker_mentions=sum(r[9]=='financial_listing' for r in stored))
    print(json.dumps(counts,indent=2))
    (args.run/'verified-summary.json').write_text(json.dumps(counts,indent=2)+'\n')


if __name__=='__main__':
    main()
