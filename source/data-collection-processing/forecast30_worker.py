"""m7i-only evidence processing and isolated durable assertion staging."""
import argparse,csv,json,os,re,sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
HOME=Path('/home/ec2-user/semiotic-run')
sys.path.insert(0,str(HOME/'non-news-free-text-r2-2026-12-10'))
import free_text_entity_round2 as clocks
from free_text_entity_round2 import v1
import entity_depth_worker as depth
from nonnews_calibration_worker import (admit_one,extract_candidates,record_time,frame_key,valid_art,exact_committed_original_refs)
sys.path.insert(0,str(HOME/'non-news-typed-identity-test-2026-12-10'))
from semiotic_typed_identity import resolve
RUN='forecast-30000-2026-12-11'
PRODUCER='semiotic-forecast-observations@1.0.0'
TEXT_PROFILES={'005','043','062','073'}
TARGET=30000
BINDINGS=HOME/'non-news-typed-identity-test-2026-12-10/sandbox-bindings.json'
PUBLICATION_COLUMNS=[(name,'string') for name in (
    'run_id','batch_id','observation_id','source_key','producer_version','profile_version','original_sha256','original_uri',
    'original_committed_receipt','evidence_known_at_utc','clock_basis','event_group')]+[
    ('diagnostic_replay','boolean'),('versions_json','string'),('entity_mention_count','bigint'),
    ('resolved_uuid_count','bigint'),('as_of_projection_eligible','boolean'),('output_json','string')]

def checks(root):
    return depth.sha(Path(__file__).read_bytes()), depth.sha(BINDINGS.read_bytes())

def old_seen():
    ids,records,groups,_=depth.old_state()
    for phase in ('verify','development'):
        for x in depth.read_rows(Path(depth.RUNTIME_PARENT)/'non-news-entity-depth-2026-12-10'/(phase+'-sealed.jsonl.gz')):
            o=x['row']['observation'];ids.add(o['observation_id']);records.add((o['source_key'],o['source_record_id']))
    return ids,records

def prior_published(root,batch):
    """Failed admissions are not processed observations and may be retried."""
    import pyarrow.parquet as pq
    for p in sorted((root/'batch-frames').glob('*.frame')):
        if p.stem==batch:continue
        prefix=root/'publication'/p.stem
        if not prefix.with_name(prefix.name+'-athena-readback.json').is_file():continue
        accepted=set(pq.read_table(prefix.with_suffix('.parquet'),columns=['observation_id'])['observation_id'].to_pylist())
        for f in depth.read_rows(p):
            o=f['observation']
            if o['observation_id'] in accepted:yield o

def canary(root):
    base=HOME/'non-news-entity-depth-2026-12-10'
    man=json.loads((base/'cohort-manifest.json').read_text())
    file=base/'verify-sealed.jsonl.gz'
    digest=depth.sha(file.read_bytes())
    assert any(r['stage']=='verify' and digest==r['sealed_sha256'] for r in man['folds'])
    by={}
    for x in depth.read_rows(file):
        by.setdefault(x['row']['observation']['source_key'],[]).append(x)
    for a in by.values():a.sort(key=lambda x:depth.fingerprint(RUN,x['row']['observation']['observation_id']))
    rows=[]
    while len(rows)<300:
        for src in sorted(by):
            if by[src] and len(rows)<300:rows.append(by[src].pop(0))
    produce(root,'canary-000',rows,digest,base,True)

def prepare(root,batch):
    plan=json.loads((root/'job-refs.json').read_text())
    if not plan or len(plan)>700:raise ValueError('batch receipt bound')
    spec={s['id']:s for s in json.loads((root/'source-entries.json').read_text())}
    old,previous_records=old_seen();rows=[];freq=Counter();jobs=Counter();seen=set();per_group=set()
    missing={};bound=depth.cached_paths(root)
    excluded=Counter()
    for o in prior_published(root,batch):
        old.add(o['observation_id']);previous_records.add((o['source_key'],o['source_record_id']))
    rejects=Counter()
    for rr in plan:
        try:
            for o,ref in depth.receipt_worker(root,rr):
                if rr.get('catalogs'):
                    dataset=o.get('dataset') or o.get('dataset_key')
                    entries=[spec[z] for z in rr['catalogs'] if dataset in spec[z].get('registered_datasets',[])]
                    if len(entries)!=1:
                        excluded['shared_source_route_not_bound']+=1;continue
                    e=entries[0]
                else:e=spec[rr['catalog']]
                e={**e,'profile':int(e['profile'])}
                if rr.get('coverage_sweep') and freq[e['id']]>=35:continue
                k=o['observation_id'];rec=(o['source_key'],o['source_record_id'])
                if k in old or k in seen or rec in previous_records: continue
                if o.get('quality_status')!='accepted' or o.get('raw_completeness_status')!='complete':continue
                r,_=exact_committed_original_refs(o,e['profile']);refs=[a for a in r if valid_art(a)]
                if not refs:excluded['no_eligible_original_reference']+=1;rejects[e['id']]+=1;continue
                date,basis=record_time(o)
                if not date:excluded['no_source_time']+=1;continue
                key,group_basis=frame_key(o,e['id'],depth.hash_art(refs[0]))
                group=(e['id'],key)
                if group in per_group:continue
                seen.add(k);per_group.add(group);previous_records.add(rec)
                rows.append({'entry':e,'observation':o,'receipt':ref,'candidate_refs':refs,'frame_time':date,
                             'frame_time_basis':basis,'split_group':depth.fingerprint(RUN,*group),'group_basis':group_basis})
                for a in refs:
                    h=depth.hash_art(a)
                    if h not in bound:missing[h]=a
                freq[e['id']]+=1;jobs[rr['job_id']]+=1
        except (OSError,KeyError,ValueError):excluded['unavailable_or_invalid_committed_job']+=1
    p=root/'batch-frames'/(batch+'.frame')
    depth.write_rows(p,rows)
    depth.out(root/'original-requests.json',missing)
    depth.out(root/'frame-summary.json',{'batch_id':batch,'worker':depth.WORKER,'fresh_candidates':len(rows),
        'requires_original_transfer':len(missing),'catalog_candidate_counts':dict(freq),
        'catalog_original_ref_rejects':dict(rejects),'faults':dict(excluded),'sha256':depth.sha(p.read_bytes())})
    print((root/'frame-summary.json').read_text(),flush=True)

def run_fresh(root,batch):
    p=root/'batch-frames'/(batch+'.frame')
    paths=depth.cached_paths(root)
    rows=list(depth.read_rows(p))
    args=[(x,paths,root) for x in rows]
    good=[];failed=Counter();holding=[];by_catalog=Counter();bad_catalog=Counter()
    with ProcessPoolExecutor(max_workers=3) as pool:
        for x in pool.map(admit_one,args,chunksize=3):
            if x['status']!='admitted':
                o=x['row']['observation'];reason=x.get('reason') or 'unspecified'
                failed[x['status']+':'+reason]+=1
                cid=x['row']['entry']['id'];bad_catalog[cid]+=1
                holding.append({'observation_id':o['observation_id'],'source':o['source_key'],'catalogue_id':cid,'status':x['status'],'reason':reason})
                continue
            x['known_event_group']=x['row']['split_group'];good.append(x);by_catalog[x['row']['entry']['id']]+=1
    depth.write_rows(root/(batch+'-holding.jsonl'),holding)
    depth.out(root/'admission-summary.json',{'fresh_candidates':len(rows),'fresh_admitted':len(good),'failures':dict(failed),
              'admitted_by_catalogue':dict(by_catalog),'not_admitted_by_catalogue':dict(bad_catalog)})
    if good:produce(root,batch,good,depth.sha(p.read_bytes()),root,False)
    else:print(json.dumps({'batch':batch,'status':'no_verified_originals','processed':0}),flush=True)

def produce(root,batch,rows,input_sha,cache_base,diagnostic):
    import pyarrow as pa,pyarrow.parquet as pq
    rawindex=depth.cached_paths(cache_base);seals=checks(root);bound=json.loads(BINDINGS.read_bytes())
    clock=root/'publication'/(batch+'-processing-clock.json')
    if not clock.is_file():
        depth.out(clock,{'assertion_generated_at_utc':datetime.now(timezone.utc).isoformat()})
    generated=json.loads(clock.read_text())
    claims=[];metadata=[];prose={};cat_counts=Counter()
    if not diagnostic and os.environ.get('OPTIMA_FORECAST_TEXT')=='1':
        prose=free_text_pass(rows,cache_base,rawindex)
    for x in rows:
        r=x['row'];o=r['observation'];oid=o['observation_id'];pid=x['runner']['metadata_profile_id']
        cid=r['entry']['id'];cat_counts[cid]+=1
        has_purpose_mapping=cid in depth.FAMILY_PURPOSE and depth.FAMILY_PURPOSE[cid]!='publish_source_record_unspecified'
        depth.FAMILY_PURPOSE.setdefault(cid,'publish_source_record_unspecified')
        _,mt,isic,faults=depth.apply(x,cache_base,rawindex)
        receipt=r['receipt'];att=clocks.compile_timestamp(x,input_sha)
        versions={'producer':PRODUCER,'profile':pid,'entity_extractor':depth.VERSION,'isic_policy':depth.DUAL,
                  'identity_resolver':'scoped-issuer-listing-identity@1.0.0','resolver_snapshot_sha256':seals[1],
                  'worker_source_sha256':seals[0],'parser':x['runner']['parser_id'],'catalogue_id':cid,**generated}
        if receipt.get('kind')=='checkpoint-collector-bridge@1.0.0':
            # A verified collector partition is a different receipt type. Do
            # not promote it to a historical clock or a metadata-job receipt.
            att.update(as_of_utc=None,clock_basis=None,reason='collector_bridge_no_labelled_job_availability_attestation',
                       committed_job_id=None,original_bound_to_parquet_sha256=None,
                       collector_batch_sha256=receipt['sha256'],collector_manifest_sha256=receipt['receipt_sha256'])
            versions.update(input_lane=receipt['kind'],source_contract_version=receipt['source_contract_version'],
                            source_contract_sha256=receipt['source_contract_sha256'],
                            bridge_worker_source_sha256=receipt['bridge_worker_source_sha256'])
        rc={'run_id':RUN,'batch_id':batch,'observation_id':oid,'source_key':o['source_key'],'producer_version':PRODUCER,
            'profile_version':pid,'original_sha256':depth.hash_art(x['original']),'original_uri':x['original']['s3_uri'],
            'original_committed_receipt':r['receipt']['publication_receipt_uri'],'evidence_known_at_utc':att['as_of_utc'],
            'clock_basis':att['clock_basis'],'event_group':x['known_event_group'],
            'diagnostic_replay':diagnostic,'versions_json':json.dumps(versions,sort_keys=True)}
        purpose=extract_candidates(x)['purpose'] or (depth.source_purpose(x) if has_purpose_mapping else None)
        if purpose and purpose['value']=='publish_source_record_unspecified':purpose=None
        vals=[('purpose',purpose),('isic_verified',isic['isic_verified']),('isic_associated',isic['isic_associated']),
              ('isic_source_group',isic['isic_source_group'])]
        if scoped:=prose.get(oid):
            vals.append(('free_text_mentions',scoped['mentions']))
            versions['free_text_extractor']=scoped['version']
            rc['versions_json']=json.dumps(versions,sort_keys=True)
        fields=x['runner'].get('field_records')
        if fields:vals.append(('native_profile_fields',fields))
        resolved=0
        for v in mt:
            v=dict(v); ns=str(v.get('proposed_namespace') or '').upper()
            a=resolve({'kind':'issuer_id','entity_type':v['entity_type'],'namespace':ns,'value':v.get('proposed_native_id'),
                'name':v['name'],'anchored_native_identifier':bool(v.get('identity_evidence')),'as_of':att['as_of_utc']},bound)
            v['point_in_time_resolution']=a
            resolved+=bool(a['registry_uuid'])
            vals.append(('entity_mention',v))
        vals.append(('processing_coverage',{'source_location':'original_archive','faults':faults,
                    'free_text_coverage':{k:v for k,v in (scoped or {'status':'not_run_or_no_supported_prose'}).items() if k!='mentions'},
                    'publication_purpose_status':'tagged' if purpose else 'not_mapped_or_not_supported',
                    'tone':'not_run','timestamp_evidence':att}))
        record={**rc,'entity_mention_count':len(mt),'resolved_uuid_count':resolved,
                'as_of_projection_eligible':bool(att['as_of_utc']), 'output_json':json.dumps(vals,sort_keys=True,ensure_ascii=False)}
        metadata.append(record)
        for i,(kind,payload) in enumerate(vals):
            if payload is None or payload==[]:continue
            data=json.dumps({'provenance':rc,'value':payload},sort_keys=True,ensure_ascii=False,separators=(',',':'))
            aid=depth.fingerprint(RUN,batch,oid,kind,i,PRODUCER,depth.sha(data.encode()))
            claims.append((aid,RUN,batch,oid,kind,PRODUCER,depth.sha(data.encode()),data))
    if len({m['observation_id'] for m in metadata})!=len(metadata):raise ValueError('duplicate observation IDs')
    path=root/'publication';path.mkdir(exist_ok=True)
    t={'string':pa.string(),'bigint':pa.int64(),'boolean':pa.bool_()}
    schema=pa.schema([(name,t[kind]) for name,kind in PUBLICATION_COLUMNS])
    f=path/(batch+'.parquet');pq.write_table(pa.Table.from_pylist(metadata,schema=schema),f,compression='snappy')
    if pq.read_table(f).num_rows!=len(metadata):raise ValueError('parquet roundtrip failed')
    depth.write_rows(path/(batch+'-claims.jsonl.gz'),claims)
    man={'run_id':RUN,'batch_id':batch,'worker':depth.WORKER,'producer_version':PRODUCER,'parquet_sha256':depth.sha(f.read_bytes()),
         'observations':len(metadata),'assertions':len(claims),'diagnostic_replay':diagnostic,'input_sha256':input_sha,
         'point_in_time_registry_links':sum(x['resolved_uuid_count'] for x in metadata),'sources':dict(Counter(x['source_key'] for x in metadata)),
         'records_with_free_text_pass':len(prose),'free_text_mentions':sum(len(x['mentions']) for x in prose.values()),
         'catalogue_counts':dict(cat_counts),
         'columns':[{'Name':name,'Type':kind} for name,kind in PUBLICATION_COLUMNS]}
    depth.out(path/(batch+'-manifest.json'),man);print(json.dumps(man,ensure_ascii=False),flush=True)

def free_text_pass(rows,base,idx):
    sys.path.insert(0,str(HOME/'non-news-free-text-profile-verify-2026-12-10'))
    from free_text_profile_patterns import specialize,V
    windows=[];papers={}
    for x in rows:
        r=x['row']; o=r['observation']; cat=r['entry']['id'];oid=o['observation_id']
        if cat not in TEXT_PROFILES:continue
        try:
            views=list(v1.text_views(x,depth.artifact_path(base,x,idx)))
        except (OSError,ValueError,TypeError,KeyError):continue
        win=[]
        for j,(text,loc) in enumerate(views):
            for i,b in v1.segment(text):
                if v1.is_prose(text[i:b]):
                    win.append({'text':text[i:b],'locator':{**loc,'view':j+1,'transcript_start':i,'transcript_end':b}})
        if win:
            papers[oid]={'version':V,'status':'partial_text_budget' if len(win)>4 else 'eligible_route_prose_processed',
                         'processed_windows':min(4,len(win)),'discovered_windows':len(win),'mentions':[]}
            windows.extend((oid,cat,p) for p in win[:4])
    if not windows:return {}
    os.environ['HF_HUB_OFFLINE']='1'
    import torch
    from gliner import GLiNER
    torch.set_num_threads(2)
    model=GLiNER.from_pretrained(str(v1.MODEL),local_files_only=True)
    for j in range(0,len(windows),8):
        batch=windows[j:j+8]
        rr=model.batch_predict_entities([p['text'] for oid,c,p in batch],list(v1.TYPES),threshold=.35,flat_ner=False)
        for (oid,cat,p),result in zip(batch,rr,strict=True):
            ctx={'cat':cat,'native_entities':[]}
            _,raw=v1.variants(p,ctx,result)
            claims=specialize(p,ctx,clocks.refined(p,ctx,raw))
            papers[oid]['mentions'].extend({**m,'locator':p['locator'],'registry_uuid':None} for m in claims)
        if j%128==0:print(json.dumps({'prose_windows_processed':min(j+8,len(windows)),'total':len(windows)}),flush=True)
    return papers

def database():
    x=json.loads(sys.stdin.buffer.read(8193))
    if x.get('username')!='semiotic_forecast_test' or x.get('database')!='metadata_engine':raise ValueError('isolated ledger credential needed')
    db=v1.db();db.credentials=x
    return db

def register(root,batch,commit=False):
    db=database();path=root/'publication';m=json.loads((path/(batch+'-manifest.json')).read_text())
    a=list(depth.read_rows(path/(batch+'-claims.jsonl.gz')))
    assert len(a)==m['assertions']
    with db.tx() as c:
        c.execute('SELECT CURRENT_USER() AS u');assert c.fetchone()['u'].startswith('semiotic_forecast_test@')
        c.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'");assert c.fetchone()['Value']
        if not commit:
            c.executemany('INSERT IGNORE INTO forecast_test_assertions VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',a)
        c.execute('SELECT assertion_id,record_sha256 FROM forecast_test_assertions WHERE run_id=%s AND batch_id=%s',(RUN,batch))
        if {(r['assertion_id'],r['record_sha256']) for r in c.fetchall()}!={(v[0],v[6]) for v in a}:raise ValueError('ledger readback mismatched')
        if commit:
            receipt=json.loads((path/(batch+'-athena-readback.json')).read_text())
            if m['parquet_sha256']!=receipt['parquet_sha256'] or m['observations']!=receipt['observations']:
                raise ValueError('cannot commit without verified Athena readback')
            query=receipt['athena_query_id']
            c.execute('INSERT IGNORE INTO forecast_test_batch_releases (run_id,batch_id,parquet_sha256,athena_query_id,assertion_count,release_receipt) VALUES (%s,%s,%s,%s,%s,%s)',
                      (RUN,batch,m['parquet_sha256'],query,len(a),json.dumps({**m,**receipt})))
            c.execute('SELECT parquet_sha256,assertion_count FROM forecast_test_batch_releases WHERE run_id=%s AND batch_id=%s',(RUN,batch))
            q=c.fetchone()
            assert q['parquet_sha256']==m['parquet_sha256'] and q['assertion_count']==len(a)
    print(json.dumps({'status':'committed' if commit else 'rds_staged','batch_id':batch,'assertions':len(a)}),flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('phase');p.add_argument('root',type=Path);p.add_argument('batch',nargs='?',default='canary-000')
    a=p.parse_args()
    if depth.BOARD.read_text().strip()!=depth.WORKER or not re.fullmatch('[a-z0-9-]{1,60}',a.batch):raise SystemExit('unexpected worker or batch')
    if a.phase=='canary':canary(a.root)
    elif a.phase=='prepare':prepare(a.root,a.batch)
    elif a.phase=='fresh':run_fresh(a.root,a.batch)
    elif a.phase in {'stage','commit'}:register(a.root,a.batch,a.phase=='commit')
    else:raise ValueError(a.phase)
if __name__=='__main__':main()
