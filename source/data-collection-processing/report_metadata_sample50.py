"""Export per-observation tags, values and reasons for the catalogue sampling job."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import json
from pathlib import Path

from metadata_original_review import ACTIONS

PASSES={'processed_partial','intake_only','processed_complete'}
ASSIGNED={'source_reported','deterministically_derived','model_candidate','human_verified'}
ADMIN={'observation_id','observation_version_id','catalog_id','source_key','dataset_key','provider_record_id',
       'committed_job_id','input_manifest_sha256','input_manifest_uri','metadata_profile_id','requested_metadata_profile_id',
       'parser_id','parser_version','processed_at','source_field_mapping_version'}
FOCUS=('source_type','publisher_name','publisher_geography','geographic_coverage','population_coverage','language_segments',
       'token_counts','role_counts','svo','english_thesis','defining_quote','tone','tables','measurements',
       'native_context','entity_mentions','entity_links','isic_section','isic_division','isic_assignment_evidence',
       'assertions','events','event_links','commitments','setbacks')


def dumps(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def filtered(records):
    values={}
    missing=defaultdict(list)
    exempt=set()
    for record in records:
        name, status, value=(record.get(k) for k in ('field_path','status','value'))
        if name is None or name in ADMIN:
            continue
        if status in ASSIGNED and value not in (None, '', [], {}):
            values[name]={k:record[k] for k in ('value','status','method','method_version','evidence_ids') if k in record}
        elif status=='not_applicable':
            exempt.add(name)
        else:
            missing[record.get('reason_code') or ('failed_without_detailed_reason' if status=='failed' else
                                                 'no_supported_value_or_generic_missingness')].append(name)
    classified={k:sorted(set(v)-values.keys()) for k,v in sorted(missing.items()) if set(v)-values.keys()}
    return values,classified,sorted(exempt-values.keys()-{path for fields in classified.values() for path in fields})


def picked_geography(row,role):
    items=row.get(role) or []
    if isinstance(items,dict):
        return dumps(items)
    if isinstance(items,list):
        return dumps(items) if items else ''
    return str(items) if items else ''


def notes(missing):
    return ' | '.join(f'{why} → {", ".join(fields)}' if fields else why for why,fields in missing.items())


def term_counts(items, key, limit=8):
    ranked=sorted(items,key=lambda x:(-x.get('count',0),x.get(key,''),x.get('language','')))[:limit]
    return '; '.join(f"{i.get(key)} [{i.get('language','?')}] ×{i.get('count',0)}" for i in ranked)


def flatten(row):
    has_output=row['status'] in PASSES
    record=(row.get('record_output') or {}) if has_output else {}
    tags,gaps,exempt=filtered(record.get('field_records',[]))
    flags=record.get('coverage_flags') or []
    process_note=row.get('reason') or ''
    if not has_output:
        process_note=process_note or 'worker_output_not_available'
        gaps={'no_analytical_metadata_assigned': []}
    tag_names=sorted(tags)
    languages=sorted({x.get('original_language') for x in record.get('language_segments',[])
                      if x.get('original_language')})
    if not languages and record.get('original_language'):
        languages=[record['original_language']]
    gist=record.get('english_thesis') or {}
    quote=record.get('defining_quote') or {}
    tone=record.get('tone') or {}
    geo=record.get('geographic_coverage') or []
    origin=record.get('publisher_geography') or record.get('origin_geography') or record.get('origin_geo') or []
    lang_count=lambda f: len(record.get(f) or [])
    all_tokens=record.get('token_counts') or []
    roles=record.get('role_counts') or []
    metrics=record.get('measurements') or []
    value_notes=[]
    if metrics:
        for key in ('original_unit','methodology_id'):
            n=sum(m.get(key) is None for m in metrics)
            if n:
                value_notes.append(f'{key} absent in {n}/{len(metrics)} measurements')
    first={
        'catalog_id':row['catalog_id'],'source_key':row['source_key'],'profile':record.get('metadata_profile_id') or
        f"ME-{int(row['profile']):02d}@1.1.0",
        'profile_routing_note':row.get('routing_note'),'evidence_type':record.get('evidence_type'),
        'dataset':row.get('dataset'),'observation_id':row['observation_id'],'provider_record_id':row['provider_record_id'],
        'committed_job_id':row.get('committed_job_id'),'status':row['status'],'status_note':process_note,
        'source_owner_action':ACTIONS.get((row.get('owner_review') or {}).get('reason')),
        'assigned_tag_count':len(tags),'isic_section':record.get('isic_section'),'isic_division':record.get('isic_division'),
        'isic_basis':record.get('isic_assignment_basis'),'languages':', '.join(languages),
        'publisher_origin':dumps(origin) if origin else '', 'geographic_coverage':dumps(geo) if geo else '',
        'population_coverage':picked_geography(record,'population_coverage'),
        'english_thesis':gist.get('text') if isinstance(gist,dict) else gist,
        'defining_quote':quote.get('text_original') if isinstance(quote,dict) else quote,
        'tone':tone.get('label') if isinstance(tone,dict) else tone,
        'token_terms':lang_count('token_counts'),'grammar_terms':lang_count('role_counts'),'svo_triples':lang_count('svo'),
        'top_english_tokens':term_counts([x for x in all_tokens if x.get('language')=='en'],'normalized_token'),
        'top_subjects':term_counts([x for x in roles if x.get('grammatical_role')=='subject'],'normalized_term'),
        'top_verbs':term_counts([x for x in roles if x.get('grammatical_role')=='verb'],'normalized_term'),
        'top_objects':term_counts([x for x in roles if x.get('grammatical_role')=='object'],'normalized_term'),
        'tables':lang_count('tables'),'measurements':lang_count('measurements'),'entity_links':lang_count('entity_links'),
        'assigned_tags':', '.join(tag_names),'missing_metadata_notes':notes(gaps),
        'native_measurement_notes':' | '.join(value_notes),
        'not_applicable_field_count':len(exempt),'coverage_flags':', '.join(flags),
        'original_staging_notes':', '.join(row.get('staging_notes',[])),
        'nlp_setup_failure':row.get('nlp_setup_failure'),
    }
    item={k:first[k] for k in ('catalog_id','source_key','profile','observation_id','provider_record_id','status','status_note')}
    item.update(assigned=tags,missing_by_reason=gaps,native_measurement_notes=value_notes,
                not_applicable=exempt,coverage_flags=flags,
                evidence=record.get('evidence',[]),artifacts=record.get('artifacts',[]))
    return first,item


def cohort_rows(base,entry):
    sid=entry['id']
    path=base/'rows'/f'{sid}.jsonl.gz'
    if path.is_file():
        with gzip.open(path,'rt',encoding='utf-8') as f:
            yield from map(json.loads,f)
        return
    handoff=base/'handoffs'/f'{sid}.json'
    if handoff.is_file():
        for b in json.loads(handoff.read_text())['frozen']['batches']:
            for observation in b['observations']:
                yield dict(catalog_id=sid,source_key=entry['key'],profile=entry['profile'],
                           dataset=observation['dataset'],observation_id=observation['observation_id'],
                           provider_record_id=observation['source_record_id'],committed_job_id=b['jobs'][0],
                           status='not_run',reason='verified_sample_selected_worker_output_pending')


def merged_rows(root,overlays,entry):
    selected={row['observation_id']:row for row in cohort_rows(root,entry)}
    for path in overlays:
        for row in cohort_rows(path,entry):
            key=row['observation_id']
            before=selected.get(key)
            weaker_stage_failure=(before and before['status'] in {'blocked','skipped_original_review'}
                                  and row['status']=='not_run')
            if not before or (row['status'] in PASSES or
                    (before['status'] not in PASSES and not weaker_stage_failure
                     and row.get('reason')!='verified_sample_selected_worker_output_pending')):
                selected[key]=row
    if len(selected)>50:
        raise ValueError('merged cohort exceeded 50 distinct samples')
    return selected.values()


def csv_cell(v):
    if isinstance(v,str) and v[:1] in {'=','+','-','@','\t','\r'}:
        return "'"+v
    return v


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run',type=Path)
    p.add_argument('--overlay',type=Path,action='append',default=[])
    p.add_argument('--scope-patches',type=Path)
    a=p.parse_args()
    root=a.run
    with (root/'selection-plan.csv').open(newline='') as f:
        plan=list(csv.DictReader(f))
    patches={}
    if a.scope_patches:
        with a.scope_patches.open() as f:
            patches={(r['catalog_id'],r['observation_id'],r['observation_version_id']):r for r in map(json.loads,f)}
    source_results=[]
    statuses=Counter()
    assigned_fields=Counter()
    absent_fields=Counter()
    inapplicable_fields=Counter()
    missing_fields=Counter()
    report=flatten(dict(catalog_id='',source_key='',profile=1,observation_id='',provider_record_id='',status='not_run'))[0]
    with (root/'data-point-tags.csv.tmp').open('w',encoding='utf-8',newline='') as dst, gzip.open(
            root/'tag-values-and-evidence.jsonl.gz.tmp','wt',encoding='utf-8',compresslevel=4) as detail:
        writer=csv.DictWriter(dst,fieldnames=list(report))
        writer.writeheader()
        for entry in plan:
            source_counts=Counter()
            fpath=root/'handoffs'/f"{entry['id']}.json"
            collect=json.loads(fpath.read_text())['summary'] if fpath.exists() else {}
            for row in merged_rows(root,a.overlay,entry):
                record=row.get('record_output') or {}
                if patch:=patches.get((row['catalog_id'],row['observation_id'],record.get('observation_version_id'))):
                    for field in patch['field_records']:
                        if not record.get(field['field_path']):
                            record[field['field_path']]=field['value']
                            record['field_records'].append(field)
                    evidence={e['evidence_id']:e for e in record['evidence']}
                    evidence.update({e['evidence_id']:e for e in patch['evidence']})
                    record['evidence']=list(evidence.values())
                flat,item=flatten(row)
                writer.writerow({k:csv_cell(v) for k,v in flat.items()})
                detail.write(dumps(item)+'\n')
                source_counts[row['status']]+=1
                assigned_fields.update(item['assigned'].keys())
                absent_fields.update({field for paths in item['missing_by_reason'].values() for field in paths})
                inapplicable_fields.update(item['not_applicable'])
                for name, paths in item['missing_by_reason'].items():
                    missing_fields[(name,len(paths)>0)]+=1
            statuses.update(source_counts)
            source_results.append(dict(catalog_id=entry['id'],source_name=entry.get('name'),
                source_key=entry['key'],profile=entry['profile'],requested=50,
                selected=sum(source_counts.values()),shortfall=50-sum(source_counts.values()),
                processed_partial=source_counts['processed_partial'],intake_only=source_counts['intake_only'],
                skipped_original_review=source_counts['skipped_original_review'],
                failed_or_not_run=sum(n for k,n in source_counts.items() if k not in PASSES|{'skipped_original_review'}),
                collection_frame=collect.get('frame'),job_candidates=collect.get('job_candidates'),
                jobs_loaded=collect.get('jobs_loaded'),collection_notes=dumps(collect.get('reasons',{})) if collect else
                'collection_pending_or_not_verified'))
    for name in ('data-point-tags.csv','tag-values-and-evidence.jsonl.gz'):
        (root/(name+'.tmp')).replace(root/name)
    with (root/'source-coverage.csv').open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(source_results[0]))
        writer.writeheader()
        writer.writerows(source_results)
    with (root/'field-coverage.csv').open('w',encoding='utf-8',newline='') as f:
        wr=csv.writer(f)
        wr.writerow(('tag','assigned_observations','missing_or_failed_observations','not_applicable_observations',
                     'assigned_share_when_assessed_and_applicable'))
        for tag in sorted(set(assigned_fields)|set(absent_fields)|set(inapplicable_fields)):
            picked,missing=assigned_fields[tag],absent_fields[tag]
            wr.writerow((tag,picked,missing,inapplicable_fields[tag],round(picked/(picked+missing),4) if picked+missing else ''))
    summary={'catalogue_entries':len(plan),'target':50*len(plan),'selected':sum(statuses.values()),
             'statuses':dict(statuses),'sources_with_50_selected':sum(r['selected']==50 for r in source_results),
             'sources_with_any_selected':sum(r['selected']>0 for r in source_results),
             'sources_with_metadata':sum(r['processed_partial']+r['intake_only']>0 for r in source_results),
             'distinct_assigned_tags':len(assigned_fields),
             'selected_fields':{key:assigned_fields[key] for key in FOCUS},
             'missing_reason_counts':{key:n for (key,_),n in missing_fields.items()}}
    (root/'report-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':
    main()
