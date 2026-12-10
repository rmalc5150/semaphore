"""Replay only ISIC on the same original bodies and already-built semiotic inventories."""
import argparse
import csv
import json
from pathlib import Path
import sqlite3

from news_isic_benchmark import EXPECTED_WEIGHT_SHA, MODEL, numbered_passages, read, taxonomy
from news_shared_entity_model import VERSION, isic_with_mentions

ROOT=Path(__file__).resolve().parent


def write(path,rows):
    with path.open('w',encoding='utf-8') as f:
        for r in rows: print(json.dumps(r,ensure_ascii=False),file=f)


def freeze(folder):
    from news_entity_intake import candidates_from_files
    articles=read(folder/'selected-originals.jsonl')
    prior=folder.parent/'news-shared-entities-unseen-2026-12-07'
    rows={r['observation_id']:r for r in candidates_from_files((prior/'rows').glob('*.jsonl.gz'))}
    batch=[]
    for article in articles:
        oid=article['observation_id']
        result=rows[oid]
        out=result['record_output']
        assert result['status']=='processed_partial' and out['publication']['status']=='not_published'
        assert out['artifacts'][0]['sha256']==article['artifact_sha256']
        evidence={e['evidence_id']:e for e in out['evidence']}
        passages=numbered_passages(article)
        inventory=[]
        for i,m in enumerate(out.get('entity_model_mentions',[]),1):
            assert m.get('mention_source')=='semiotic_inventory'
            e=evidence[m['evidence_id']]
            loc=e['locator']
            p=passages[m['passage_id']]
            original=article['paragraphs'][p['paragraph']-1]['text']
            assert e['artifact_id']==out['artifacts'][0]['artifact_id'] and original[
                loc['extracted_char_start']:loc['extracted_char_end']]==m['surface_text']
            inventory.append(dict(surface_text=m['surface_text'],entity_type=m['entity_type'],
                                  entity_subtype=m['entity_subtype'],mention_ref=f'M{i}',mention_id=m['mention_id'],
                                  mention_source='semiotic_inventory',evidence=dict(
                                      artifact_sha256=article['artifact_sha256'],passage_id=m['passage_id'],
                                      paragraph=p['paragraph'],quote_original=m['surface_text'],locator=loc)))
        batch.append(dict(article=article,inventory=inventory))
    assert len(batch)==len(rows)==4
    write(folder/'frozen-isic-handoff.jsonl',batch)


def run(source,output):
    categories,guide,taxonomy_sha=taxonomy()
    with output.open('w',encoding='utf-8') as stream:
        for x in read(source):
            a, inventory=x['article'],x['inventory']
            result=isic_with_mentions(a,numbered_passages(a),inventory,MODEL,18086,categories,guide)
            row={'observation_id':a['observation_id'],'artifact_sha256':a['artifact_sha256'],
                 'inventory':inventory,'method':VERSION,'model_weights_sha256':EXPECTED_WEIGHT_SHA,
                 'taxonomy_sha256':taxonomy_sha,**result}
            print(json.dumps(row,ensure_ascii=False),file=stream,flush=True)
            print(a['observation_id'][4:14],result['status'],(result.get('focal') or {}).get('status'),result['seconds'],flush=True)


def export(folder):
    from metadata_profile_runner import stable
    from news_entity_intake import COLUMNS, candidate_rows, candidates_from_files, save_candidates
    from report_metadata_sample50 import csv_cell
    prior=folder.parent/'news-shared-entities-unseen-2026-12-07'
    base={r['observation_id']:r for r in candidates_from_files((prior/'rows').glob('*.jsonl.gz'))}
    batch={x['article']['observation_id']:x for x in read(folder/'frozen-isic-handoff.jsonl')}
    output={x['observation_id']:x for x in read(folder/'focused-isic-results.jsonl')}
    assert len(output)==4 and set(output)==set(batch)==set(base)
    with (folder/'reviewed-reference.csv').open(encoding='utf-8',newline='') as f:
        reviewed={x['observation_id']:x for x in csv.DictReader(f)}
    derived=[]
    view=[]
    for oid,inp in batch.items():
        a=inp['article']
        source=base[oid]
        record=source['record_output']
        row=output[oid]
        assert row['method']==VERSION and row['artifact_sha256']==a['artifact_sha256']
        assert row['model_weights_sha256']==EXPECTED_WEIGHT_SHA and row['completion_calls']==1
        assert row['inventory'][:len(inp['inventory'])]==inp['inventory']
        industry=row.get('industry') or {}
        candidate=row.get('held_industry') or industry
        focal=row.get('focal') or {}
        additions=row['inventory'][len(inp['inventory']):]
        assert len(additions)<=1 and bool(additions)==(focal.get('status')=='staged_missing')
        selected=next((m for m in row['inventory'] if m['mention_ref']==focal.get('reference')),None)
        passage=focal.get('company_passage_id')
        pmap=numbered_passages(a)
        if selected:
            assert selected['entity_type']=='organization'
            assert focal['company_name'] in pmap[passage]['text']
            assert focal['company_evidence']['locator']==pmap[passage]['locator']
        if focal.get('status')=='unresolved_required':
            assert industry['model_status']=='held_for_focal_basis' and not selected
        for m in additions:
            assert m['mention_ref']==focal['reference'] and m['mention_source']=='isic_focal_gap'
            e=m['evidence']; loc=e['locator']
            aid=record['artifacts'][0]['artifact_id']
            assert e['artifact_sha256']==a['artifact_sha256'] and m['surface_text']==a['paragraphs'][e['paragraph']-1]['text'][
                loc['extracted_char_start']:loc['extracted_char_end']]
            eid=stable('evidence',aid,'html_path',loc)
            mid=stable('article_model_mention',oid,f"{eid}:{m['entity_type']}:{m['entity_subtype'] or ''}")
            if eid not in {r['evidence_id'] for r in record['evidence']}:
                record['evidence'].append(dict(evidence_id=eid,artifact_id=aid,locator_type='html_path',locator=loc))
            record['entity_model_mentions'].append(dict(mention_id=mid,surface_text=m['surface_text'],
                entity_type=m['entity_type'],entity_subtype=m['entity_subtype'],role='article_mention',
                passage_id=e['passage_id'],vocabulary_version='entity-types@1.0.0',evidence_id=eid,
                mention_source='isic_focal_gap'))
            field=next(r for r in record['field_records'] if r['field_path']=='entity_model_mentions')
            field.update(status='model_candidate',evidence_ids=[m['evidence_id'] for m in record['entity_model_mentions']],
                         value=record['entity_model_mentions'],reason_code=None,method=f'{MODEL}:{VERSION}')
        derived.append(source)
        dec=reviewed[oid]
        matched=(industry.get('candidate_section')==dec['review_section'] and industry.get('candidate_scope')==dec['review_scope']
                 if dec['review_section'] else industry.get('model_status')=='abstained')
        view.append(dict(article=a['title'],observation_id=oid,reference_section=dec['review_section'] or 'source fallback',
                         reference_scope=dec['review_scope'],candidate_status=industry.get('model_status'),
                         proposed_section=candidate.get('candidate_section'),proposed_scope=candidate.get('candidate_scope'),
                         model_reason=candidate.get('model_reason'),focal_basis=focal.get('basis'),
                         focal_status=focal.get('status'),company=focal.get('company_name'),
                         company_passage=passage,focal_reason=focal.get('reason'),matched=matched,
                         ignored_reference=focal.get('ignored_reference'),
                         unchanged_existing_section=record.get('isic_section'),
                         prior_inventory_count=len(inp['inventory']),staged_gap_count=len(additions),seconds=row['seconds']))
    queue=folder/'focused-entity-intake.sqlite3'
    counts=save_candidates(queue,derived)
    assert save_candidates(queue,derived)==counts
    with sqlite3.connect(queue) as db:
        saved=db.execute('SELECT '+','.join(COLUMNS)+' FROM entity_mention_intake ORDER BY observation_id,name_original').fetchall()
    assert {r[0]:r for r in saved}=={r[0]:r for d in derived for r in candidate_rows(d)}
    for path, fields, rows in (
        (folder/'company-basis-replay.csv',list(view[0]),view),
        (folder/'focused-entity-intake.csv',COLUMNS,[dict(zip(COLUMNS,r)) for r in saved]),
    ):
        with path.open('w',encoding='utf-8',newline='') as stream:
            w=csv.DictWriter(stream,fieldnames=fields)
            w.writeheader()
            w.writerows({k:csv_cell(v) for k,v in r.items()} for r in rows)
    summary=dict(records=len(view),reused=sum(r['focal_status']=='reused' for r in view),
                 staged_missing=sum(r['staged_gap_count'] for r in view),
                 held=sum(r['focal_status']=='unresolved_required' for r in view),
                 not_needed=sum(r['focal_status']=='not_needed' for r in view),
                 matches=sum(r['matched'] for r in view),entity_intake=counts)
    (folder/'focused-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['freeze','run','export'])
    p.add_argument('paths',type=Path,nargs='*')
    a=p.parse_args()
    if a.mode=='freeze': freeze(ROOT)
    elif a.mode=='export': export(ROOT)
    else: run(*a.paths)
