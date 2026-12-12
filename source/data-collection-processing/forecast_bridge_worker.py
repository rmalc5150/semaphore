"""Inspect alternate committed batches on the m7i worker without trusting envelopes as originals."""
import sys,json,hashlib,re,os
from pathlib import Path
from collections import Counter
from urllib.parse import urlsplit
BUCKET='data-collection-059416028963-us-east-1-an'
MAX_ORIGINAL=10*1024*1024
LANE='checkpoint-collector-bridge@1.0.0'

def sha(b):return hashlib.sha256(b).hexdigest()
def walk(row):
    for d in (row,row.get('payload')):
        if not isinstance(d,dict):continue
        for k in ('source_evidence','raw_artifacts'):
            refs=d.get(k,[])
            if isinstance(refs,dict):refs=[refs]
            for r in refs if isinstance(refs,list) else []:
                if isinstance(r,dict):yield r

def file_rows(root,route,example):
    h=example['sha256']; f=root/'bridge-raw'/h
    if not f.is_file():return 'collector_object_missing',[]
    b=f.read_bytes()
    if sha(b)!=h:return 'collector_hash_mismatch',[]
    try:rows=[json.loads(line) for line in b.splitlines() if line.strip()]
    except ValueError:return 'collector_unreadable',[]
    if any(not isinstance(row,dict) or row.get('source')!=route['source_key'] or row.get('dataset')!=route['dataset'] for row in rows):
        return 'collector_envelope_route_mismatch',[]
    return 'collector_verified',rows

def probe(root):
    all_routes=json.loads((root/'alternative-committed-routes.json').read_bytes())
    summaries=[]
    for route in all_routes:
        counters=Counter();fields=Counter();ref_fields=Counter();formats=Counter();host_counts=Counter();routes=Counter()
        for example in route['examples']:
            state,rows=file_rows(root,route,example); counters[state]+=1;counters['verified_rows']+=len(rows)
            for row in rows:
                fields.update(row.keys()); refs=list(walk(row));counters['rows_with_original_refs']+=bool(refs)
                for r in refs:
                    ref_fields.update(r.keys());key=r.get('key') or r.get('s3_uri') or ''
                    key=urlsplit(str(key)).path
                    host=urlsplit(r.get('source_url') or r.get('url') or row.get('source_url') or '').hostname
                    if host:host_counts[host]+=1
                    if key:formats[Path(key).suffix or '<none>']+=1;routes[key.strip('/').split('/')[0]]+=1
                    if re.fullmatch('[a-f0-9]{64}',str(r.get('sha256','')).removeprefix('sha256:')) and key and host:counters['bound_original_ref_candidates']+=1
        summaries.append({**{k:route[k] for k in ('source_key','catalogue_id','profile','dataset','trace_state')},**counters,
                          'collector_fields':list(fields),'original_ref_fields':list(ref_fields),'formats':formats,'archive_route_roots':routes,'original_hosts':host_counts})
    (root/'bridge-intake-audit.json').write_text(json.dumps(summaries,indent=2)+'\n')
    print(json.dumps({'partition_routes_checked':len(summaries),'verified_collector_routes':sum(x.get('collector_verified',0)>0 for x in summaries),'original_ref_candidate_routes':sum(x.get('bound_original_ref_candidates',0)>0 for x in summaries)}),flush=True)

def ref_tuple(ref):
    h=str(ref.get('sha256') or '').removeprefix('sha256:')
    u=str(ref.get('s3_uri') or ref.get('key') or '')
    if not re.fullmatch('[a-f0-9]{64}',h) or not u:return None
    if not u.startswith('s3://'):
        k=u.lstrip('/');u='s3://'+BUCKET+'/'+(k if k.startswith('research-data/') else 'research-data/'+k)
    v=urlsplit(u)
    if v.scheme!='s3' or v.netloc!=BUCKET or not v.path.startswith('/research-data/') or v.query or v.fragment or '..' in v.path.split('/'):return None
    return h,u

def frozen(root):
    return [json.loads((root/n).read_bytes()) for n in ('alternative-committed-routes.json','bridge-contracts.json','bridge-source-entries.json')]

def candidates(root,route):
    seen=set()
    for e in route['examples']:
        _,rows=file_rows(root,route,e)
        # Sample after excluding records with no archive references, spreading over the batch.
        eligible=sorted((r for r in rows if r.get('source_record_id') and any(ref_tuple(q) for q in walk(r))),
                        key=lambda r:sha((LANE+'\0'+str(r['source_record_id'])).encode()))
        for r in eligible:
            k=str(r['source_record_id'])
            if k in seen:continue
            seen.add(k);yield e,r
            if len(seen)>=15:return

def plan(root):
    routes,contracts,_=frozen(root)
    refs={};report=[]
    for q in routes:
        key=q['source_key'];registered=contracts.get(key)
        state='registered_route' if registered else 'no_registered_source_contract'
        if registered and registered['state']!='enabled':state='source_not_enabled'
        if registered and q['dataset'] not in registered['contract'].get('datasets',[]):state='dataset_not_bound_to_current_contract'
        xx=set()
        if state=='registered_route':
            for e,r in candidates(root,q):
                for x in walk(r):
                    t=ref_tuple(x)
                    if not t:continue
                    if isinstance(x.get('bytes'),int) and x['bytes']>MAX_ORIGINAL:continue
                    h,u=t;xx.add(h);refs[h]=u
        report.append({'source_key':key,'catalogue_id':q['catalogue_id'],'dataset':q['dataset'],'stage':state,'originals_requested':len(xx)})
    (root/'bridge-original-requests.json').write_text(json.dumps(refs,sort_keys=True)+'\n')
    (root/'bridge-staging-audit.json').write_text(json.dumps(report,indent=2)+'\n')

class Archives:
    def __init__(self,index):self.index=index
    def get_object(self,Bucket,Key,Range=None):
        if Bucket!=BUCKET or Range is not None or Key not in self.index:raise FileNotFoundError('archive_not_staged')
        p=self.index[Key];return {'Body':p.open('rb'),'ContentLength':p.stat().st_size}
    def head_object(self,Bucket,Key):
        if Bucket!=BUCKET or Key not in self.index:raise FileNotFoundError('archive_not_staged')
        return {'ContentLength':self.index[Key].stat().st_size}

def run(root,batch):
    from forecast30_worker import depth,old_seen,prior_published,admit_one,produce,exact_committed_original_refs,valid_art,record_time,frame_key
    # Keep the calibrated profile/NLP imports intact, then enable the pinned
    # collector validators from a separate source-only snapshot.
    import metadata_engine
    metadata_engine.__path__.insert(0,str(root/'bridge-code/metadata_engine'))
    sys.path.append(str(root/'bridge-code'))
    from metadata_engine.evidence import evidence_for,RawFailure
    from metadata_engine.labelling import label_observation
    def offline(event,args):
        if event in {'socket.getaddrinfo','socket.connect','socket.sendto'}:raise PermissionError('bridge_archive_only')
    sys.addaudithook(offline)
    routes,contracts,entries=frozen(root);entries={s['id']:s for s in entries}
    ids,recids=old_seen();blocked=set()
    for f in (root/'publication').glob('fresh-*-athena-readback.json'):
        b=f.name.removesuffix('-athena-readback.json')
        m=root/'publication'/(b+'-manifest.json')
        if m.is_file():blocked.update(json.loads(m.read_bytes())['sources'])
    for o in prior_published(root,batch):
        ids.add(o['observation_id']);recids.add((o['source_key'],o['source_record_id']))
    paths=depth.cached_paths(root)
    refs=json.loads((root/'bridge-original-requests.json').read_bytes())
    by_key={}
    for h,u in refs.items():
        p=paths.get(h) or root/'bridge-originals'/h
        if p.is_file() and p.stat().st_size<=MAX_ORIGINAL and sha(p.read_bytes())==h:
            by_key[urlsplit(u).path.lstrip('/')]=p;paths[h]=p
    s3=Archives(by_key);rows=[];good=[];report=[]
    for q in routes:
        source=q['source_key'];cid=q['catalogue_id'];r0=contracts.get(source);failure=Counter();num=0
        if source in blocked or not r0 or r0['state']!='enabled' or q['dataset'] not in r0['contract'].get('datasets',[]) or cid not in entries:
            reason=('already_committed' if source in blocked else 'no_registered_source_contract' if not r0 else
                    'source_not_enabled' if r0['state']!='enabled' else 'source_profile_or_dataset_not_bound')
            report.append({'source_key':source,'catalogue_id':cid,'dataset':q['dataset'],'admitted':0,'faults':{reason:1}});continue
        c=r0['contract'];e={**entries[cid],'profile':int(entries[cid]['profile'])}
        for ex,r in candidates(root,q):
            rec=(source,str(r['source_record_id']))
            if rec in recids:failure['prior_record']+=1;continue
            safe=[]
            for x in walk(r):
                t=ref_tuple(x)
                if not t:continue
                h,u=t;k=urlsplit(u).path.lstrip('/')
                if k not in by_key:continue
                v={**x,'s3_uri':u,'sha256':h}
                if 'key' in v:v['key']=k
                if v not in safe:safe.append(v)
            if not safe:failure['no_staged_exact_original']+=1;continue
            current={**r,'payload':{**r['payload'],'source_evidence':safe},'source_evidence':[]}
            try:
                artifacts=evidence_for(current,c,s3,BUCKET)
                if not artifacts or not all(valid_art(a) and depth.hash_art(a) in paths for a in artifacts):
                    failure['contract_reported_unstaged_artifact']+=1;continue
                envelope={'artifact_kind':'provider_record','s3_uri':ex['s3_uri'],'sha256':ex['sha256'],
                          'origin':'first_party_source','representation':'collector envelope only; not substantive original'}
                o=label_observation({**current,'raw_s3_uri':ex['s3_uri'],'raw_sha256':ex['sha256'],
                      'raw_completeness_status':'complete','raw_artifacts':[envelope,*artifacts]},c)
            except Exception as error:
                detail=str(error) if isinstance(error,RawFailure) else type(error).__name__
                failure[detail if re.fullmatch('[a-z0-9_:,-]{1,110}',detail) else type(error).__name__]+=1;continue
            originals,_=exact_committed_original_refs(o,e['profile']);date,kind=record_time(o)
            if not originals or not date or o['observation_id'] in ids:failure['original_or_stable_time_unavailable']+=1;continue
            h=depth.hash_art(originals[0]);group,basis=frame_key(o,cid,h)
            receipt={'job_id':ex['sha256'],'key':urlsplit(ex['s3_uri']).path.lstrip('/'),'sha256':ex['sha256'],
                     'publication_receipt_uri':q['committed_partition_manifest'],'receipt_sha256':q['committed_manifest_sha256'],
                     'kind':LANE,'source_contract_sha256':r0['sha256'],'source_contract_version':c['contract_version'],
                     'bridge_worker_source_sha256':sha(Path(__file__).read_bytes())}
            row={'entry':e,'observation':o,'receipt':receipt,'candidate_refs':originals,'frame_time':date,'frame_time_basis':kind,
                 'split_group':depth.fingerprint(LANE,cid,group),'group_basis':basis}
            a=admit_one((row,paths,root))
            if a['status']!='admitted':failure[(a['status']+':'+str(a.get('reason') or 'unspecified')).split(';')[0][:130]]+=1;continue
            recids.add(rec);ids.add(o['observation_id']);a['known_event_group']=row['split_group'];good.append(a);rows.append(row);num+=1
            if num>=4:break
        report.append({'source_key':source,'catalogue_id':cid,'dataset':q['dataset'],'admitted':num,'faults':dict(failure)})
    (root/'bridge-admission-audit.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'worker':depth.WORKER,'bridge_admitted':len(good),'sources_with_admission':len({r['source_key'] for r in report if r['admitted']})}),flush=True)
    if good:
        f=root/'batch-frames'/(batch+'.frame');depth.write_rows(f,rows)
        # Keep these exact originals available to the normal producer and its cache.
        for h,p in paths.items():
            if p.parent==root/'bridge-originals':
                d=root/'originals'/h
                if not d.exists():os.link(p,d)
        produce(root,batch,good,sha(f.read_bytes()),root,False)

if __name__=='__main__':
    root=Path(sys.argv[1]);stage=sys.argv[2] if len(sys.argv)>2 else 'probe'
    if stage=='probe':probe(root)
    elif stage=='plan':plan(root)
    elif stage=='run':run(root,sys.argv[3])
    else:raise ValueError(stage)
