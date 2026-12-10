"""Create an auditable, spreadsheet-readable news pilot report from worker journals."""
from argparse import ArgumentParser
from collections import Counter
import csv
import gzip
import json
from pathlib import Path
from urllib.parse import urlsplit

from report_metadata_sample50 import filtered, notes, csv_cell


def rows(folder):
    for path in sorted((folder/'rows').glob('*.jsonl.gz')):
        with gzip.open(path,'rt',encoding='utf-8') as f:
            yield from map(json.loads,f)


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('pilot',type=Path)
    p.add_argument('--previous',type=Path,required=True)
    p.add_argument('--follow-up',type=Path,action='append',default=[])
    a=p.parse_args()
    phases={'initial':list(rows(a.pilot))}
    for follow_up in a.follow_up:
        phases[follow_up.name]=list(rows(follow_up))
    old={r['observation_id']:r for r in rows(a.previous) if r['source_key'] in {'people_rss','finlight'}}
    latest={}
    for phase,cohort in phases.items():
        for r in cohort:
            assert r['observation_id'] in old
            key=r['observation_id']
            if key not in latest or r['status']=='processed_partial' or latest[key][1]['status']!='processed_partial':
                latest[key]=(phase,r)
    def pack(v):
        if v in (None,[],{}):
            return ''
        return json.dumps(v,ensure_ascii=False,separators=(',',':'))
    def ranked(rows,field):
        return ' | '.join(f"{row[field]} ({row['count']})"
                          for row in sorted(rows,key=lambda x:(-x['count'],x[field]))[:10])
    view=[]
    statistics=Counter()
    with (a.pilot/'news-tag-evidence.jsonl').open('w',encoding='utf-8') as f:
        for phase,r in latest.values():
            out=r.get('record_output') or {}
            record=out if r['status']=='processed_partial' else {}
            previous=old[r['observation_id']]
            vals,gaps,_=filtered(record.get('field_records',[]))
            evidence={e['evidence_id'] for e in record.get('evidence',[])}
            assert all(set(v.get('evidence_ids',()))<=evidence for v in vals.values())
            if r['status']=='processed_partial':
                assert all((r['checked'] or {}).values())
                assert len(record['field_records'])==len({x['field_path'] for x in record['field_records']})
            else:
                assert not record.get('processed_at')
            outline=record.get('rhetorical_focus',[])
            type_labels=record.get('entity_mentions',[])
            report={
                'phase':phase,'observation_id':r['observation_id'],'source_key':r['source_key'],
                'publisher_host':urlsplit(record.get('source_url') or '').hostname,
                'headline':(record.get('document') or {}).get('title_original'),'previous_status':previous['status'],
                'status':r['status'],'status_note':r.get('reason'),
                'archive_proof':(record.get('metadata_pass_trace') or {}).get('archive_proof_route'),
                'body_paragraphs':(record.get('article_body_coverage') or {}).get('paragraph_count'),
                'article_language':pack(record.get('article_language_routing')),
                'top_english_tokens':ranked([t for t in record.get('token_counts',[]) if t['language']=='en'],'normalized_token'),
                'top_subjects':ranked([t for t in record.get('role_counts',[]) if t['grammatical_role']=='subject'],'normalized_term'),
                'top_verbs':ranked([t for t in record.get('role_counts',[]) if t['grammatical_role']=='verb'],'normalized_term'),
                'top_objects':ranked([t for t in record.get('role_counts',[]) if t['grammatical_role']=='object'],'normalized_term'),
                'isic_section':record.get('isic_section'),'isic_division':record.get('isic_division'),'isic_scope':record.get('isic_scope'),
                'isic_assignment_basis':record.get('isic_assignment_basis'),
                'isic_activity':(record.get('industry_object') or {}).get('label'),
                'isic_activity_quote':(record.get('industry_object') or {}).get('quote_original'),
                'top_rhetorical_nouns':' | '.join(f"{n['term']} ({n['score']})" for n in outline[:6]),
                'typed_entities':' | '.join(f"{n['surface_text']} [{n['entity_type']}{'.'+n['entity_subtype'] if n['entity_subtype'] else ''}]"
                                            for n in type_labels),
                'publisher_geography':pack(record.get('publisher_geography')),
                'author_geography':pack(record.get('author_geography')),
                'origin_geography':pack(record.get('origin_geography')),
                'geography_addressed':pack(record.get('geographic_coverage')),
                'population_coverage':pack(record.get('population_coverage')),
                'english_thesis':(record.get('english_thesis') or {}).get('text'),
                'defining_quote':(record.get('defining_quote') or {}).get('text_original'),
                'tone':(record.get('tone') or {}).get('label'),
                'coverage_flags':', '.join(sorted(set(record.get('coverage_flags',[])))),
                'assigned_tags':', '.join(sorted(vals)),
                'missing_field_notes':notes(gaps) if record else 'No analytical tags assigned. See status note.',
            }
            view.append(report)
            statistics[r['status']]+=1
            for field in ('rhetorical_focus','entity_mentions','origin_geography','geographic_coverage','english_thesis','tone','author_geography'):
                statistics[field]+=bool(record.get(field))
            statistics['article_object_isic']+=record.get('isic_scope')=='object'
            statistics['source_fallback_isic']+=record.get('isic_scope')=='source'
            statistics['original_was_previously_blocked_or_skipped']+=(
                r['status']=='processed_partial' and previous['status'] in {'blocked','not_run','skipped_original_review'})
            f.write(json.dumps({**r,'pilot_phase':phase},ensure_ascii=False,allow_nan=False)+'\n')
    with (a.pilot/'news-readout.csv').open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(view[0]))
        writer.writeheader()
        writer.writerows({k:csv_cell(v) for k,v in row.items()} for row in view)
    summary={'phase_counts':{key:len(v) for key,v in phases.items()},'unique_observations':len(latest),
             'stats':dict(statistics),'previous_status':dict(Counter(row['previous_status'] for row in view)),
             'by_source':{key:dict(Counter(r['status'] for r in view if r['source_key']==key))
                          for key in sorted({r['source_key'] for r in view})}}
    (a.pilot/'results.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':
    main()
