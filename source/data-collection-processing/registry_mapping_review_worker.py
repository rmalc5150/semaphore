"""Read-only issuer UUID audit on m7i, tied to the exact committed originals."""
import argparse,csv,json,os,re,sys
from collections import Counter,defaultdict
from pathlib import Path
from uuid import UUID
R2=Path('/home/ec2-user/semiotic-run/non-news-free-text-r2-2026-12-10')
sys.path.insert(0,str(R2))
import free_text_entity_round2 as r2
from free_text_entity_round2 import v1,DEPTH,WORKER,BOARD,sha,jd,out,csv_out,read_rows,artifact_path,cached_paths
import entity_depth_worker as depth
from nonnews_calibration_worker import find_bound_json
NS={'CIK':['CIK','SEC_CIK'],'UEI':['UEI','US_UEI','SAM_UEI']}
def aliases(k,val):
    if k=='CIK' and re.fullmatch(r'\d{10}',val):return sorted({val,str(int(val))})
    if k=='UEI' and re.fullmatch('[A-Z0-9]{12}',val):return [val]
    raise ValueError('unexpected external ID')
def name_key(s):
    import unicodedata
    s=unicodedata.normalize('NFKC',s).casefold()
    return ''.join(c for c in s if c.isalnum())
def convert(row):
    d={}
    for k,v in row.items():
        if isinstance(v,bytes) and k.endswith('_id'):d[k]=str(UUID(bytes=v))
        elif k in {'created_at','known_at','valid_from','valid_to'}:d[k]=r2.display_date(v)
        elif k=='confidence' and v is not None:d[k]=float(v)
        else:d[k]=v
    return d
def chunks(seq,n):
    for i in range(0,len(seq),n):yield seq[i:i+n]
def get_registry(authority):
    r2.credentials_client()
    controls=sorted({(a['namespace'],a['external_id']) for a in authority})
    related=defaultdict(list);records={};rows={}
    with v1.db().tx() as c:
        c.execute('START TRANSACTION READ ONLY')
        include=""" e.entity_id,e.entity_type,e.lifecycle_status,e.created_at """
        for ns,val in controls:
            nsvals=NS[ns]; vals=aliases(ns,val)
            c.execute('SELECT i.identifier_id,i.namespace,i.identifier_value,i.known_at,i.valid_from,i.valid_to,'
                      ' i.review_status,i.source_observation_id,i.evidence_uri,'+include+
                      ' FROM entity_identifiers i FORCE INDEX(entity_identifiers_lookup) STRAIGHT_JOIN entities e USING (entity_id)'
                      ' WHERE i.namespace IN ('+','.join(['%s']*len(nsvals))+') AND i.identifier_value IN ('+
                      ','.join(['%s']*len(vals))+') LIMIT 2501',nsvals+vals)
            ret=c.fetchall()
            if len(ret)>2500:raise ValueError('identifier row safety cap exceeded')
            records[ns+'|'+val]=[convert(x) for x in ret if str(x['identifier_value']) in vals]
        # For a UEI without an exact identifier, an exact legal name is only a
        # possible registry candidate. It is not authority to attach an ID.
        names={r['native_name'].casefold().strip() for r in authority}
        if any(a['namespace']=='UEI' for a in authority):names.add('sanofi vaccines us inc')
        vals=sorted(names|{s.rstrip(',.') for s in names}|{s.rstrip(',.').replace(',','').replace('.','') for s in names})
        for b in chunks(vals,30):
            c.execute('SELECT n.name_id,n.name_original,n.name_normalized,n.name_kind,n.known_at,n.valid_from,n.valid_to,'
                      ' n.review_status,n.source_observation_id,n.evidence_uri,'+include+
                      ' FROM entity_names n FORCE INDEX(entity_names_lookup) STRAIGHT_JOIN entities e USING (entity_id)'
                      ' WHERE n.name_normalized IN ('+','.join(['%s']*len(b))+') LIMIT 2501',b)
            for rec in c.fetchall():
                if any(name_key(rec['name_original'])==name_key(n) for n in names):
                    rows[convert(rec)['name_id']]=convert(rec)
        ids=sorted({r['entity_id'] for g in records.values() for r in g}|{r['entity_id'] for r in rows.values()})
        if len(ids)>180:raise ValueError('unusually large candidate set')
        for b in chunks(ids,30):
            bt=[UUID(s).bytes for s in b]
            marks=','.join(['%s']*len(bt))
            for tab,columns,idx in [
                ('entity_names','name_id,name_original,name_kind','entity_names_entity'),
                ('entity_identifiers','identifier_id,namespace,identifier_value','entity_identifiers_entity')]:
                c.execute('SELECT entity_id,'+columns+',known_at,valid_from,valid_to,source_observation_id,evidence_uri,review_status FROM '
                    +tab+' FORCE INDEX('+idx+') WHERE entity_id IN ('+marks+') LIMIT 18001',bt)
                ret=c.fetchall()
                if len(ret)>18000:raise ValueError('candidate enrichment safety cap exceeded')
                for rec in ret:related[convert(rec)['entity_id']].append(convert(rec))
    return {'identifiers':records,'exact_name_queries':list(rows.values()),'candidate_registry_rows':dict(related)}
def authority_from_archive():
    target=[]
    with (R2/'uuid-audit.csv').open(encoding='utf-8-sig') as f:
        target=list(csv.DictReader(f))
    inputs={}
    seals=jd(DEPTH/'cohort-manifest.json')
    for stage in ('verify','development'):
        path=DEPTH/(stage+'-sealed.jsonl.gz')
        h=sha(path.read_bytes())
        if not any(o['stage']==stage and o['sealed_sha256']==h for o in seals['folds']):
            raise ValueError('changed admitted source frame')
        for x in read_rows(path):
            o=x['row']['observation']
            inputs[o['observation_id']]=x
    previous=jd(R2/'timestamp-overlay.json')
    with (R2/'timestamps.csv').open(encoding='utf-8-sig') as f:
        clocks={q['observation_id']:q for q in csv.DictReader(f)}
    cache=cached_paths(DEPTH); resolved=[]
    for a in target:
        x=inputs[a['observation_id']];o=x['row']['observation']; raw=artifact_path(DEPTH,x,cache)
        ns,value=a['native_id'].split('|',1)
        evidence=None
        if ns=='CIK':
            matches=[m for m in depth.sec_multi(x,raw) if m['proposed_native_id']==value and
               name_key(m['name'])==name_key(a['mention'])]
            if len(matches)==1:
                p=matches[0]
                evidence={'name_locator':p['evidence']['locator'],'id_locator':p['identity_evidence']['locator'],
                          'authority_role':p['role'],'native_name':p['name']}
        else:
            payload=find_bound_json(json.loads(raw),o,'043')
            if payload:
                original,lp=payload
                for k,s in original.items():
                    if not isinstance(s,str):continue
                    found=re.search(r'\bNAME:\s*([^\n]{4,120}?)\s+CONTRACT NUMBER:\s*[A-Z0-9]{10,20}\s+CAGE\s+[A-Z0-9]{5}\s+SAM UEI\s+([A-Z0-9]{12})\b',s,re.I)
                    if found and found[2]==value and name_key(found[1])==name_key(a['mention']):
                        ref={'type':'json_pointer','pointer':lp+'/'+v1.esc(k)}
                        evidence={'name_locator':{**ref,'start':found.start(1),'end':found.end(1)},
                                  'id_locator':{**ref,'start':found.start(2),'end':found.end(2)},
                                  'authority_role':'named_award_party','native_name':found[1]}
        if not evidence:raise ValueError('external identity claim not located in exact original '+o['observation_id'])
        archive=clocks[o['observation_id']]
        if archive['original_sha256']!=depth.hash_art(x['original']) or a['as_of_utc']!=archive['as_of_utc']:
            raise ValueError('original timestamp checksum/identity mismatch')
        resolved.append({'observation_id':o['observation_id'],'source':o['source_key'],'provider_record_id':o['source_record_id'],
            'mention':a['mention'],'namespace':ns,'external_id':value,'original_uri':x['original']['s3_uri'],
            'publisher_url':x['original']['source_url'],'archive_as_of_utc':archive['as_of_utc'],
            'sha256':archive['original_sha256'],'receipt_uri':archive['committed_receipt_uri'],
            'receipt_sha256':archive['committed_receipt_sha256'],**evidence})
    return resolved
def evidence_origin(uri):
    m=re.search(r'/member=([^/]+)|/source=([^/]+)|/source_key=([^/]+)',uri or '')
    if m:
        x=next(v for v in m.groups() if v)
        return x
    u=str(uri or '')
    if 'eodhd' in u.casefold():return 'eodhd'
    if 'sec-edgar' in u.casefold() or 'sec.gov' in u.casefold():return 'sec_edgar'
    if 'sec_edgar' in u.casefold():return 'sec_edgar'
    return 'other' if u else 'missing'
def candidate_summary(authority,reg):
    act={}
    for a in authority:act.setdefault(a['namespace']+'|'+a['external_id'],a)
    candidates=[];object_rows=[]
    for k,a in act.items():
        rows=reg['identifiers'].get(k,[])
        named=[r for r in reg['exact_name_queries'] if name_key(r['name_original'])==name_key(a['native_name'])]
        group=defaultdict(list)
        for d in rows:group[d['entity_id']].append(d)
        for d in named:group.setdefault(d['entity_id'],[])
        for uid,rs in group.items():
            coll=reg['candidate_registry_rows'].get(uid,[])
            names=[r for r in coll if 'name_original' in r]
            ident=[r for r in coll if r.get('namespace') in {'CIK','SEC_CIK','UEI','US_UEI','SAM_UEI','LEI'}]
            rs_key=lambda r:(r.get('review_status')=='verified',r.get('known_at') or '',r.get('source_observation_id') or '')
            ids=sorted(ident,key=rs_key,reverse=True)
            ns={'CIK','SEC_CIK'} if a['namespace']=='CIK' else {'UEI','US_UEI','SAM_UEI'}
            different=sorted({x['identifier_value'] for x in ids if x['namespace'].upper() in ns
                             and x['review_status']!='rejected' and x['identifier_value'] not in aliases(a['namespace'],a['external_id'])})
            relevant=[n for n in names if name_key(n['name_original'])==name_key(a['native_name']) and n['review_status']!='rejected']
            labels=Counter(n['name_original'] for n in names if n['review_status']!='rejected')
            dates=[d['known_at'] for d in rs if d.get('known_at')]
            entity=(rs+named)[0]
            if entity['entity_id']!=uid:entity=next(d for d in named if d['entity_id']==uid)
            candidates.append({'external_key':k,'source_label':a['native_name'],'candidate_uuid':uid,'entity_type':entity['entity_type'],
                'lifecycle':entity['lifecycle_status'],'entity_created_at':entity['created_at'],'candidate_identifier_rows':len(rs),
                'identifier_statuses':dict(Counter(d['review_status'] for d in rs)),
                'id_evidence_origins':dict(Counter(evidence_origin(x['evidence_uri']) for x in rs)),
                'exact_name_rows':len(relevant),'exact_name_evidence_origins':dict(Counter(evidence_origin(n['evidence_uri']) for n in relevant)),
                'example_names':labels.most_common(5),'competing_same_namespace_values':different,
                'first_identifier_known_at':min(dates,default=None),
                'exact_name_peer_evidence':[{'name_id':n['name_id'],'evidence_uri':n['evidence_uri'],'source_observation_id':n['source_observation_id'],
                    'known_at':n['known_at'],'review_status':n['review_status']} for n in sorted(relevant,key=rs_key,reverse=True)[:3]],
                'id_row_examples':[{f:x[f] for f in ('identifier_id','review_status','evidence_uri','known_at','source_observation_id')}
                                   for x in sorted(rs,key=rs_key,reverse=True)[:4]]})
        object_rows.append({'external_key':k,'native_name':a['native_name'],'native_originals':sum(1 for x in authority if x['namespace']+'|'+x['external_id']==k),
             'registry_identifier_rows':len(rows),'distinct_id_uuids':len({r['entity_id'] for r in rows}),
             'distinct_nonrejected_id_uuids':len({r['entity_id'] for r in rows if r['review_status']!='rejected'}),
             'exact_name_uuids':len({r['entity_id'] for r in named if r['review_status']!='rejected'})})
    return object_rows,candidates
def collect(root):
    source=authority_from_archive()
    reg=get_registry(source)
    per_id,expanded=candidate_summary(source,reg)
    out(root/'native-proof.json',source);out(root/'rds-read-only-snapshot.json',reg);out(root/'candidate-audit.json',expanded)
    out(root/'initial-review.json',{'worker':WORKER,'external_keys':per_id,'archive_mentions':len(source)})
    print(json.dumps({'archive_mentions':len(source),'external_keys':per_id,'candidate_summary_rows':len(expanded)}),flush=True)
def mapping_decision(key,proof,rows,cands,related):
    ns,val=key.split('|',1)
    present=[r for r in rows if r['review_status']!='rejected']
    uuids={r['entity_id'] for r in present}
    p={'external_key':key,'legal_name':proof['name'],'authority':proof['authority'],
       'corroboration_url':proof['corroboration_url'],'source_identity_status':'confirmed_by_original_and_authority',
       'canonical_test_uuid':None,'exact_identifier_side_uuid':None,
       'registry_rows':len(rows),'distinct_nonrejected_exact_id_uuids':len(uuids),
       'prior_live_statuses':sorted({r['review_status'] for r in rows}),'listing_evidence':None}
    if len(uuids)>1:return {**p,'status':'hold_multiple_exact_identifier_uuids'}
    if not uuids:return {**p,'status':'external_id_verified_registry_uuid_missing'}
    uid=next(iter(uuids));p['exact_identifier_side_uuid']=uid
    if not all(r['entity_type']=='organization' for r in present) or not any(r['lifecycle_status'] in {'active','provisional'} for r in present):
        return {**p,'status':'hold_registry_lifecycle_or_type'}
    namecheck=next((q for q in cands if q['candidate_uuid']==uid and q['exact_name_rows']>0),None)
    if not namecheck:return {**p,'status':'hold_no_matching_registry_alias'}
    if namecheck['competing_same_namespace_values']:return {**p,'status':'hold_competing_identifiers_on_uuid'}
    extra=sorted({r['candidate_uuid'] for r in cands if r['candidate_uuid']!=uid and r['exact_name_rows']>0 and
        r['lifecycle'] in {'active','provisional'}})
    if extra:
        listing=proof.get('related_listing')
        if listing:
            p['listing_evidence']={**listing,'supported_registry_candidate_uuids':[
                id for id in extra if any(r.get('namespace')==listing['namespace'] and r.get('identifier_value')==listing['value']
                                          and r['review_status']!='rejected' for r in related.get(id,[]))]}
        return {**p,'status':'hold_issuer_listing_grain_conflict','other_registry_uuids':extra}
    return {**p,'status':'verified_for_sandbox_exact_identifier','canonical_test_uuid':uid,
        'prior_lifecycle':namecheck['lifecycle'],'binding_evidence_row_ids':sorted({r['identifier_id'] for r in present}),
        'binding_original_count':len({r['source_observation_id'] for r in present})}

def check_proof(key,p,archive):
    from urllib.parse import urlsplit
    ns,val=key.split('|',1);u=urlsplit(p['corroboration_url'])
    allowed=('sec.gov','www.sec.gov','data.sec.gov') if ns=='CIK' else ('sam.gov','www.sam.gov')
    if u.scheme!='https' or u.hostname not in allowed or p['identifier']!=val or not p.get('corroboration_basis'):
        raise ValueError('unexpected authority source '+key)
    for a in archive:
        if name_key(a['native_name'])!=name_key(p['name']):
            raise ValueError('corroborated legal name not exact after punctuation/case normalization '+key)
        if ns=='CIK' and a['provider_record_id'] in u.path:
            raise ValueError('second SEC proof must be separate from the tested source original')
def decide(root):
    from datetime import datetime,timezone
    now=datetime.now(timezone.utc)
    prior=jd(root/'native-proof.json'); ext=jd(root/'external-proofs.json')
    reg=jd(root/'rds-read-only-snapshot.json')
    per_id,cs=candidate_summary(prior,reg)
    head={p['external_key']:p for p in per_id};authority=defaultdict(list)
    for a in prior:authority[a['namespace']+'|'+a['external_id']].append(a)
    if set(authority)!=set(ext):raise ValueError('incomplete second-source review')
    decisions=[]
    for key,archive in authority.items():
        proof=ext[key];check_proof(key,proof,archive)
        r=mapping_decision(key,proof,reg['identifiers'].get(key,[]),[q for q in cs if q['external_key']==key],reg['candidate_registry_rows'])
        r['native_original_count']=len(archive)
        r['observations']=[a['observation_id'] for a in archive]
        r['original_proof']=archive
        r['authority_record']=proof
        r['verified_mapping_known_at']=now.isoformat() if r['canonical_test_uuid'] else None
        decisions.append(r)
    clean={d['external_key']:d for d in decisions if d['status']=='verified_for_sandbox_exact_identifier'}
    assert len({d['canonical_test_uuid'] for d in clean.values()})==len(clean)
    def resolve(k,t,claimed_type='organization'):
        a=clean.get(k)
        if not a or claimed_type!='organization' or t is None or t<r2.utc(a['verified_mapping_known_at']):
            return None
        return a['canonical_test_uuid']
    controls=[]
    for a in prior:
        k=a['namespace']+'|'+a['external_id'];h=r2.utc(a['archive_as_of_utc'])
        c=next(d for d in decisions if d['external_key']==k)
        controls.append({'observation_id':a['observation_id'],'source':a['source'],'external_key':k,
            'native_name':a['native_name'],'archive_as_of_utc':a['archive_as_of_utc'],
            'at_historical_cutoff_uuid':resolve(k,h),'at_review_cutoff_uuid':resolve(k,now),
            'outcome':c['status'],'doi_or_url':c['corroboration_url'],'original_sha256':a['sha256'],
            'timestamp_semantics':'archived original retrieval, not publisher release',
            'mode':'reviewed exact-identifier readback, not independent inference accuracy'})
    # Separate invariants so ambiguous/previously unknown evidence cannot leak
    # into historical graph snapshots just because the documents were old.
    assert all(e['at_historical_cutoff_uuid'] is None for e in controls)
    assert sum(bool(e['at_review_cutoff_uuid']) for e in controls)==sum(len(authority[k]) for k in clean)
    assert all(not resolve(k,now,'product') for k in clean)
    assert all(not resolve(k,now) for k in authority if k not in clean)
    assert not resolve('CIK|0000000001',now)
    snap_sha=sha((root/'rds-read-only-snapshot.json').read_bytes())
    summary={'worker':WORKER,'reviewed_at_utc':now.isoformat(),'archive_occurrences':len(prior),'distinct_external_ids':len(authority),
             'externally_corroborated_ids':len(decisions),'checkpoint_sha256':snap_sha,'review_state_by_distinct_id':dict(Counter(r['status'] for r in decisions)),
             'review_readback_links':sum(bool(d['at_review_cutoff_uuid']) for d in controls),
             'historical_readback_links':sum(bool(d['at_historical_cutoff_uuid']) for d in controls),
             'rds_writes':0,'athena_writes':0,'independent_accuracy_estimate':None}
    out(root/'verification-summary.json',summary)
    out(root/'verified-mapping-overlay.json',{'schema_version':'sandbox-reviewed-issuer-bindings@1.0.0','reviewed_at_utc':now.isoformat(),
        'provisional_registry_objects_not_promoted':True,'source_registry_sha256':snap_sha,
        'eligibility':'exact external identifier, organization scope, and review known by as-of cutoff',
        'mappings':list(clean.values()),'holds':[d for d in decisions if d['canonical_test_uuid'] is None]})
    cols=['external_key','legal_name','status','authority','corroboration_url','source_identity_status','canonical_test_uuid',
          'exact_identifier_side_uuid','other_registry_uuids','registry_rows','distinct_nonrejected_exact_id_uuids',
          'native_original_count','verified_mapping_known_at','prior_lifecycle','listing_evidence','observations']
    flat=[{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in row.items()} for row in decisions]
    csv_out(root/'mapping-decisions.csv',flat,cols)
    csv_out(root/'control-readback.csv',controls,list(controls[0]))
    rep=[
        '# External identity and UUID mapping review','',
        f"Read-only review on m7i `{WORKER}`. Checked {len(prior)} source occurrences against their exact committed originals and separate public authority records. They represent {len(authority)} distinct identifiers.",
        '',
        f"- Verified {len(clean)} unambiguous existing UUID bindings in the sandbox overlay. Repeated candidate rows on the same UUID count once. No registry status or lifecycle was changed.",
        '- Ascendis Pharma and Canon have valid SEC issuer identifiers. Each also has a same-name organization row created from a different exchange listing. Both issuer UUIDs and the listing evidence are in the review file. Hold cross-source canonical decisions until the listing is treated as a listing and references are reconciled.',
        '- SAM.gov corroborates the Sanofi Pasteur UEI. An exact UEI and scoped legal-name search did not produce a UUID. Do not assign the parent company or invent a UUID in the test.',
        f"- The exact-identifier readback returned a sandbox UUID for {summary['review_readback_links']}/{len(controls)} reviewed mentions at the new review cutoff and 0 at their old archive cutoffs. These are known-control readbacks, not a live UUID precision estimate.",
        '- The new verification timestamps are not backdated. Historical records can be labelled for retrospective error measurement, but the new overlay is not eligible for point-in-time graph features before this review.',
        '',
        '## Recommended next sandbox test',
        '',
        '1. Freeze the calibrated worker, source profiles, exact-original reader, clock policy and the verified-identity snapshot. Confirm available originals and keep any unavailable records in the owner queue. No editorial news in this run.',
        '2. Sample about 1,200 new observations from 40–60 eligible sources on m7i, contingent on inventory coverage. Keep 600 for development, 300 for a calibration check and 300 as a blind holdout. Separate source document, event and near-duplicate groups. Report actual coverage by source and format. Include underperforming procurement routes and documents with no in-scope mention.',
        '3. Target at least 200 fully annotated passages in the holdout and an independent panel of 100 UUID controls, including positives and abstentions. Compare native-purpose and ISIC fields separately, and preserve verified and associated ISIC labels as different fields. Score exact typed mention precision, recall and F1 per route. Score UUID precision, coverage and wrong-link rate on supplied mentions before the end-to-end replay.',
        '4. Add a small prospectively observed UUID lane using originals acquired after the frozen review cutoff. Historical UUID testing keeps its original cutoff. Use both to tell identity coverage apart from extraction and linking quality.',
        '5. Expand the batch only after reviewing procurement misses and the registry exclusions. Run whole-batch timing and memory on m7i. Review the sandbox outputs before any registry promotion or Athena publication.',
        '',
        '[Decisions](mapping-decisions.csv) · [Sandbox bindings](verified-mapping-overlay.json) · [Timed lookup audit](control-readback.csv)',
    ]
    (root/'README.md').write_text('\n'.join(rep)+'\n')
    print(json.dumps(summary),flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('phase',choices=('collect','decide'));p.add_argument('root',type=Path)
    a=p.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('wrong EC2 worker')
    globals()[a.phase](a.root)
if __name__=='__main__':main()
