"""m7i-only source prose mention pilot. Span accuracy and oracle UUID accuracy are separate."""
import argparse, hashlib, json, os, re, sys
from collections import Counter,defaultdict
from datetime import datetime,timezone
from pathlib import Path
from uuid import UUID

DEPTH=Path('/home/ec2-user/semiotic-run/non-news-entity-depth-2026-12-10')
sys.path.insert(0,str(DEPTH))
from entity_depth_worker import (artifact_path,cached_paths,read_rows,write_rows,out,csv_out,
                                 hash_art,BOARD,WORKER,source_digest,FDA,sec_multi)
from nonnews_calibration_worker import find_bound_json

MODEL=Path('/home/ec2-user/semiotic-run/isic-news-benchmark/independent-field-tests-dec08/gliner/model')
VERSION='nonnews-free-text-entities@1.0.0'
SEED='nonnews-free-text-original-passages-dec10-v1'
TYPES={
 'person':'person','organization or company':'organization','named department or business unit':'organizational_unit',
 'geographic place':'place','named facility':'facility','named vehicle or equipment asset':'physical_asset',
 'branded product or named software':'product','named substance or commodity':'substance','disease or syndrome':'condition',
 'named project or program':'project','named research study or clinical trial':'study','identified patent or trademark':'intellectual_property',
 'named financial instrument':'financial_instrument','listed security ticker':'financial_listing',
 'named law regulation or contract':'legal_or_regulatory_instrument','named technical standard':'standard',
 'named information resource or publication':'information_resource',
}
TEXT_FIELDS={
 '073':{'title','description','descriptionofcontent','descriptioncontent','content','objectiveandrationale','objectives','summary'},
 '043':{'description','awarddescription','awarddescriptiontext','transactiondescription','projectdescription'},
 '062':{'title','description','synopsis','body','subject','abstract','longdescription'},
 '032':{'productdescription','actiondescription','violationdescription','actiontaken'},
 '033':{'chargestatement','productdescription','refusalreason','chargedescription'},
 '034':{'shortdescription','longdescription','citationtext','citationdescription','observationdescription'}}
CAT={'005','073','043','062'}
CAP=24000

def sha(b):return hashlib.sha256(b).hexdigest()
def jd(p):return json.loads(p.read_text())
def norm(s):return ' '.join(str(s).casefold().split())
def key(s):return re.sub(r'[^\w]+','',norm(s),flags=re.UNICODE)
def utc(x):
    if isinstance(x,datetime):r=x
    elif not isinstance(x,str):return None
    else:
        try:r=datetime.fromisoformat(x.replace('Z','+00:00'))
        except ValueError:return None
    return r.astimezone(timezone.utc) if r.tzinfo else r.replace(tzinfo=timezone.utc)
def display_date(x):return utc(x).isoformat() if utc(x) else None
def skim(s):return ' '.join(s.split())
def fp(*x):return sha(json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode())
def esc(x):return str(x).replace('~','~0').replace('/','~1')
def is_prose(s):
    return 28<=len(s) and len(re.findall(r'[^\W\d_]+',s))>=4 and not s.startswith(('https://','http://','www.'))
def flatten(html_text):
    from lxml import html,etree
    try:
        d=html.fromstring(html_text,parser=html.HTMLParser(encoding='utf-8',recover=True))
        for x in d.xpath('//script|//style|//head|//noscript|//svg|//*[starts-with(name(),"ix:hidden")]'):
            if x.getparent() is not None:x.drop_tree()
        return skim(' '.join(d.itertext()))
    except (ValueError,etree.LxmlError):return skim(str(html_text))
def text_views(x,raw):
    o=x['row']['observation'];cat=x['row']['entry']['id']
    if cat=='005':
        form=str((o.get('payload') or {}).get('form') or '')
        for i,m in enumerate(re.finditer(rb'<DOCUMENT>(.*?)</DOCUMENT>',raw,re.S)):
            b=m[1]
            k=re.search(rb'<TYPE>\s*([^\r\n<]+)',b)
            t=re.search(rb'<TEXT>(.*?)</TEXT>',b,re.S)
            if not k or not t or k[1].decode('ascii','replace').strip() not in {form,'EX-99','EX-99.1','EX-99.2'}:continue
            f=re.search(rb'<FILENAME>\s*([^\r\n<]+)',b)
            s=flatten(t[1])
            if is_prose(s):yield s,{'type':'sec_document_transcript','document_index':i+1,
                'document_bytes_start':m.start(),'document_bytes_end':m.end(),
                'filename':f[1].decode('ascii','replace').strip() if f else None,'source_form':form}
        return
    z=json.loads(raw);rid=str(o['source_record_id'])
    if cat=='073':
        match=[(r,'/items/'+str(i)) for i,r in enumerate(z.get('items',[])) if isinstance(r,dict) and str(r.get('id'))==rid]
        if len(match)!=1:return
        row,root=match[0]
    elif cat in FDA:
        match=[(r,'/result/'+str(i)) for i,r in enumerate(z.get('result',[])) if isinstance(r,dict) and source_digest(r)==rid]
        if not match:return
        row,root=match[0]
    else:
        m=find_bound_json(z,o,cat)
        if not m:return
        row,root=m
    stack=[(row,root,0)]
    while stack:
        node,path,depth=stack.pop()
        if depth>4:continue
        if isinstance(node,dict):
            for k,v in sorted(node.items(),reverse=True):
                p=path+'/'+esc(k)
                if isinstance(v,str) and key(k) in TEXT_FIELDS.get(cat,set()):
                    value=flatten(v) if re.search(r'<[A-Za-z][^>]*>',v) else skim(v)
                    if is_prose(value):yield value,{'type':'json_pointer_transcript','pointer':p}
                elif isinstance(v,(list,dict)):stack.append((v,p,depth+1))
        elif isinstance(node,list):
            stack.extend((v,path+'/'+str(i),depth+1) for i,v in enumerate(node) if isinstance(v,(list,dict)))

def segment(s,limit=420):
    # Keep offsets against the same archived transcript, not an English translation.
    a=0
    while a<len(s):
        b=min(a+limit,len(s))
        if b<len(s):
            tail=s[a:b]
            hits=list(re.finditer(r'[.!?。！？]\s+|[;；]\s+',tail))
            b=a+hits[-1].end() if hits and hits[-1].end()>limit*.45 else (s.rfind(' ',a,b) if ' ' in tail else b)
        if b<=a:b=min(a+limit,len(s))
        lo=a
        while lo<b and s[lo].isspace():lo+=1
        hi=b
        while hi>lo and s[hi-1].isspace():hi-=1
        if hi>lo:yield lo,hi
        a=b
        while a<len(s) and s[a].isspace():a+=1

def db():
    import importlib.util
    bridge=Path(__file__).resolve().parent/'registry-bridge'
    spec=importlib.util.spec_from_file_location('free_text_registry_db',bridge/'metadata_engine/runtime_db.py')
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Database(jd(bridge/'config/metadata-engine.json'))
def check_registry():
    try:
        with db().tx() as c:
            c.execute('START TRANSACTION READ ONLY')
            for table in ('entities','entity_identifiers','entity_names'):
                c.execute('SELECT 1 FROM '+table+' LIMIT 0')
        return {'status':'read_only_available'}
    except Exception as e:
        return {'status':'not_available_from_worker','error_class':type(e).__name__,
                'error_code':e.args[0] if e.args and isinstance(e.args[0],int) else None,
                'missing_module':getattr(e,'name',None) if isinstance(e,ModuleNotFoundError) else None}

def prepare(root):
    p=DEPTH/'verify-sealed.jsonl.gz'
    cohort=sorted(read_rows(p),key=lambda x:fp(SEED,x['known_event_group']))
    groups=set();by=Counter();available=Counter();passages=[];docs=[];skips=Counter()
    cache=cached_paths(DEPTH)
    indexed={r['observation_id']:r for r in read_rows(DEPTH/'typed-observations.jsonl.gz')}
    for x in cohort:
        o=x['row']['observation'];cat=x['row']['entry']['id'];obs=o['observation_id']
        source=o['source_key']
        if cat not in CAT or by[cat]>=7 or x['known_event_group'] in groups:continue
        try:
            raw=artifact_path(DEPTH,x,cache)
            views=list(text_views(x,raw))
        except (ValueError,TypeError,KeyError,OSError) as e:
            skips[source+':'+type(e).__name__]+=1;continue
        total=sum(len(t) for t,l in views)
        # Use smaller complete originals. Longer SEC filings are explicitly out of this CPU pilot.
        if not 70<=total<=CAP:
            skips[source+(':outside_text_budget' if total else ':no_bound_prose')]+=1;continue
        ds=[]
        for i,(s,l) in enumerate(views,1):
            # Adjacent fragments have one continuous source transcript, including repeated mentions.
            for a,b in segment(s):
                text=s[a:b]
                if not is_prose(text):continue
                ds.append({'passage_id':fp(obs,i,a,b)[:14],'observation_id':obs,'source':source,
                           'locator':{**l,'view':i,'transcript_start':a,'transcript_end':b},
                           'original_uri':x['original']['s3_uri'],'original_sha256':hash_art(x['original']),
                           'text':text,'text_sha256':sha(text.encode())})
        if not ds:
            skips[source+':no_prose_windows']+=1;continue
        groups.add(x['known_event_group']);by[cat]+=1;available[source]+=1
        native=indexed[obs]['entity_mentions']
        ids=[]
        if cat=='005':
            candidates=sec_multi(x,raw)
            ids=[{'name':m['name'],'cik':m['proposed_native_id'],'role':m['role'],
                  'id_evidence':m['identity_evidence']['locator']} for m in candidates if m['proposed_native_id']]
        docs.append({'observation_id':obs,'source':source,'cat':cat,'passages':len(ds),'transcript_characters':total,
                     'artifact_sha256':hash_art(x['original']),'available_at':display_date(indexed[obs].get('available_at')),
                     'source_record_id':o['source_record_id'],'native_entities':native,'sec_header_controls':ids})
        passages.extend(ds)
    # Score one frozen passage per sampled original. The rank uses simple proper-name
    # typography as a density proxy only, not the mention predictions or a registry index.
    panel=[]
    for d in docs:
        pp=[p for p in passages if p['observation_id']==d['observation_id']]
        def density(p):
            s=p['text']; n=len(re.findall(r'\b[A-Z][a-z]{2,}\b',s))
            return (-min(n,12),fp(SEED,p['passage_id']))
        selected=min(pp,key=density)
        panel.append({**selected,'sec_header_controls':d['sec_header_controls']})
    write_rows(root/'passages.jsonl.gz',passages)
    out(root/'documents.json',docs)
    out(root/'passage-panel.json',panel)
    out(root/'registry-probe.json',check_registry())
    out(root/'passage-manifest.json',{'version':VERSION,'worker':WORKER,'records':len(docs),'source_counts':dict(available),
       'prose_windows':len(passages),'scored_passages_target':len(panel),'admission_skips_during_sampling':dict(skips),
       'source_sealed_sha256':sha(p.read_bytes()),'passages_sha256':sha((root/'passages.jsonl.gz').read_bytes()),
       'panel_sha256':sha((root/'passage-panel.json').read_bytes()),'documents_sha256':sha((root/'documents.json').read_bytes()),
       'scope':'structured-source prose fields and primary SEC documents plus principal release exhibits, each record <=24k transcript characters'})
    print(json.dumps(jd(root/'passage-manifest.json')),flush=True)
    print(json.dumps(jd(root/'registry-probe.json')),flush=True)

def boundary(s,a,b):
    def word(c):return c.isascii() and (c.isalnum() or c=='_')
    return not ((a>0 and word(s[a-1]) and word(s[a])) or (b<len(s) and word(s[b-1]) and word(s[b])))
def instances(s,surface):
    return [(m.start(),m.end()) for m in re.finditer(re.escape(surface),s) if boundary(s,m.start(),m.end())]
def mkey(m):return m['start'],m['end'],m['type']
def row(s,a,b,typ,orig,score=None):
    if not isinstance(a,int) or not isinstance(b,int) or not (0<=a<b<=len(s)) or not boundary(s,a,b):
        return None
    return {'start':a,'end':b,'type':typ,'text':s[a:b],'methods':[orig],'confidence':score}
RX=[
 ('study',r'\bNCT\d{8}\b'),
 ('standard',r'\b(?:ISO(?:/IEC)?|IEC|ASTM|ANSI|IEEE)\s+[A-Z0-9]{2,}(?:[-:]\d{1,5}){0,3}\b'),
 ('standard',r'\b(?:DEAS|EAS|TZS)\s+\d{2,5}(?:-\d{1,2})?:\s*\d{4}\b'),
 ('financial_instrument',r'\b(?:Series [A-Z0-9-]+ (?:Preferred Stock|Notes)|CUSIP\s+[A-Z0-9]{9})\b'),
 ('legal_or_regulatory_instrument',r'\b(?:\d+\s+(?:C\.F\.R\.|CFR|U\.S\.C\.|USC)\s+§?\s*[0-9.]+[a-z]?|Securities Exchange Act of 1934|Securities Act of 1933|Investment Company Act of 1940)\b'),
 ('legal_or_regulatory_instrument',r'\bG/(?:TBT|SPS)/N/[A-Z]{2,3}/\d+(?:/(?:Add|Corr|Rev)\.\d+)?\b'),
 ('legal_or_regulatory_instrument',r'\b(?:Implementing|Delegated) Regulation \(EU\) \d{4}/\d{1,5}\b'),
 ('legal_or_regulatory_instrument',r'\bRule\s+(?:\d{2}[a-z]-\d+[a-z]?|\d{3,4}\([a-z]\))',re.I),
 ('legal_or_regulatory_instrument',r'(?<=CONTRACT NUMBER: )[A-Z0-9]{10,20}\b'),
]
LOW_GENERIC={'company','board','board of directors','subsidiaries','registrant','department','contractor','contractors','vendor','award',
             'manufacturer','manufacturers','staff','chair','program','firms','industry','services','state','state of','federal government'}
def filtered(m):
    s=m['text']
    if len(s)<2 or len(s)>140 or not any(c.isalpha() for c in s) or norm(s).strip('.,') in LOW_GENERIC:return False
    if m['type'] in {'person','organization','organizational_unit','place','facility','financial_listing'}:
        if s.isascii() and not any(c.isupper() for c in s):return False
    return bool(s==s.strip() and not s.startswith(('http://','https://')))

def native_and_rules(p,d):
    s=p['text']; result=[]
    for n in d['native_entities']:
        if n['entity_type'] not in set(TYPES.values()):continue
        result.extend(row(s,a,b,n['entity_type'],'exact_source_native_name') for a,b in instances(s,n['name']))
    for r in RX:
        typ,rx=r[:2]
        result.extend(row(s,m.start(),m.end(),typ,'typed_identifier_or_citation') for m in re.finditer(rx,s,r[2] if len(r)==3 else re.I))
    return [m for m in result if m]

def variants(p,d,preds):
    s=p['text']; base=[]
    for ff in preds:
        m=row(s,ff['start'],ff['end'],TYPES[ff['label']],'gliner_multi',float(ff['score']))
        if m and m['text']==ff['text']:base.append(m)
    cands=[m for m in base if filtered(m)]+native_and_rules(p,d)
    out={}
    for m in cands:
        k=mkey(m)
        if k not in out:out[k]=dict(m,methods=list(m['methods']))
        else:out[k]['methods']=sorted(set(out[k]['methods']+m['methods']))
    # When a model re-labels an exact native/typed-rule span, keep the
    # higher-evidence type. Preserve different spans and repeated occurrences.
    exact={(m['start'],m['end']) for m in out.values() if any(x!='gliner_multi' for x in m['methods'])}
    result=[m for m in out.values() if (m['start'],m['end']) not in exact or any(x!='gliner_multi' for x in m['methods'])]
    return base,sorted(result,key=mkey)

def freeze(root):
    panel={p['passage_id']:p for p in jd(root/'passage-panel.json')}
    ref=jd(root/'reviewed-spans.json')
    if set(ref)!=set(panel):raise ValueError('each reviewed passage needs an explicit reference including empty ones')
    result={}
    for pid,items in ref.items():
        p=panel[pid];fixed=[]
        for it in items:
            t,typ=it[:2]; hits=instances(p['text'],t)
            if not hits or typ not in TYPES.values():raise ValueError((pid,it,'invalid span or type'))
            if len(it)==3:
                loc=it[2]
                if loc=='all':chosen=hits
                else:chosen=[hits[int(loc)-1]]
            elif len(hits)==1:chosen=hits
            else:raise ValueError((pid,it,'specify which occurrence or all'))
            for a,b in chosen:fixed.append(row(p['text'],a,b,typ,'assistant_reviewed_original'))
        if len(set(map(mkey,fixed)))!=len(fixed):raise ValueError((pid,'duplicate review span'))
        result[pid]=sorted(fixed,key=mkey)
    f={'worker_code_sha256':sha(Path(__file__).read_bytes()),
       'reference_sha256':sha((root/'reviewed-spans.json').read_bytes()),'reference_compiled_sha256':fp(result),
       'manifest_sha256':sha((root/'passage-manifest.json').read_bytes()),'panel_sha256':sha((root/'passage-panel.json').read_bytes()),
       'scope':'assistant-reviewed exact occurrences frozen before inference, no independent human adjudication'}
    if (root/'freeze.json').exists() and jd(root/'freeze.json')!=f:raise ValueError('the benchmark has already been frozen')
    out(root/'compiled-gold.json',result);out(root/'freeze.json',f)
    print(json.dumps({'passages':len(result),'reviewed_mentions':sum(map(len,result.values()))}),flush=True)

def integrity(root):
    manifest=jd(root/'passage-manifest.json')
    f=jd(root/'freeze.json')
    for n,exp in [('passage-manifest.json',f['manifest_sha256']),('passage-panel.json',manifest['panel_sha256']),
                  ('passages.jsonl.gz',manifest['passages_sha256']),('documents.json',manifest['documents_sha256']),
                  ('reviewed-spans.json',f['reference_sha256'])]:
        if sha((root/n).read_bytes())!=exp:raise ValueError('changed benchmark input '+n)
    if sha(Path(__file__).read_bytes())!=f['worker_code_sha256'] or fp(jd(root/'compiled-gold.json'))!=f['reference_compiled_sha256']:
        raise ValueError('changed worker or reference after freeze')

def infer(root):
    import time
    integrity(root)
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    import torch
    torch.set_num_threads(3)
    from gliner import GLiNER
    model=GLiNER.from_pretrained(str(MODEL),local_files_only=True)
    passages=list(read_rows(root/'passages.jsonl.gz'))
    docs={d['observation_id']:d for d in jd(root/'documents.json')}
    outrows=[];time0=time.monotonic()
    for i in range(0,len(passages),8):
        batch=passages[i:i+8]
        preds=model.batch_predict_entities([p['text'] for p in batch],list(TYPES),threshold=.35,flat_ner=False)
        for p,ff in zip(batch,preds,strict=True):
            b,a=variants(p,docs[p['observation_id']],ff)
            outrows.append({'passage_id':p['passage_id'],'text_sha256':p['text_sha256'],'baseline':b,'evidence_union':a})
        if i%64==0: print('passages',len(outrows),'of',len(passages),flush=True)
    write_rows(root/'predictions.jsonl.gz',outrows)
    out(root/'inference-summary.json',{'passages':len(outrows),'seconds':round(time.monotonic()-time0,2),
        'model_path':str(MODEL),'threshold':.35,'variants':['baseline','evidence_union'],
        'prediction_sha256':sha((root/'predictions.jsonl.gz').read_bytes())})
    print(json.dumps(jd(root/'inference-summary.json')),flush=True)

TYPE_DB={'location':'place','security':'financial_instrument','publication':'information_resource',
         'trial':'study','vessel':'physical_asset','patent':'intellectual_property','grant':'project'}
def compare(a,b):
    if not a or not b:return False
    return str(a).strip().casefold()==str(b).strip().casefold()
def identifier(ns,value):
    ns=ns.upper()
    s=str(value).strip()
    if ns=='CIK':
        if not re.fullmatch(r'\d{1,10}',s) or int(s)==0:return None
        return ns,s.zfill(10)
    if ns=='UEI' and re.fullmatch(r'[A-Z0-9]{12}',s):
        return ns,s
    if ns=='LEI' and re.fullmatch(r'[A-Z0-9]{20}',s):
        return ns,s
    return None
def valid(r,typ,at):
    known,lo,hi,created=map(utc,(r.get('known_at'),r.get('valid_from'),r.get('valid_to'),r.get('created_at')))
    return bool(r['entity_type']==typ and r['review_status']=='verified' and r['lifecycle_status']=='active'
                and r['evidence_uri'] and at and known and max(known,created or known)<=at
                and (not lo or lo<=at) and (not hi or at<hi))
def registry_requests(root,actual,oracle):
    names={n for p in actual for m in p['evidence_union'] for n in (norm(m['text']),)}
    names.update(norm(m['text']) for v in jd(root/'compiled-gold.json').values() for m in v)
    names.update(norm(x['text']) for x in oracle)
    names={n for n in names if 2<=len(n)<=180}
    ids={tuple(z['identifier']) for z in oracle}
    return {'names':sorted(names),'ids':sorted(ids)}

def read_snapshot(queries):
    names=defaultdict(list);ids=defaultdict(list)
    with db().tx() as c:
        c.execute('START TRANSACTION READ ONLY')
        def query(table,value,target,filters,args):
            base=f'''SELECT e.entity_id,e.entity_type,e.lifecycle_status,e.created_at,t.review_status,
               t.evidence_uri,t.known_at,t.valid_from,t.valid_to,{value}
               FROM {table} t JOIN entities e ON e.entity_id=t.entity_id WHERE {filters}'''
            c.execute(base,args)
            for r in c.fetchall():
                r['entity_uuid']=str(UUID(bytes=r.pop('entity_id')))
                r['entity_type']=TYPE_DB.get(r['entity_type'],r['entity_type'])
                if table=='entity_names':
                    k=norm(r['name_original'])
                    if k not in args:continue
                else:
                    k=identifier(r['namespace'],r['identifier_value'])
                    if k not in input_ids:continue
                for k0 in ('known_at','created_at','valid_from','valid_to'):
                    r[k0]=display_date(r[k0])
                target[k].append(r)
        req=queries['names']
        for j in range(0,len(req),100):
            batch=req[j:j+100]
            query('entity_names','t.name_original,t.name_kind',names,
                  't.name_normalized IN ('+','.join('%s' for _ in batch)+") AND t.review_status<>'rejected'",batch)
        input_ids={tuple(x) for x in queries['ids']}
        for ns in sorted({k[0] for k in input_ids}):
            id_values={val for a,val in input_ids if a==ns}
            if not id_values:continue
            if ns=='CIK':id_values.update(str(int(v)) for v in list(id_values))
            aliases={'UEI':['UEI','US_UEI','SAM_UEI'],'CIK':['CIK'],'LEI':['LEI']}[ns]
            strings=sorted(id_values)
            query('entity_identifiers','t.namespace,t.identifier_value',ids,
                  't.namespace IN ('+','.join('%s' for _ in aliases)+') AND t.identifier_value IN ('
                  +','.join('%s' for _ in strings)+") AND t.review_status<>'rejected'",aliases+strings)
    return {'names':dict(names),'ids':{'|'.join(k):v for k,v in ids.items()}}

def registry_state(rows,typ,at):
    accepted={r['entity_uuid']:r for r in rows if valid(r,typ,at)}
    if len(accepted)==1:
        u,r=next(iter(accepted.items()))
        return {'uuid':u,'status':'linked_verified_as_of','reference':r['evidence_uri']}
    options={r['entity_uuid'] for r in rows if r['entity_type']==typ and r['lifecycle_status'] in {'active','provisional'}}
    if len(accepted)>1:reason='ambiguous_verified'
    elif not rows:reason='no_registry_row'
    elif not options:reason='type_or_lifecycle_mismatch'
    elif at is None:reason='missing_availability_cutoff'
    elif len(options)>1:reason='multiple_noneligible_registry_rows'
    else:reason='unverified_or_outside_cutoff'
    return {'uuid':None,'status':reason,'matched_registry_options':len(options)}

def resolve_link(m,at,snapshot,ident=None):
    names=registry_state(snapshot['names'].get(norm(m['text']),[]),m['type'],at)
    if not ident:return names
    id_rows=snapshot['ids'].get('|'.join(ident),[])
    status=registry_state(id_rows,m['type'],at)
    if status['uuid']:
        # An exact identifier is stronger, but contradictory verified sources
        # are surfaced for review. Never promote an unsupported alias.
        if names['uuid'] and names['uuid']!=status['uuid']:
            return {'uuid':None,'status':'conflicting_verified_identifier_and_name'}
        for r in id_rows:
            if r['entity_uuid']==status['uuid'] and valid(r,m['type'],at):
                return {**status,'status':'linked_verified_native_identifier'}
    # Never let a name override a conflicting native identifier group.
    if names['uuid']:
        if id_rows and all(r['entity_uuid']!=names['uuid'] for r in id_rows):
            return {'uuid':None,'status':'native_identifier_conflicts_with_verified_name'}
        # This lane requires a verified native ID for a confirmed UUID.
        return {'uuid':None,'status':'native_identifier_unverified','name_lookup_state':names['status']}
    return status

def make_oracle(passages,docs,gold):
    # Independent truth is the source identifier, never an alias lookup.
    outrows={}
    for p in passages:
        d=docs[p['observation_id']]
        for n in d['sec_header_controls']:
            c=identifier('CIK',n['cik'])
            if not c:continue
            name=n['name']
            # Permit only capitalization and terminal punctuation variants:
            # no semantic guessing or copying a registrant CIK to another name.
            core=name.rstrip('., ').strip()
            if len(core)<6:continue
            for m in re.finditer(re.escape(core)+r'\.?(?!\w)',p['text'],re.I):
                lo,hi=m.span()
                if not boundary(p['text'],lo,hi):continue
                txt=m[0]
                k=(d['observation_id'],c,core.casefold())
                ranked=(p['passage_id'] in gold and any(norm(z['text']).rstrip('.')==norm(txt).rstrip('.') and z['type']=='organization'
                         for z in gold[p['passage_id']]),-abs(len(name)-len(txt)))
                if k in outrows and outrows[k]['ranked']>=ranked:continue
                outrows[k]={'passage_id':p['passage_id'],'observation_id':d['observation_id'],'source':d['source'],
                   'text':txt,'type':'organization','start':lo,'end':hi,'identifier':c,'available_at':d['available_at'],
                   'native_basis':'verified_SEC_header_CIK_plus_exact_name_in_body','id_evidence':n['id_evidence'],'ranked':ranked}
        if d['cat']=='043':
            # Span and identifier must be in the same explicit native award
            # field and labelled as one party. Telephone and CAGE are not UEIs.
            m=re.search(r'\bNAME:\s*([^\n]{4,120}?)\s+CONTRACT NUMBER:\s*[A-Z0-9]{10,20}\s+CAGE\s+[A-Z0-9]{5}\s+SAM UEI\s+([A-Z0-9]{12})\b',p['text'])
            if m and (c:=identifier('UEI',m[2])):
                outrows[(d['observation_id'],c,m[1])]={
                    'passage_id':p['passage_id'],'observation_id':d['observation_id'],'source':d['source'],
                    'text':m[1],'type':'organization','start':m.start(1),'end':m.end(1),'identifier':c,'available_at':d['available_at'],
                    'native_basis':'explicit_named_party_and_UEI_in_same_original_award_field',
                    'id_evidence':{'locator':p['locator'],'start':m.start(2),'end':m.end(2)},'ranked':(True,0)}
    return [{k:v for k,v in c.items() if k!='ranked'} for c in outrows.values()]

def fixture():
    at=utc('2026-12-10T00:00:00Z'); a,b,c=[str(UUID(int=i)) for i in (1,2,3)]
    def r(id_,typ='organization',**kw):
        return {'entity_uuid':id_,'entity_type':typ,'review_status':'verified','lifecycle_status':'active',
                'evidence_uri':'fixture://independent_control','known_at':'2025-01-01','valid_from':None,
                'created_at':'2025-01-01','valid_to':None,**kw}
    n={'exact corp':[r(a)],'product corp':[r(a)],'same name':[r(a),r(b)],'same person':[r(a,'person'),r(b,'person')],
       'future corp':[{**r(a),'known_at':'2027-01-01'}],
       'expired corp':[{**r(a),'valid_to':'2026-12-01'}],
       'candidate corp':[{**r(a),'review_status':'candidate'}],
       'other corp':[r(b)],'retired corp':[{**r(a),'lifecycle_status':'retired'}]}
    i={'CIK|0000000001':[r(a)],'CIK|0000000002':[r(b)],'CIK|0000000003':[r(c)]}
    result=[]
    for name,typ,id_,expect in [
        ('Exact Corp','organization',None,a),('Same Name','organization',None,None),
        ('Same Name','organization','0000000002',b),('Same Person','person',None,None),
        ('Exact Corp','organization','0000000001',a),('Exact Corp','organization','0000000002',None),
        ('Subsidiary of Exact Corp','organization',None,None),('Product Corp','product',None,None),
        ('Future Corp','organization',None,None),('Expired Corp','organization',None,None),
        ('Candidate Corp','organization',None,None),('Retired Corp','organization',None,None),
        ('Named Registry Corp','organization','0000000003',c),('Same Name','organization','0000000004',None)]:
        ident=('CIK',id_) if id_ else None
        got=resolve_link({'text':name,'type':typ},at,{'names':n,'ids':i},ident)
        result.append({'cohort':'controlled_fixture','mention':name,'entity_type':typ,'independent_external_id':id_,
                       'expected_uuid':expect,'expected_status':'known_reference' if expect else 'must_abstain',
                       'actual_uuid':got['uuid'],'resolution_state':got['status'],'outcome':'pass' if got['uuid']==expect else 'fail'})
    assert all(r['outcome']=='pass' for r in result)
    return result

def rates(c):
    tp,fp,fn=(c[k] for k in ('tp','fp','fn'))
    return {'matched':tp,'extra':fp,'missed':fn,'reviewed_occurrences':tp+fn,
            'precision':tp/(tp+fp) if tp+fp else None,'recall':tp/(tp+fn) if tp+fn else None,
            'f1':2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None}
def score(root):
    integrity(root)
    prediction=root/'predictions.jsonl.gz'
    if sha(prediction.read_bytes())!=jd(root/'inference-summary.json')['prediction_sha256']:raise ValueError('prediction integrity')
    actual=list(read_rows(prediction));by_id={r['passage_id']:r for r in actual}
    passages=list(read_rows(root/'passages.jsonl.gz'));pp={p['passage_id']:p for p in passages}
    docs={d['observation_id']:d for d in jd(root/'documents.json')}
    if set(pp)!=set(by_id) or any(pp[k]['text_sha256']!=r['text_sha256'] for k,r in by_id.items()):
        raise ValueError('incomplete passage prediction')
    gold=jd(root/'compiled-gold.json')
    metrics={};span_audit=[]
    for variant in ('baseline','evidence_union'):
        overall=Counter();unique=Counter();sources=defaultdict(Counter);types=defaultdict(Counter);seen=set()
        for pid,mentions in gold.items():
            ref={mkey(m):m for m in mentions};got={mkey(m):m for m in by_id[pid][variant]};p=pp[pid]
            source=p['source']
            for k in sorted(set(ref)|set(got)):
                state='tp' if k in ref and k in got else 'fn' if k in ref else 'fp'
                overall[state]+=1;sources[source][state]+=1;types[k[2]][state]+=1
                if p['text_sha256'] not in seen:unique[state]+=1
                m=got.get(k) or ref[k]
                span_audit.append({'variant':variant,'source':source,'observation_id':p['observation_id'],'passage_id':pid,
                  'outcome':{'tp':'matched','fp':'extra','fn':'missed'}[state],
                  'mention':m['text'],'entity_type':k[2],'start':k[0],'end':k[1],'original_uri':p['original_uri'],
                  'locator':json.dumps(p['locator'],ensure_ascii=False),'methods':'|'.join(m['methods'])})
            seen.add(p['text_sha256'])
        metrics[variant]={'overall':rates(overall),'unique_exact_text':rates(unique),
             'per_source':{s:rates(c) for s,c in sorted(sources.items())},'per_type':{s:rates(c) for s,c in sorted(types.items())},
             'distinct_reviewed_passage_texts':len(seen)}
    oracle=make_oracle(passages,docs,gold);requests=registry_requests(root,actual,oracle)
    out(root/'registry-requests.json',requests)
    try:
        if (root/'read-only-registry-snapshot.json').is_file():
            relay=jd(root/'read-only-registry-snapshot.json')
            if relay['requests_sha256']!=fp(requests):raise ValueError('registry snapshot entered for a different benchmark')
            snapshot=relay['snapshot']
        else:snapshot=read_snapshot(requests)
        regstatus='read_only_available'
    except (OSError,ImportError,ValueError) as e:
        snapshot={'names':{},'ids':{}};regstatus='unavailable_'+type(e).__name__
    except Exception as e:
        # Access failure does not become a spurious negative label or success.
        print(json.dumps({'rds_error_class':type(e).__name__,'error_code':e.args[0] if e.args and isinstance(e.args[0],int) else None}),flush=True)
        snapshot={'names':{},'ids':{}};regstatus='unavailable_'+type(e).__name__
    fixture_rows=fixture()
    uuid=[];entity_output=[];coverage=[];linkstates=Counter()
    for o in oracle:
        at=utc(o['available_at']); id_=o['identifier']; keyid='|'.join(id_)
        r=snapshot['ids'].get(keyid,[])
        gold_id=registry_state(r,o['type'],at)
        def export(variant,g):
            expected=gold_id['uuid']
            return {'cohort':variant,'source':o['source'],'observation_id':o['observation_id'],'passage_id':o['passage_id'],
               'mention':o['text'],'entity_type':o['type'],'independent_external_id':keyid,'identifier_evidence':json.dumps(o['id_evidence']),
               'expected_uuid':expected,'expected_status':gold_id['status'] if regstatus=='read_only_available' else regstatus,
               'actual_uuid':g['uuid'],'resolution_state':g['status'],
               'outcome':('pass' if g['uuid']==expected else 'miss' if not g['uuid'] else 'wrong_uuid') if expected else 'unscorable'}
        # Name-only is independent: its input does not include the ID that supplied the oracle UUID.
        uuid.append(export('live_name_only_oracle',resolve_link(o,at,snapshot)))
        # This measures whether having native proof changes coverage, not blind identity accuracy.
        uuid.append(export('live_with_native_identity_evidence',resolve_link(o,at,snapshot,id_)))
    for p in passages:
        pid=p['passage_id'];d=docs[p['observation_id']]
        a=by_id[pid]['evidence_union']
        for m in a:
            l=resolve_link(m,utc(d['available_at']),snapshot)
            if regstatus!='read_only_available':l={'uuid':None,'status':regstatus}
            linkstates[l['status']]+=1
            entity_output.append({'source':p['source'],'observation_id':p['observation_id'],'passage_id':pid,
                'mention':m['text'],'entity_type':m['type'],'passage_start':m['start'],'passage_end':m['end'],
                'transcript_start':p['locator']['transcript_start']+m['start'],'transcript_end':p['locator']['transcript_start']+m['end'],
                'registry_uuid':l['uuid'],'registry_status':l['status'],'original_uri':p['original_uri'],'original_sha256':p['original_sha256'],
                'locator':json.dumps(p['locator'],ensure_ascii=False),'methods':'|'.join(m['methods'])})
        coverage.append({'source':p['source'],'observation_id':p['observation_id'],'passage_id':pid,
            'prose_characters':len(p['text']),'candidate_mentions':len(a),'reviewed_for_accuracy':pid in gold,
            'reviewed_mention_count':len(gold[pid]) if pid in gold else None,'original_uri':p['original_uri']})
    live=Counter(r['outcome'] for r in uuid if r['cohort']=='live_name_only_oracle')
    live_expected=Counter(r['expected_status'] for r in uuid if r['cohort']=='live_name_only_oracle')
    verified=sum(n for k,n in live.items() if k!='unscorable')
    summary={'worker':WORKER,'version':VERSION,'read_only_registry_status':regstatus,'scope':jd(root/'passage-manifest.json'),
       'span_metrics':metrics,'names_requested':len(requests['names']),'names_with_any_registry_rows':len(snapshot['names']),
       'live_external_id_controls':len(oracle),'live_controls_with_scorable_uuid':verified,'live_control_expected_status':dict(live_expected),
       'live_name_only_oracle_outcomes':dict(live),'live_name_only_oracle_accuracy':live['pass']/verified if verified else None,
       'live_native_evidence_outcomes':dict(Counter(r['outcome'] for r in uuid if r['cohort']=='live_with_native_identity_evidence')),
       'end_to_end_candidates':len(entity_output),'end_to_end_registry_states':dict(linkstates),
       'link_fixtures_passed':sum(r['outcome']=='pass' for r in fixture_rows),'link_fixtures_total':len(fixture_rows),
       'registry_writes':0,'athena_writes':0,'extractor_runtime':jd(root/'inference-summary.json')}
    out(root/'metrics.json',summary)
    csv_out(root/'span-audit.csv',span_audit,list(span_audit[0]))
    csv_out(root/'uuid-audit.csv',uuid+fixture_rows,['cohort','source','observation_id','passage_id','mention','entity_type',
        'independent_external_id','identifier_evidence','expected_uuid','expected_status','actual_uuid','resolution_state','outcome'])
    csv_out(root/'mention-output.csv',entity_output,list(entity_output[0]))
    csv_out(root/'passage-coverage.csv',coverage,list(coverage[0]))
    before=metrics['baseline']['overall'];after=metrics['evidence_union']['overall']
    rep=[
      '# Non-news free-text entity and registry UUID pilot','',
      f"Ran on m7i {WORKER}. Read {len(passages)} prose windows from {len(docs)} committed originals; an assistant reviewed one fixed passage per original before the inference run.",
      'No editorial news. This tests a limited set of source text routes, not whole-document human review. Exact repeated text is scored separately in the sensitivity view. No production writes.','',
      '## Mention extraction','',
      f"GLiNER alone matched {before['matched']}/{before['reviewed_occurrences']} reviewed occurrences with {before['extra']} extras (F1 {before['f1']:.3f}).",
      f"The evidence union matched {after['matched']}/{after['reviewed_occurrences']} with {after['extra']} extras and {after['missed']} missed (F1 {after['f1']:.3f}).",
      'The evidence union adds exact source-name anchors and source-shaped identifiers, and filters generic roles. Spans retain original SHA-256 and native JSON or SEC byte locators. Cases without a name remain valid negatives.',
      'Human-independent adjudication and full-document recall remain unmeasured.','',
      '## Registry UUID linking','',
      f"Read-only registry status: {regstatus}. Verified native-ID UUIDs were available for {verified}/{len(oracle)} live identity controls. Name-only oracle outcomes: {dict(live)}.",
      f"The source-ID-assisted variant is a routing diagnostic, not independent UUID accuracy: {summary['live_native_evidence_outcomes']}. RDS candidates, collisions and out-of-time names are not canonical links.",
      f"Controlled tests passed {summary['link_fixtures_passed']}/{summary['link_fixtures_total']}. They are separate from live UUID accuracy.",
      f"End-to-end {len(entity_output)} extracted mention candidates. Registry states: {dict(linkstates)}.",
      '',
      '[Span audit](span-audit.csv) · [UUID audit](uuid-audit.csv) · [All extracted mentions](mention-output.csv) · [Metrics](metrics.json)'
    ]
    (root/'README.md').write_text('\n'.join(rep)+'\n')
    print('\n'.join(rep[:17]),flush=True)

def registry_probe(root):
    v=check_registry()
    out(root/'registry-probe.json',v); print(json.dumps(v),flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('phase',choices=('prepare','freeze','infer','score','registry-probe'))
    p.add_argument('root',type=Path)
    a=p.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('m7i worker identity mismatch')
    globals()[a.phase.replace("-", "_")](a.root)
