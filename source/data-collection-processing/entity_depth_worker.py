"""Evidence-first entity extraction and dual ISIC fields. Sandbox m7i only."""
import argparse,csv,gzip,hashlib,json,os,re,sqlite3,sys
from collections import Counter,defaultdict
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID,uuid5

OLD='/home/ec2-user/semiotic-run/non-news-expanded-calibration-2026-12-10'
NARROW='/home/ec2-user/semiotic-run/non-news-calibration-1000-2026-12-10'
sys.path.insert(0,OLD)
from nonnews_calibration_worker import (BOARD,WORKER,IND_RULES,sha,encoded,read_rows,write_rows,out,entity_key,textnorm,
    valid_name,extract_candidates,base_entities,broaden_native_cells,valid_art,evidence,admit_one,exact_committed_original_refs,
    predict,source_isic,hash_art,root_event,record_time,csv_out,source_purpose,get,fingerprint,value_of,FAMILY_PURPOSE)
FAMILY_PURPOSE.update(json.loads((Path(OLD)/'expanded-sources.json').read_text()))
def source_digest(row):
    # Same native record canonicalization used by the committed collector.
    return sha(json.dumps(row,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8'))

VERSION='entity-evidence-depth@2.0.0'
DUAL='isic-verification-and-association@1.0.0'
RUNTIME_PARENT=Path('/home/ec2-user/semiotic-run')
FDA={'032':('fda_dd_compliance_actions','LegalName','regulated_organization'),
     '033':('fda_dd_import_refusals','FirmName','regulated_organization'),
     '034':('fda_dd_inspections_citations','LegalName','inspected_organization')}
FOCUS=set(FDA)|{'073'}
SEC_INDEX_PARTY_FORMS={'DFAN14A','DEFA14A','DFAN14A/A','DEFA14A/A','425','425/A'}
SEC_INDEXED_PARTY_ROLES={'registrant','issuer','subject_organization','filing_party'}
OTHER={'005','043','062','100','038','041','036','047','015','058','002'}
FOCUS_SOURCES={r[0]:k for k,r in FDA.items()}|{'wto_eping_sps_tbt_notifications':'073',
   'sec_edgar':'005','sam_gov_opportunities':'062','usa_spending':'043'}
BUCKET='data-collection-059416028963-us-east-1-an'
NAMESPACE=UUID('c859eea7-696f-50bf-bb79-9a8f49ea04d6')
UN_ISIC='https://unstats.un.org/UNSDWebsite/statcom/session_55/documents/BG-4e-ISIC5_Exp_Notes-E.pdf'

def artifact_path(root,x,cached):
    h=hash_art(x['original']);f=root/'originals'/h
    if not f.is_file():f=cached.get(h)
    if not f or not f.is_file():raise ValueError('original_archive_bytes_not_staged')
    b=f.read_bytes()
    if sha(b)!=h:raise ValueError('archived_original_checksum_conflict')
    return b

def old_state():
    obs=set();rid=set();groups=set();hum=set()
    for home in (OLD,NARROW):
        for stage in ('round1','round2','round3','verify'):
            p=Path(home)/(stage+'-scored.jsonl.gz')
            if not p.exists():continue
            for z in read_rows(p):
                obs.add(z['observation_id'])
                rid.add((z['source_key'],z['provider_record_id']))
                groups.add(z['known_event_group'])
                hum.update((z['source_key'],n[1],n[2]) for n in z['reference']['entity_controls'])
    return obs,rid,groups,hum

def receipt_worker(root,row):
    job=row['job_id']; folder=root/'metadata-jobs'
    receipt=(folder/(job+'.receipt')).read_bytes()
    if sha(receipt)!=row['manifest_sha256']:raise ValueError('receipt hash mismatch')
    meta=json.loads(receipt)
    if meta['status']!='verified' or meta['job_id']!=job or meta['rows']!=row['output_rows'] or meta['output_uri']!=row['output_uri']:
        raise ValueError('receipt registered job mismatch')
    u=urlsplit(meta['output_uri'])
    expected=re.fullmatch(r'/research-data/constellation-backfill/metadata-engine/runtime-v2/jobs/'+job+r'/data/([a-f0-9]{64})/part\.parquet',u.path)
    if not expected or u.scheme!='s3' or u.netloc!=BUCKET:raise ValueError('unbound published parquet')
    f=folder/(job+'.parquet')
    with f.open('rb') as fh: 
        h=hashlib.sha256()
        for v in iter(lambda:fh.read(1<<20),b''):h.update(v)
    if h.hexdigest()!=expected[1]:raise ValueError('published parquet hash mismatch')
    import pyarrow.parquet as pq
    pp=pq.ParquetFile(f)
    if pp.metadata.num_rows!=meta['rows']:raise ValueError('published parquet count mismatch')
    r={'job_id':job,'key':u.path[1:],'sha256':expected[1],'bytes':f.stat().st_size,
       'publication_receipt_uri':row['receipt_uri'],'receipt_sha256':row['manifest_sha256']}
    for b in pp.iter_batches(batch_size=64,columns=['labelled_json']):
        for z in b.column(0).to_pylist():
            ob=json.loads(z)
            if ob['source_key']!=row['source']:raise ValueError('mixed source publication')
            yield ob,r

def cached_paths(root):
    paths={}
    for base in [RUNTIME_PARENT/'non-news-calibration-1000-2026-12-10',Path(OLD),root]:
        p=base/'preexisting-originals.json'
        if p.is_file():paths.update({h:Path(f) for h,f in json.loads(p.read_text()).items() if Path(f).is_file()})
        if (base/'originals').is_dir():paths.update({f.name:f for f in (base/'originals').iterdir() if re.fullmatch('[a-f0-9]{64}',f.name)})
    return paths

def intake(root):
    old,old_records,old_groups,_=old_state()
    with (root/'selection-plan.csv').open(encoding='utf-8-sig') as f:
        spec={r['id']:{**r,'profile':int(r['profile'])} for r in csv.DictReader(f)}
    frame=defaultdict(dict)
    prior=list(read_rows(Path(OLD)/'frame.jsonl.gz'))
    for r in prior:
        e=r['entry']; o=r['observation']
        if e['id'] not in FOCUS|OTHER or not r.get('candidate_refs'):continue
        if o['observation_id'] in old or (o['source_key'],o['source_record_id']) in old_records or r['split_group'] in old_groups:continue
        frame[e['id']].setdefault(o['source_record_id'],r)
    receipts=json.loads((root/'job-refs.json').read_text())
    faults=Counter()
    for rr in receipts:
        cat=FOCUS_SOURCES.get(rr['source'])
        if not cat:continue
        e=spec[cat]
        try:
            for o,job in receipt_worker(root,rr):
                if o.get('quality_status')!='accepted' or o.get('raw_completeness_status')!='complete':continue
                k=o['source_record_id'];rid=o['observation_id']
                if rid in old or (o['source_key'],k) in old_records or k in frame[cat]:continue
                reference,_=exact_committed_original_refs(o,e['profile'])
                refs=[a for a in reference if valid_art(a)]
                date,kind=record_time(o)
                if not refs or not date:continue
                from nonnews_calibration_worker import frame_key
                ck,b=frame_key(o,cat,hash_art(refs[0]))
                group=fingerprint('group',cat,ck)
                if group in old_groups:continue
                frame[cat][k]={'entry':e,'observation':o,'receipt':job,'frame_time':date,
                  'frame_time_basis':kind,'split_group':group,'group_basis':b,'candidate_refs':refs,'frame':'fresh_committed_receipt'}
        except (OSError,ValueError,KeyError) as exc:faults[f"{cat}:{type(exc).__name__}:{str(exc)[:80]}"]+=1
    selected=[];required={};paths=cached_paths(root)
    for c,v in sorted(frame.items()):
        cap=115 if c in FOCUS else 45
        # No label is inspected during selection. Hash ordering makes equally
        # eligible records reproducible independent of receipt arrival.
        chosen=sorted(v.values(),key=lambda x:fingerprint('entity-depth-selection',x['observation']['observation_id']))[:cap]
        for i in chosen:
            for a in i['candidate_refs']:
                h=hash_art(a)
                if h not in paths:required[h]=a
        selected.extend(chosen)
    write_rows(root/'candidate-frame.jsonl.gz',selected)
    out(root/'original-requests.json',required)
    out(root/'intake-summary.json',{'worker':WORKER,'published_job_receipts':len(receipts),'candidates':len(selected),
      'by_source':dict(Counter(r['observation']['source_key'] for r in selected)),
      'fresh_committed_candidates':sum(r['frame']=='fresh_committed_receipt' for r in selected),
      'archives_to_relay':len(required),'excluded_scored_observations':len(old),'metadata_faults':dict(faults)})
    print((root/'intake-summary.json').read_text(),flush=True)

def new_mention(x,name,typ,role,locator,kind,subtype=None,ns=None,native=None,extra=None):
    return {'name':name,'entity_type':typ,'role':role,'entity_subtype':subtype,
            'occurrence_method':kind,'evidence':evidence(x,{'text':name,'locator':locator}),
            'proposed_namespace':ns,'proposed_native_id':native['text'] if native else None,
            'identity_evidence':evidence(x,native) if native else None,**(extra or {})}

def section(c):
    return c if len(c)==1 else ISIC_SECTION_BY_CODE.get(c)
ISIC_SECTION_BY_CODE={'12':'C','81':'O','8121':'O','8130':'O'}

def pointer(base,field):
    return base+'/'+str(field).replace('~','~0').replace('/','~1')
def loc(base,field):
    return {'type':'json_pointer','pointer':pointer(base,field)}
def native_evidence(base,field,value):
    return {'text':str(value),'locator':loc(base,field)}

def fda_v2(x,b,cat):
    o=x['row']['observation'];ref=urlsplit(x['original']['source_url']);source,field,role=FDA[cat]
    endpoint={'032':'compliance_actions','033':'import_refusals','034':'inspections_citations'}[cat]
    if o['source_key']!=source or ref.scheme!='https' or ref.netloc!='api-datadashboard.fda.gov' or ref.path.rstrip('/')!='/v1/'+endpoint:
        raise ValueError('wrong FDA route')
    pid=o['source_record_id']
    # Bind using the capture adapter's full-row hash. The legal name is read
    # ONLY from the original JSON row, not from the committed control label.
    obj=json.loads(b);rows=obj.get('result')
    if obj.get('statuscode')!=400 or not isinstance(rows,list) or obj.get('resultcount')!=len(rows):
        raise ValueError('invalid FDA source response')
    matches=[i for i,r in enumerate(rows) if isinstance(r,dict) and source_digest(r)==pid]
    if not matches:return None,[]
    anchor=rows[matches[0]]
    base='/result/'+str(matches[0]);name=anchor.get(field)
    related=[]
    if isinstance(anchor.get('FEINumber'),str) and re.fullmatch(r'[0-9]{5,15}',anchor['FEINumber']):
        related.append({'namespace':'FDA_FEI','id':anchor['FEINumber'],'identity_scope':'establishment_not_legal_issuer',
          'evidence':evidence(x,native_evidence(base,'FEINumber',anchor['FEINumber']))})
    ent=(new_mention(x,name,'organization',role,loc(base,field),'native_fda_bound_record_hash','company',
                    extra={'related_identifiers':related,'source_native_occurrences':len(matches)}) if valid_display(name) else None)
    extras=[]
    for k in ('IndustryCodeDescription','ProductCategory','ProductType'):
        v=anchor.get(k)
        if isinstance(v,str) and textnorm(v) in {'tobacco products','tobacco'}:
            extras.append(association(x,'12','product_context','product_category_candidate','native_fda_category_related_activity',
                                      native_evidence(base,k,v),
                                      note='Subject-matter association to manufacture of tobacco products. Not evidence of what the firm does.'))
    return ent,extras

def member_type(name,code=None):
    # This WTO field identifies a member jurisdiction, not its filing office.
    if textnorm(name) in {'european union','european communities'}:
        return 'organization','intergovernmental_body'
    if 'customs territory' in textnorm(name) or textnorm(name) in {'hong kong, china','macao, china','chinese taipei'}:
        return 'place','administrative_area'
    if isinstance(code,str) and re.fullmatch(r'C\d{3}',code):
        return 'place','country'
    return 'place',None

def valid_display(name):
    # Permit short native organization names. Exclude placeholders, not acronyms.
    return isinstance(name,str) and 2<=len(name.strip())<=240 and any(c.isalpha() for c in name) and (
       textnorm(name) not in {'not reported','not available','unknown','unidentified','none','n/a','not applicable','null','redacted'}) and '<' not in name and not name.startswith(('http:','https:'))

def wto_v2(x,b):
    o=x['row']['observation']; z=json.loads(b);rid=str(o['source_record_id'])
    if not isinstance(z,dict) or not isinstance(z.get('items'),list):return
    u=urlsplit(x['original'].get('source_url') or '')
    if u.scheme!='https' or not (u.hostname=='wto.org' or (u.hostname or '').endswith('.wto.org')):return
    rows=[(i,a) for i,a in enumerate(z['items']) if isinstance(a,dict) and str(a.get('id'))==rid]
    if len(rows)!=1:return
    i,a=rows[0];name=a.get('notifyingMember');code=a.get('notifyingMemberCode')
    if not valid_display(name):return
    base='/items/'+str(i);typ,sub=member_type(name,code)
    native=native_evidence(base,'notifyingMemberCode',code) if isinstance(code,str) and re.fullmatch(r'[A-Z][0-9]{3,5}',code) else None
    return new_mention(x,name,typ,'notifier',loc(base,'notifyingMember'),'native_wto_notifying_member',sub,
                       'wto_member_code' if native else None,native)

def sec_multi(x,b):
    o=x['row']['observation'];ctx=o.get('payload') or {}
    from metadata_engine.sec_documents import validate_submission
    registered=ctx.get('issuer_rows') or []
    ciks={str(y.get('cik')).zfill(10) for y in registered if str(y.get('cik') or '').isdigit()}
    if not ciks or not ctx.get('form') or not b.startswith((b'<SEC-DOCUMENT',b'<IMS-DOCUMENT')):
        return []
    validate_submission(b,str(o['source_record_id']),list(ciks),ctx['form'])
    end=b.find(b'</SEC-HEADER>')
    if end<0:return []
    header=b[:end].decode('ascii','replace')
    # Only explicitly filed actor roles. A reporting-owner CIK and an issuer
    # CIK may coexist; neither is silently converted to a registrant.
    pat=re.compile(r'(?m)^(FILER|ISSUER|REPORTING-OWNER|REPORTING OWNER|SUBJECT COMPANY|FILED BY):[ \t]*\r?$')
    blocks=list(pat.finditer(header))
    result={}
    for i,m in enumerate(blocks):
        if m[1]=='FILER':role='registrant'
        elif m[1]=='ISSUER':role='issuer'
        elif m[1]=='SUBJECT COMPANY':role='subject_organization'
        elif m[1]=='FILED BY':role='filing_party'
        else:continue
        block=header[m.end():blocks[i+1].start() if i+1<len(blocks) else len(header)]
        n=re.search(r'(?m)^[ \t]*COMPANY CONFORMED NAME:[ \t]*([^\r\n]+)',block)
        c=re.search(r'(?m)^[ \t]*CENTRAL INDEX KEY:[ \t]*([0-9]{1,10})',block)
        if not (n and c and valid_display(n[1].strip())):continue
        id_=c[1].zfill(10)
        if id_ not in ciks:continue
        name=n[1].strip()
        if role=='filing_party' and not (
            re.search(r'\b(?:incorporated|corporation|corp|inc|llc|llp|ltd|limited|plc|lp|co)\.?$',name,re.I)
            or re.search(r'(?m)^[ \t]*STATE OF INCORPORATION:[ \t]*[A-Z0-9]{2}\b',block)
        ):
            # A filer may be a person. EDGAR's conformed-name field alone
            # does not establish that a filing party is an organization.
            continue
        def lx(field):
            return {'type':'sec_header_block','block_index':i+1,'header_role':m[1],
                    'key':field,'block_normalized_start':m.start()}
        result.setdefault((role,id_),new_mention(x,name,'organization',role,lx('COMPANY CONFORMED NAME'),
            'native_sec_role_and_cik','company','cik',{'text':id_,'locator':lx('CENTRAL INDEX KEY')}))
    return list(result.values())

def association(x,code,scope,kind,method,a,note=None):
    return {'code':code,'section':section(code),'revision':5,'scope':scope,'association_kind':kind,
      'verification_status':'candidate','assignment_method':method,'evidence':[evidence(x,a)],
      'note':note}

def object_activity_associations(x):
    if x['row']['entry']['id'] not in {'043','062','042'}:
        return []
    cells=x['raw']['cells']
    a=get(cells,'title','description','award description','award_description')
    if not a or not a.get('locator'):
        return []
    return [
        association(x,code,'object','content_candidate','document_object_activity_cue',
                    {'text':m[0],'locator':a['locator'],'field_text_start':m.start(),'field_text_end':m.end()},
                    'Candidate based on an activity phrase in the native scope field.')
        for code,rx in IND_RULES for m in rx.finditer(a['text'][:2200])
    ]

def dual_isic(x,alt,fda=None,review=None):
    associated=list(fda or ())
    associated.extend(object_activity_associations(x))
    for name,key in [('isic_native','native_crosswalk')]:
        a=alt.get(name)
        if a:
            associated.append({'code':a['value'],'section':a['value'],'revision':5,'scope':a['scope'],
                'association_kind':key,'verification_status':'candidate','assignment_method':a['method'],
                'evidence':[a['evidence']], 'note':'Candidate classification, not verified company industry.'})
    verified=review_verified(x,review) if review else None
    if verified:
        # Include the verified primary in the inventory of related activities
        # with the same verification ID so it isn't a second assertion.
        associated.insert(0,{**verified,'association_kind':'verified_primary'})
        from semiotic_sectors import ISIC
        cell=x['raw']['cells'][review['native_cell']]
        for a in review.get('additional_associations',[]):
            q=a.get('excerpt');code=a.get('code')
            if code in ISIC and isinstance(q,str) and len(q)>=8 and cell['text'].count(q)==1:
                z=association(x,code,'object','contract_component_candidate','reviewed_component_of_verified_activity',
                      {'text':q,'locator':cell['locator']},a.get('note'))
                z['section']=ISIC[code]['section'];associated.append(z)
    unique={}
    for a in associated:
        k=(a['code'],a['scope'],a['association_kind'],a['assignment_method'])
        if k not in unique:unique[k]=a
        else:
            known={e['evidence_id'] for e in unique[k]['evidence']}
            unique[k]['evidence'] += [e for e in a['evidence'] if e['evidence_id'] not in known]
    source=source_isic(x)
    return {'isic_verified':verified,'isic_associated':list(unique.values()),'isic_source_group':source,
      'isic_verified_reason':'reviewed_exact_original_activity' if verified else 'no_reviewed_activity_or_verified_point_in_time_assertion',
      'schema_version':DUAL}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=('intake','freeze','diagnose','verify','fixtures'))
    p.add_argument('root',type=Path)
    a=p.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('entity-depth worker identity mismatch')
    globals()[a.stage](a.root)

def review_verified(x,r):
    """Observation-level review pinned to one exact original and native cell."""
    if not isinstance(r,dict) or r.get('review_status')!='verified':return None
    o=x['row']['observation']
    if r.get('observation_id')!=o['observation_id'] or r.get('sha256')!=hash_art(x['original']):return None
    if r.get('scope') not in {'object','actor'} or not r.get('reviewer') or not r.get('rationale'):return None
    key=r.get('native_cell'); a=x.get('raw',{}).get('cells',{}).get(key)
    excerpt=r.get('excerpt')
    if not (isinstance(a,dict) and a.get('locator') and isinstance(excerpt,str) and len(excerpt)>=12 and a['text'].count(excerpt)==1):
        return None
    if not isinstance(r.get('code'),str) or not re.fullmatch(r'(?:[A-V]|\d{2}|\d{4})',r['code']):return None
    from semiotic_sectors import ISIC
    code=r['code'];tax=ISIC.get(code)
    if not tax:return None
    if r['scope']=='actor':
        u=r.get('verified_actor_uuid')
        if not u or not any(e.get('entity_id')==u and e.get('registry_status')=='verified'
                            for e in x.get('runner',{}).get('entity_links') or []):return None
    ev=evidence(x,{'text':excerpt,'locator':a['locator']})
    level=tax.get('level')
    prefix=tax.get('section')
    sec=code if level=='section' else prefix or section(code)
    if not sec:return None
    return {'code':code,'section':sec,'revision':5,'scope':r['scope'],
        'verification_status':'verified','assignment_method':'reviewed_original_activity',
        'reviewer':r['reviewer'],'note':r['rationale'],'taxonomy_reference':r.get('taxonomy_reference',UN_ISIC),'evidence':[ev],
        'verification_id':fingerprint('verified-isic',o['observation_id'],code,ev['evidence_id'])}

def normalized_refs(x):
    """Separate native control for evaluation, read from the committed source row."""
    from nonnews_calibration_worker import references,committed_context
    cat=x['row']['entry']['id']
    original=references(x)['entity_controls']
    _,d=committed_context(x)
    target=set(tuple(r) for r in original)
    if cat in FDA:
        # Canonical value binding, no extraction method called here.
        _,field,role=FDA[cat]
        target={('organization',role,entity_key(d[field]))} if valid_display(d.get(field)) else set()
    elif cat=='073':
        n=d.get('notifyingMember');code=d.get('notifyingMemberCode')
        target={(member_type(n,code)[0],'notifier',entity_key(n))} if valid_display(n) else set()
    elif cat=='005':
        # EDGAR matching rows can represent issuer roles outside a form's
        # registrant set. Existing control is a declared registrant subset.
        form=str((x['row']['observation'].get('payload') or {}).get('form') or '')
        if form in {'3','4','5','3/A','4/A','5/A'}:
            target={('organization','issuer',t[2]) for t in target}
        elif form in SEC_INDEX_PARTY_FORMS:
            target={('organization','indexed_filing_party',t[2]) for t in target}
    return target, {g[1] for g in target}

def prediction_keys(ments,roles):
    def control_role(role):
        if 'indexed_filing_party' in roles and role in SEC_INDEXED_PARTY_ROLES:
            return 'indexed_filing_party'
        return role
    return {(m['entity_type'],role,entity_key(m['name'])) for m in ments
            if (role:=control_role(m['role'])) in roles}

def apply(x,root,cache,review=None):
    broaden_native_cells(x,root,cache)
    alt=extract_candidates(x)
    # Replay the previously calibrated native baseline; same record, same controls.
    conf={'mode':'calibrated','purpose_cue_sources':['007'],'object_cue_sources':[],'entity_doc_sources':[]}
    baseline=predict(x,alt,conf,{})['entities']
    cat=x['row']['entry']['id'];new=list(baseline);fda=[]
    faults=[]
    if cat in FOCUS|{'005'}:
        try:
            raw=artifact_path(root,x,cache)
            if cat in FDA:
                m,fda=fda_v2(x,raw,cat)
                if m:
                    new=[a for a in new if a['role']!=m['role']]+[m]
                else:faults.append('no_exact_bound_fda_organization')
            elif cat=='073':
                m=wto_v2(x,raw)
                if m:new=[a for a in new if a['role']!='notifier']+[m]
                else:faults.append('no_exact_wto_notifier')
            else:
                ments=sec_multi(x,raw)
                if ments:
                    # Replace simple one-CIK cover extraction if the filer
                    # and role can be verified in the native header.
                    form=(x['row']['observation'].get('payload') or {}).get('form')
                    if form in SEC_INDEX_PARTY_FORMS or any(y['role'] in {'issuer','registrant'} for y in ments):
                        new=[a for a in new if a['role'] not in {'registrant','issuer'}]
                    new+=ments
        except (OSError,ValueError,TypeError,KeyError) as exc:
            faults.append(type(exc).__name__+':'+str(exc)[:110])
    for i,m in enumerate(new):
        if m.get('registry_status'):continue
        # Keep a scoped source identifier and its evidence. Never mint/verify
        # a legal-entity UUID from a name or the location's FEI.
        v=m.get('proposed_native_id'); ns=m.get('proposed_namespace')
        if v and ns:
            m['node_id']=str(uuid5(NAMESPACE,ns+':'+str(v)))
            m['registry_status']='source_identified_candidate'
        else:
            m['node_id']=str(uuid5(NAMESPACE,x['row']['observation']['observation_id']+'|'+m['role']+'|'+entity_key(m['name'])))
            m['registry_status']='mention_only'
        m['canonical_uuid']=None
    uniq={}
    for m in new:
        key=(m['entity_type'],m['role'],entity_key(m['name']),m.get('proposed_native_id'))
        uniq.setdefault(key,m)
    new=list(uniq.values())
    if not all(z['evidence']['original_sha256']==hash_art(x['original']) and bool(z['evidence']['locator']) for z in new):
        raise ValueError('entity detached from exact original')
    if review:
        # Revalidate the reviewed cell against the original, not only the
        # retained view or metadata envelope. No lookup falls back to a title.
        actual=artifact_path(root,x,cache)
        cell=x['raw']['cells'].get(review['native_cell']) or {}
        if cell.get('locator',{}).get('type')!='json_pointer':raise ValueError('unsupported reviewed cell locator')
        data=json.loads(actual)
        for part in cell['locator']['pointer'].split('/')[1:]:
            part=part.replace('~1','/').replace('~0','~')
            data=data[int(part)] if isinstance(data,list) else data[part]
        if not isinstance(data,str) or data.count(review['excerpt'])!=1:raise ValueError('reviewed excerpt absent from archived original')
    d=dual_isic(x,alt,fda,review)
    return baseline,new,d,faults

def admit_thunk(args):
    r,paths,root=args
    h={hash_art(a) for a in r['candidate_refs']}
    return admit_one((r,{k:paths[k] for k in h if k in paths},root))

def freeze(root):
    from concurrent.futures import ProcessPoolExecutor
    past,past_ids,groups,_=old_state()
    cache=cached_paths(root)
    rows=list(read_rows(root/'candidate-frame.jsonl.gz'));elig=defaultdict(list)
    gaps=Counter();dup=set()
    with ProcessPoolExecutor(max_workers=2) as pool:
        for z in pool.map(admit_thunk,((r,cache,root) for r in rows),chunksize=4):
            if z['status']!='admitted':
                gaps[z.get('reason') or z['status']]+=1
                continue
            x=z['row'];o=x['observation'];k=o['observation_id'];group=root_event(z)
            if k in past or (o['source_key'],o['source_record_id']) in past_ids or group in groups or group in dup:continue
            dup.add(group);z['known_event_group']=group
            elig[x['entry']['id']].append(z)
    dev=[];hold=[]
    for cat,rs in sorted(elig.items()):
        rs.sort(key=lambda x:(x['row']['frame_time'],fingerprint(x['row']['observation']['observation_id'])))
        # All later records in each source go to verification. Breadth on
        # unrelated sources does not dilute the focused controls.
        n_test=min(75 if cat in FOCUS else 24,max(1,round(len(rs)*.65)))
        dev+=rs[:-n_test];hold+=rs[-n_test:]
    manifests=[]
    for phase,rs in [('development',dev),('verify',hold)]:
        p=root/(phase+'-sealed.jsonl.gz')
        write_rows(p,rs);os.chmod(p,0o600)
        manifests.append({'stage':phase,'count':len(rs),'sealed_sha256':sha(p.read_bytes()),
          'by_source':dict(Counter(x['row']['observation']['source_key'] for x in rs))})
    assert not {x['row']['observation']['observation_id'] for x in hold}&past
    m={'worker':WORKER,'version':VERSION,'folds':manifests,'raw_frame_records':len(rows),
      'admission_exclusions':dict(gaps),'overlap_prior_test':0,'same_explicit_event_group_overlap':0,
      'depends_on_receipt_verified_committed_jobs':True,
      'reuse':'new admitted observations and native rows, same provider schema allowed',
      'benchmark':'native role/name controls, not independent span or entity-UUID gold'}
    out(root/'cohort-manifest.json',m)
    print(json.dumps(m,ensure_ascii=False),flush=True)
    if not hold:raise ValueError('No fresh verification originals were admitted')


def review_examples(root,cache):
    p=root/'reviewed-isic-seeds.json'
    all_reviews={r['observation_id']:r for r in json.loads(p.read_text())} if p.exists() else {}
    actual=[]
    for n in ('round1','round2','round3'):
        for x in read_rows(Path(OLD)/(n+'-sealed.jsonl.gz')):
            o=x['row']['observation']
            if o['observation_id'] not in all_reviews:continue
            _,ments,fields,_=apply(x,root,cache,all_reviews[o['observation_id']])
            assert fields['isic_verified'], 'verified demonstration did not match the raw original and rubric'
            actual.append({'observation_id':o['observation_id'],'source':o['source_key'],'data':fields,'raw_uri':x['original']['s3_uri']})
    assert len(actual)==len(all_reviews)
    write_rows(root/'verified-isic-examples.jsonl.gz',actual)
    return actual

def measures(g,p):
    return len(g&p),len(p-g),len(g-p)

class Score:
    def __init__(self):
        self.n=0;self.records=0;self.p=Counter();self.q=Counter();self.by=defaultdict(lambda:[Counter(),Counter()])
    def track(self,source,g,b,a):
        self.records+=1
        if not g:return
        self.n+=1
        for counter,group,y in [(self.p,self.by[source][0],b),(self.q,self.by[source][1],a)]:
            for k,n in zip(('tp','fp','fn'),measures(g,y)):
                counter[k]+=n;group[k]+=n
            counter['records']+=1;group['records']+=1
            if g==y:counter['exact_record_sets']+=1;group['exact_record_sets']+=1
    def result(self):
        def f(x):
            tp,fp,fn=(x[k] for k in ('tp','fp','fn'));n=tp+fn
            return {'tp':tp,'fp':fp,'fn':fn,'controls':n,'precision':tp/(tp+fp) if tp+fp else None,
              'recall':tp/n if n else None,'f1':2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,
              'records_with_controls':x['records'],'exact_sets':x['exact_record_sets']}
        return {'records':self.records,'records_with_controls':self.n,'prior':f(self.p),'entity_depth':f(self.q),
          'by_source':{a:{'prior':f(xs[0]),'entity_depth':f(xs[1])} for a,xs in sorted(self.by.items())}}

def phase_eval(root,stage):
    m=json.loads((root/'cohort-manifest.json').read_text())
    p=root/(stage+'-sealed.jsonl.gz')
    expected=next(x['sealed_sha256'] for x in m['folds'] if x['stage']==stage)
    if sha(p.read_bytes())!=expected:raise ValueError('admitted benchmark frame changed')
    paths=cached_paths(root);old,ids,groups,seen=old_state()
    score=Score();unseen=Score();focus=Score();f=Counter();rows=[]
    for x in read_rows(p):
        o=x['row']['observation'];src=o['source_key'];cat=x['row']['entry']['id']
        if o['observation_id'] in old or (src,o['source_record_id']) in ids or x['known_event_group'] in groups:
            raise ValueError('previously scored row crossed the new test boundary')
        baseline,new,fields,faults=apply(x,root,paths)
        expected,roles=normalized_refs(x)
        b=prediction_keys(baseline,roles);a=prediction_keys(new,roles)
        # Score restricted native control roles, not every free-text mention.
        score.track(src,expected,b,a)
        if cat in FOCUS:focus.track(src,expected,b,a)
        previous={n for n in expected if (src,n[1],n[2]) in seen or
                  (n[1]=='indexed_filing_party' and any((src,role,n[2]) in seen for role in SEC_INDEXED_PARTY_ROLES))}
        if expected and not previous:
            unseen.track(src,expected,b,a)
        f.update(faults)
        rows.append({'observation_id':o['observation_id'],'source_key':src,'provider_record_id':o['source_record_id'],
          'original_uri':x['original']['s3_uri'],'original_sha256':hash_art(x['original']),
          'known_event_group':x['known_event_group'],'purpose':extract_candidates(x)['purpose'] or source_purpose(x),
          'entity_mentions':new,'controls':sorted(expected),'prior_type_role_name_keys':sorted(b),
          'new_type_role_name_keys':sorted(a),'entity_control_exact':expected==a if expected else None,
          'extraction_flags':faults,'available_at':x['runner'].get('available_at'),**fields})
    summary={'overall':score.result(),'four_targeted_routes':focus.result(),'names_unseen_in_previous_scored_control_set':unseen.result(),
      'extraction_flags':dict(f),'records_with_any_entity_mentions':sum(bool(x['entity_mentions']) for x in rows),
      'records_with_verified_isic':sum(bool(x['isic_verified']) for x in rows),
      'records_with_associated_isic':sum(bool(x['isic_associated']) for x in rows),
      'records_with_multiple_isic_associations':sum(len(x['isic_associated'])>1 for x in rows),
      'association_code_counts':dict(Counter(a['code'] for x in rows for a in x['isic_associated'])),
      'records_with_source_grouping':sum(bool(x['isic_source_group']) for x in rows)}
    return rows,summary

def diagnose(root):
    cache=cached_paths(root)
    previous={r['observation_id']:r for r in read_rows(Path(OLD)/'verify-scored.jsonl.gz')}
    diffs=[];sc=Score();old_count=Counter()
    for x in read_rows(Path(OLD)/'verify-sealed.jsonl.gz'):
        o=x['row']['observation'];r=previous[o['observation_id']]
        gt,roles=normalized_refs(x)
        if not gt:continue
        _,new,_,faults=apply(x,root,cache)
        b=prediction_keys(r['prediction']['entities'],roles);a=prediction_keys(new,roles)
        sc.track(o['source_key'],gt,b,a)
        old_gt={tuple(z) for z in r['reference']['entity_controls']}
        old_sizes=measures(old_gt,prediction_keys(r['prediction']['entities'],{g[1] for g in old_gt}))
        for k,n in zip(('tp','fp','fn'),old_sizes):old_count[k]+=n
        if gt!=b or gt!=a:
            diffs.append({'source_key':o['source_key'],'observation_id':o['observation_id'],'sha256':hash_art(x['original']),
             'prior_missing':json.dumps(sorted(gt-b),ensure_ascii=False),'new_missing':json.dumps(sorted(gt-a),ensure_ascii=False),
             'new_unexpected':json.dumps(sorted(a-gt),ensure_ascii=False),'flag':' | '.join(faults)})
    csv_out(root/'regression-misses.csv',diffs,
      'source_key observation_id sha256 prior_missing new_missing new_unexpected flag'.split())
    examples=review_examples(root,cache)
    ex=[{'observation_id':x['observation_id'],'source_key':x['source'],'raw_uri':x['raw_uri'],
        'verified_code':x['data']['isic_verified']['code'],'verified_scope':x['data']['isic_verified']['scope'],
        'verified_excerpt':x['data']['isic_verified']['evidence'][0]['text'],
        'associated_codes':json.dumps([a['code'] for a in x['data']['isic_associated']]),
        'isic_source_group':x['data']['isic_source_group']['value']} for x in examples]
    csv_out(root/'verified-isic-examples.csv',ex,list(ex[0]) if ex else ['observation_id'])
    rows,development=phase_eval(root,'development')
    write_rows(root/'development-results.jsonl.gz',rows)
    val={'prior_report_as_scored_before_type_correction':dict(old_count),'old_holdout_as_regression':sc.result(),
         'fresh_development':development,'reviewed_isic_examples':len(examples),'new_holdout_opened':False,
         'method_version':VERSION}
    out(root/'diagnosis.json',val)
    print(json.dumps({'regression_before':val['old_holdout_as_regression']['prior'],
      'regression_after':val['old_holdout_as_regression']['entity_depth'],
      'development':{k:v for k,v in development['overall'].items() if k!='by_source'},'verified_isic_examples':len(examples)},ensure_ascii=False),flush=True)


def fixtures(root):
    def example(c,source,url,doc,rid):
        raw=encoded(doc);h=sha(raw)
        return {'row':{'entry':{'key':source,'id':c,'section':'P'},
           'observation':{'observation_id':'obs_'+h,'source_key':source,'source_record_id':rid}},
           'original':{'source_url':url,'sha256':h,'s3_uri':'s3://'+BUCKET+'/research-data/test-fixture/'+h},
           'runner':{},'raw':{'cells':{'title':{'text':'Building janitorial services','locator':{'type':'json_pointer','pointer':'/title'}}}}}
    tests={}
    for cat,(source,k,role) in FDA.items():
        endpoint={'032':'compliance_actions','033':'import_refusals','034':'inspections_citations'}[cat]
        a={k:'Acme North Store','FEINumber':'1010101010','ProductCategory':'Tobacco Products'}
        bad={k:'Acme South Store','FEINumber':'1010101010','ProductCategory':'Tobacco Products'}
        d={'statuscode':400,'resultcount':2,'result':[bad,a]}
        x=example(cat,source,'https://api-datadashboard.fda.gov/v1/'+endpoint,d,source_digest(a))
        m,cues=fda_v2(x,encoded(d),cat)
        assert m['name']==a[k] and m['role']==role and m['evidence']['locator']['pointer']=='/result/1/'+k
        assert m['proposed_native_id'] is None and m['related_identifiers'][0]['identity_scope']=='establishment_not_legal_issuer'
        assert cues[0]['scope']=='product_context' and cues[0]['verification_status']=='candidate'
        x['row']['observation']['source_record_id']='not-in-original'
        assert fda_v2(x,encoded(d),cat)==(None,[])
        tests['fda_hard_negative_'+cat]=True
    data={'items':[{'id':'456','notifyingMember':'European Union','notifyingMemberCode':'C272'},
                   {'id':'123','notifyingMember':'Kenya','notifyingMemberCode':'C123','description':'Tanzania and Kenya'}]}
    x=example('073','wto_eping_sps_tbt_notifications','https://eping.wto.org/api/notifications',data,'123')
    y=wto_v2(x,encoded(data)); assert y['name']=='Kenya' and y['entity_type']=='place' and y['role']=='notifier'
    x['row']['observation']['source_record_id']='456'
    y=wto_v2(x,encoded(data));assert y['entity_type']=='organization' and y['entity_subtype']=='intergovernmental_body'
    tests['wto_member_type_and_neighbour_row_not_used']=True
    acc='0000000001-24-000001';form='DFAN14A'
    raw=f"""<SEC-DOCUMENT>{acc}.txt
<SEC-HEADER>
ACCESSION NUMBER: {acc}
CONFORMED SUBMISSION TYPE: {form}
SUBJECT COMPANY:
    COMPANY CONFORMED NAME: North Examples, Inc.
    CENTRAL INDEX KEY: 0000000001
FILED BY:
    COMPANY CONFORMED NAME: South Example LLC
    CENTRAL INDEX KEY: 0000000002
FILED BY:
    COMPANY CONFORMED NAME: Jane Example
    CENTRAL INDEX KEY: 0000000003
</SEC-HEADER>
<DOCUMENT>
<TYPE>{form}
<FILENAME>form.htm
<TEXT>Original example</TEXT>
</DOCUMENT>
</SEC-DOCUMENT>
""".encode('ascii')
    x=example('005','sec_edgar','https://www.sec.gov',{},acc)
    x['original']['sha256']=sha(raw)
    x['row']['observation']['payload']={'form':form,'issuer_rows':[{'cik':i} for i in (1,2,3)]}
    m=sec_multi(x,raw)
    assert [(a['role'],a['proposed_native_id']) for a in m]==[('subject_organization','0000000001'),('filing_party','0000000002')]
    assert {a[1] for a in prediction_keys(m,{'indexed_filing_party'})}=={'indexed_filing_party'}
    tests['sec_original_distinguishes_proxy_subject_and_filing_party']=True
    x=example('062','sam_gov_opportunities','https://api.sam.gov/opportunities',{'title':'Building janitorial services'},'base')
    h=hash_art(x['original'])
    review={'observation_id':x['row']['observation']['observation_id'],'sha256':h,'review_status':'verified','code':'81',
            'scope':'object','reviewer':'synthetic-fixture','native_cell':'title','excerpt':'Building janitorial services','rationale':'Fixture scope.'}
    alt={'isic_native':None,'isic_text_candidate':None}
    h1=association(x,'O','actor','candidate_role_activity','fixture',native_evidence('','title','Building janitorial services'))
    z=dual_isic(x,alt,[h1,h1],review)
    assert z['isic_verified']['code']=='81'
    assert [(a['code'],a['scope']) for a in z['isic_associated']]==[('81','object'),('O','actor'),('O','object')]
    assert z['isic_source_group']['scope']=='source'
    assert dual_isic(x,alt,[],{**review,'scope':'source'})['isic_verified'] is None
    assert dual_isic(x,alt,[],{**review,'sha256':'0'*64})['isic_verified'] is None
    assert dual_isic(x,alt,[],{**review,'scope':'actor'})['isic_verified'] is None
    tests['verified_vs_associated_vs_fallback']=True
    x['raw']['cells']['title']['text']='Janitorial services and software development services'
    z=dual_isic(x,alt)
    assert z['isic_verified'] is None
    assert {a['code'] for a in z['isic_associated']}=={'K','O'}
    assert all(a['evidence'][0]['field_text_start']>=0 for a in z['isic_associated'])
    tests['multiple_activity_codes_preserved_as_candidates']=True
    out(root/'fixture-results.json',{'worker':WORKER,'version':VERSION,'passed':len(tests),'checks':tests})
    print(json.dumps(tests),flush=True)

def ledger(root,rows,reviewed):
    p=root/'entity-depth-ledger.sqlite3';t=p.with_suffix('.stage')
    if t.exists():t.unlink()
    with sqlite3.connect(t) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript("""
            CREATE TABLE observations (id TEXT PRIMARY KEY, src TEXT NOT NULL, original_uri TEXT NOT NULL,
              original_sha256 TEXT NOT NULL, provider_record_id TEXT, fold TEXT NOT NULL);
            CREATE TABLE entity_mentions (mention_id TEXT PRIMARY KEY, observation_id TEXT NOT NULL REFERENCES observations(id),
              display_name TEXT NOT NULL, entity_type TEXT NOT NULL, role TEXT NOT NULL, identity_state TEXT NOT NULL,
              proposed_namespace TEXT, proposed_native_id TEXT, evidence_json TEXT NOT NULL,
              related_identifiers_json TEXT, canonical_entity_uuid TEXT);
            CREATE TABLE verified_isic (id TEXT PRIMARY KEY, observation_id TEXT NOT NULL UNIQUE REFERENCES observations(id),
              code TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('object','actor')), label_json TEXT NOT NULL);
            CREATE TABLE associated_isic (id TEXT PRIMARY KEY, observation_id TEXT NOT NULL REFERENCES observations(id),
              code TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope<>'source'), kind TEXT NOT NULL,
              verification_status TEXT NOT NULL, label_json TEXT NOT NULL);
            CREATE TABLE source_isic_group (observation_id TEXT PRIMARY KEY REFERENCES observations(id), code TEXT NOT NULL,
              label_json TEXT NOT NULL);
        """)
        def isic_all(oid,x):
            if v:=x['isic_verified']:
                db.execute('INSERT INTO verified_isic VALUES (?,?,?,?,?)',(v['verification_id'],oid,v['code'],v['scope'],json.dumps(v,ensure_ascii=False)))
            for i,a in enumerate(x['isic_associated']):
                db.execute('INSERT INTO associated_isic VALUES (?,?,?,?,?,?,?)',
                    (fingerprint('array',oid,i,a['code']),oid,a['code'],a['scope'],a['association_kind'],a['verification_status'],json.dumps(a,ensure_ascii=False)))
            p=x['isic_source_group']
            db.execute('INSERT INTO source_isic_group VALUES (?,?,?)',(oid,p['value'],json.dumps(p,ensure_ascii=False)))
        for r in rows:
            oid=r['observation_id']
            db.execute('INSERT INTO observations VALUES (?,?,?,?,?,?)',
               (oid,r['source_key'],r['original_uri'],r['original_sha256'],r['provider_record_id'],'verification'))
            for m in r['entity_mentions']:
                mid=fingerprint('depth-mention',oid,m['entity_type'],m['role'],m['evidence']['evidence_id'])
                db.execute('INSERT OR IGNORE INTO entity_mentions VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                  (mid,oid,m['name'],m['entity_type'],m['role'],m.get('registry_status','source_identified_candidate'),
                   m.get('proposed_namespace'),m.get('proposed_native_id'),json.dumps(m['evidence'],ensure_ascii=False),
                   json.dumps(m.get('related_identifiers',[]),ensure_ascii=False),m.get('canonical_uuid')))
            isic_all(oid,r)
        for q in reviewed:
            oid=q['observation_id'];f=q['data'];prov=f['isic_verified']['evidence'][0]
            db.execute('INSERT INTO observations VALUES (?,?,?,?,?,?)',
              (oid,q['source'],q['raw_uri'],prov['original_sha256'],None,'prior_development_isic_example'))
            isic_all(oid,f)
        assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
        assert db.execute("SELECT count(*) FROM verified_isic WHERE scope='source'").fetchone()[0]==0
    t.replace(p)

def verify(root):
    ds=json.loads((root/'diagnosis.json').read_text())
    fs=json.loads((root/'fixture-results.json').read_text())
    if fs.get('passed')!=7 or ds.get('new_holdout_opened') is not False:
        raise ValueError('complete development checks before verifying')
    frozen_review={'worker_code_sha256':sha(Path(__file__).read_bytes()),'cohort_manifest_sha256':sha((root/'cohort-manifest.json').read_bytes()),
                   'rubric':'native type, normalized name and role where independently available; selected SEC proxy and merger filings use indexed party presence only; corrected WTO jurisdiction type; no registry promotion',
                   'version':VERSION}
    p=root/'verification-freeze.json'
    if p.exists() and json.loads(p.read_text())!=frozen_review:
        raise ValueError('worker changed after the verification fold was opened')
    out(p,frozen_review)
    rows,summary=phase_eval(root,'verify')
    examples=list(read_rows(root/'verified-isic-examples.jsonl.gz'))
    ledger(root,rows,examples)
    write_rows(root/'typed-observations.jsonl.gz',rows)
    er=[];ir=[]
    for r in rows:
        for m in r['entity_mentions']:
            er.append({'source_key':r['source_key'],'observation_id':r['observation_id'],'entity_name':m['name'],
               'entity_type':m['entity_type'],'entity_subtype':m.get('entity_subtype'),'role':m['role'],
               'proposed_native_id':m.get('proposed_native_id'),'namespace':m.get('proposed_namespace'),
               'candidate_status':m.get('registry_status'),'original_sha256':r['original_sha256'],
               'original_uri':r['original_uri'],'evidence_locator':json.dumps(m['evidence']['locator'],ensure_ascii=False),
               'exact_native_control':r['entity_control_exact']})
        ir.append({'fold':'verification','source_key':r['source_key'],'observation_id':r['observation_id'],
            'isic_verified':r['isic_verified']['code'] if r['isic_verified'] else '',
            'isic_associated_codes':json.dumps([a['code'] for a in r['isic_associated']]),
            'associated_scopes':json.dumps([a['scope'] for a in r['isic_associated']]),
            'associated_basis':json.dumps([a['assignment_method'] for a in r['isic_associated']]),
            'source_grouping':r['isic_source_group']['value'],'original_uri':r['original_uri']})
    for a in examples:
        x=a['data']
        ir.append({'fold':'reviewed_example_only','source_key':a['source'],'observation_id':a['observation_id'],
          'isic_verified':x['isic_verified']['code'],'isic_associated_codes':json.dumps([q['code'] for q in x['isic_associated']]),
          'associated_scopes':json.dumps([q['scope'] for q in x['isic_associated']]),
          'associated_basis':json.dumps([q['assignment_method'] for q in x['isic_associated']]),
          'source_grouping':x['isic_source_group']['value'],'original_uri':a['raw_uri']})
    csv_out(root/'entity-review.csv',er,
      'source_key observation_id entity_name entity_type entity_subtype role proposed_native_id namespace candidate_status original_sha256 original_uri evidence_locator exact_native_control'.split())
    csv_out(root/'isic-review.csv',ir,
      'fold source_key observation_id isic_verified isic_associated_codes associated_scopes associated_basis source_grouping original_uri'.split())
    by=[]
    for src,q in summary['overall']['by_source'].items():
        b=q['prior']; e=q['entity_depth'];by.append({'source_key':src,'scorable_entities':e['controls'],'baseline_true_positives':b['tp'],
          'new_true_positives':e['tp'],'missed':e['fn'],'unexpected':e['fp'],'precision':e['precision'],'recall':e['recall'],'exact_record_sets':e['exact_sets']})
    csv_out(root/'verification-by-source.csv',by,
      'source_key scorable_entities baseline_true_positives new_true_positives missed unexpected precision recall exact_record_sets'.split())
    m={'worker':WORKER,'stage':'sealed_fresh_verification','version':VERSION,'fresh_records':len(rows),'fresh_news_records':0,
      'independent_human_span_gold':False,'registry_identity_accuracy_measured':False,'canonical_registry_writes':0,
      'athena_writes':0,'reviewed_isic_examples_excluded_from_entity_accuracy':len(examples),
      'fresh_scores':summary,'diagnosis':ds,'fixture_results':fs,'verification_freeze':frozen_review}
    out(root/'test-summary.json',m)
    prior=summary['overall']['prior'];p=summary['overall']['entity_depth'];focused=summary['four_targeted_routes']['entity_depth']
    reg=ds['old_holdout_as_regression']['entity_depth'];bp=ds['old_holdout_as_regression']['prior']
    nulls=sum(r['isic_verified'] is None for r in rows)
    report=[
      '# Entity-depth and two-tier ISIC sandbox pilot','',
      f"Ran on m7i {WORKER} with {len(rows)} unseen verification observations and no news. None were used in the earlier scored pilots. Source bytes match the archived SHA-256 and accepted committed receipt.",'',
      '## Holdout results','',
      f"- Native entity type, normalized-name and available role controls matched {p['tp']}/{p['controls']} against {prior['tp']}/{prior['controls']} on the previous extractor. The new rules missed {p['fn']} controls and added {p['fp']} unexpected names within scored roles.",
      f"- The four focused source routes matched {focused['tp']}/{focused['controls']} native controls. The old 300-record holdout, now used only as a regression set, matched {reg['tp']}/{reg['controls']} against {bp['tp']}/{bp['controls']} with the corrected WTO type rubric.",
      '- Native controls do not measure unlabelled text mentions or end-to-end UUID resolution.',
      '- FDA matching binds the full record hash inside the API result array. FEI is stored as related establishment evidence, not a legal-entity UUID.',
      '- WTO matching binds the native notice ID and the notifying-member field. A country is a place, the EU is an intergovernmental organization, and jurisdictions merely mentioned in the prose are not promoted to notifier.',
      '- SEC filing subjects and filing parties remain distinct in the extraction. The independent index verifies party presence only for selected proxy and merger forms, not the individual filing role.',
      '', '## ISIC layers','',
      f"- Verified primary is null for {nulls}/{len(rows)} fresh records. There are {len(examples)} separate source-review examples on prior development originals. They are not part of the new score.",
      f"- Associated is an array with evidence and scope per entry. {summary['records_with_associated_isic']} fresh records have at least one association and {summary['records_with_multiple_isic_associations']} have several.",
      '- The source grouping stays separate and is never promoted to a verified company industry.',
      '', 'SQLite integrity and foreign keys passed. Only a sandbox ledger was written. No production RDS or Athena writes.'
    ]
    (root/'README.md').write_text('\n'.join(report)+'\n')
    print('\n'.join(report[:18]),flush=True)

if __name__=='__main__':main()
