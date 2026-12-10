"""Non-news metadata calibration. All selection, parsing and scoring run on m7i."""
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor
import argparse,csv,gzip,hashlib,json,os
from pathlib import Path
import re,sqlite3
from urllib.parse import urlsplit

from metadata_original_review import exact_committed_original_refs
from metadata_profile_sample_audit import run_record
from semiotic_sandbox import encoded,sha

WORKER='i-0bc32e0dd5683f801'
BOARD=Path('/sys/devices/virtual/dmi/id/board_asset_tag')
VERSION='nonnews-tags-calibration@1.0.0'
SALT='non-news-calibration-1000-2026-12-10-v1'
# Explicit whitelist excludes ME-01, news wire feeds, mixed personnel feeds,
# article abstracts, and social content. HKEX means first-party issuer filings.
ALLOW={'005','007','042','043','062','048','045','058','151','006','100','066','067','040','074','147','D05'}
BUCKET='data-collection-059416028963-us-east-1-an'
DOC_SOURCE={'005','007','045','D05'}
FOCAL={'005','007','042','043','062'}
HEX=re.compile(r'^[a-f0-9]{64}$')
MAX_BYTES=10*1024*1024
MAX_FRAME_BYTES=4000*1024*1024

def fingerprint(*parts):
    return sha(encoded((SALT,*parts)))
def out(path,value):
    tmp=path.with_suffix(path.suffix+'.part')
    tmp.write_bytes(encoded(value)+b'\n');tmp.replace(path)
def write_rows(path,rows):
    op=gzip.open if path.suffix=='.gz' else open
    with op(path,'wt',encoding='utf-8') as f:
        for x in rows:print(encoded(x).decode(),file=f)
def read_rows(path):
    op=gzip.open if path.suffix=='.gz' else open
    with op(path,'rt',encoding='utf-8') as f:
        for l in f:
            if l.strip():yield json.loads(l)
def csv_out(path,rows,columns):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore');w.writeheader();w.writerows(rows)
def value(v):
    return v.get('value') if isinstance(v,dict) else v
def record_time(o):
    for k in ('available_at','source_published_at','event_at','ingested_at'):
        a=value(o.get(k))
        if isinstance(a,str) and re.match(r'^\d{4}-\d{2}-\d{2}',a):return a,k
    return '',None
def hash_art(a):return str(a.get('sha256') or '').removeprefix('sha256:')
def valid_art(a):
    path=urlsplit(str(a.get('s3_uri') or ''))
    n=a.get('bytes') or 0
    return (HEX.fullmatch(hash_art(a)) and path.scheme=='s3' and path.netloc==BUCKET and
            path.path.startswith('/research-data/') and not path.query and isinstance(n,int) and 0<=n<=MAX_BYTES)
def frame_key(o,cat,h):
    d=(o.get('payload') or {}).get('data') or {}
    if cat=='043':d=d if isinstance(d,dict) else {}
    if not isinstance(d,dict):d={}
    # Prevent known revisions of the same award or opportunity crossing folds.
    if cat in {'043','062'}:
        id_=d.get('Award ID') or d.get('piid') or d.get('solicitationNumber') or d.get('solicitation_number')
        if id_:return str(id_).strip().casefold(), 'procurement_reference'
    if cat in DOC_SOURCE:return h,'document_sha'
    return str(o.get('source_record_id')),'source_record'

def prepare(root):
    with (root/'selection-plan.csv').open(encoding='utf-8-sig') as f:entries={r['id']:r for r in csv.DictReader(f) if r['id'] in ALLOW}
    indexed={}
    for p in sorted((root/'handoffs').glob('*.json'),key=lambda x:('fresh' not in x.stem,x.name)):
        cat=p.stem.split('-')[-1]
        if cat not in entries:continue
        entry=entries[cat];e={**entry,'profile':int(entry['profile'])}
        if e['profile']==1:raise ValueError('news profile entered cohort')
        d=json.loads(p.read_text());d=d.get('frozen',d);receipts={r['job_id']:r for r in d['files']}
        for b in d['batches']:
            if len(b['jobs'])!=1 or sha(encoded(b['observations']))!=b['observations_sha256']:raise ValueError('invalid committed snapshot')
            rec=receipts[b['jobs'][0]]
            if not (rec.get('receipt_sha256') and rec.get('publication_receipt_uri')):continue
            for o in b['observations']:
                if o.get('source_key')!=e['key'] or o.get('quality_status')!='accepted' or o.get('raw_completeness_status')!='complete':continue
                date,kind=record_time(o)
                if not date or not o.get('source_record_id'):continue
                refs,_=exact_committed_original_refs(o,e['profile'])
                rs=[a for a in refs if valid_art(a)]
                if not rs:continue
                h=hash_art(rs[0]);key,k_basis=frame_key(o,cat,h)
                stable_key=(cat,key)
                if stable_key in indexed:continue
                indexed[stable_key]={'entry':e,'observation':o,'receipt':rec,'frame_time':date,
                    'frame_time_basis':kind,'split_group':fingerprint('group',cat,key), 'group_basis':k_basis,
                    'candidate_refs':rs,'frame':'fresh_receipt' if 'fresh' in p.stem else 'retained_verified_receipt'}
    by=defaultdict(list)
    for r in indexed.values():by[r['entry']['id']].append(r)
    requests={};selected=[];bt=0
    paths={}
    for p in [*Path('/home/ec2-user/semiotic-run').rglob('archive'),*Path('/home/ec2-user/semiotic-run').rglob('originals')]:
        if p.is_dir():
            for t in p.iterdir():
                if t.is_file() and HEX.fullmatch(t.name):paths.setdefault(t.name,str(t))
    for cat,rows in sorted(by.items(),key=lambda x:(x[0] not in FOCAL,x[0])):
        cap=230 if cat in FOCAL else 83
        rows=sorted(rows,key=lambda x:fingerprint(x['observation']['observation_id']))
        for r in rows:
            if cap<=0:break
            arts={}
            for a in r['candidate_refs']:
                h=hash_art(a)
                if h not in paths and h not in requests:arts[h]=a
            n=sum(x.get('bytes') or 0 for x in arts.values())
            if bt+n>MAX_FRAME_BYTES:continue
            requests.update(arts);bt+=n
            selected.append(r);cap-=1
    write_rows(root/'frame.jsonl.gz',selected)
    out(root/'original-requests.json',requests)
    out(root/'preexisting-originals.json',paths)
    counts=dict(Counter(e['entry']['id'] for e in selected))
    out(root/'frame-summary.json',{'potential':len(indexed),'selected_for_admission':len(selected),
        'source_counts':counts,'original_transfer_count':len(requests),'expected_transfer_bytes':bt,'worker':WORKER})
    print((root/'frame-summary.json').read_text(),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=('prepare','admit','round1','round2','round3','verify'))
    p.add_argument('run',type=Path)
    a=p.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('wrong worker')
    if (a.run/'expanded-sources.json').exists():
        expanded=json.loads((a.run/'expanded-sources.json').read_text())
        ALLOW.update(expanded);FAMILY_PURPOSE.update(expanded)
    if a.stage=='prepare':prepare(a.run)
    elif a.stage=='admit':admit(a.run)
    else:execute(a.run,a.stage)

def find_bound_json(data,o,cat):
    """Locate a native row by exact provider identity or a unique anchored context."""
    p=(o.get('payload') or {}).get('data') or {}
    rid=str(o['source_record_id']).strip()
    extras=[]
    if isinstance(p,dict):
        for k in ('generated_internal_id','Award ID','noticeId','awardId','id','document_number','patentNumber','applicationNumberText','公司代號','series_id','nct_id','nctId','recall_number','project_num','appl_id','application_number','product_code'):
            if isinstance(p.get(k),(str,int)):extras.append((k,str(p[k]).strip()))
    ids={rid,*[x[1] for x in extras]}
    ids={x for x in ids if len(x)>=3 and len(x)<300}
    keys={'id','nctid','eudractnumber','protocolid','projectnum','applid','recallnumber','registrationnumber','registrationid','recordid','productcode','applicationnumber','inspectionsid','fei','transactionid','companynumber','noticeid','awardid','generatedinternalid','documentnumber','patentnumber','applicationnumbertext','公司代號','seriesid','accessionnumber'}
    def norm(k):return re.sub(r'[\W_]','',str(k).casefold())
    def path_join(path,k):return path+'/'+str(k).replace('~','~0').replace('/','~1')
    matches=[]
    stack=[(data,'',0)]; seen=0
    while stack and seen<35000:
        x,path,depth=stack.pop();seen+=1
        if depth>13:continue
        if isinstance(x,dict):
            rawkeys=[(k,str(v).strip()) for k,v in x.items() if norm(k) in keys and isinstance(v,(str,int)) and str(v).strip() in ids]
            if rawkeys:
                # Prefer exact provider IDs. Context aliases only bind inside the same response.
                points=2 if any(v==rid for k,v in rawkeys) else 1
                matches.append((points,x,path))
            stack.extend((v,path_join(path,k),depth+1) for k,v in x.items() if isinstance(v,(dict,list)))
        elif isinstance(x,list):
            stack.extend((v,path_join(path,i),depth+1) for i,v in enumerate(x) if isinstance(v,(dict,list)))
    if not matches:return None
    high=max(a[0] for a in matches)
    uniq=[(x,path) for pr,x,path in matches if pr==high]
    if len(uniq)>1:
        # A contained exact row and wrapper with the same identity are not
        # disambiguated by field values that could cross record boundaries.
        return None
    return uniq[0]

def raw_view(raw,o,cat):
    """Bound native cells and exact excerpts used for the experimental tags."""
    from metadata_profile_native import detect,pdfium_read
    fmt=detect(raw)
    cells={};spans=[]
    locator=lambda where,text:{'locator':where,'text':text}
    if fmt=='sec_submission':
        end=raw.find(b'</SEC-HEADER>')
        header=raw[:max(0,end)].decode('ascii','replace')
        for k,key in [('form','CONFORMED SUBMISSION TYPE'),('cik','CENTRAL INDEX KEY'),('name','COMPANY CONFORMED NAME'),('sic','STANDARD INDUSTRIAL CLASSIFICATION'),('filed_on','FILED AS OF DATE'),('accession','ACCESSION NUMBER')]:
            if m:=re.search(r'(?m)^\s*'+re.escape(key)+r':[ \t]*([^\r\n]+)',header):
                cells[k]=locator({'type':'sec_header','key':key},m[1].strip())
        for m in re.finditer(rb'<DOCUMENT>(.*?)</DOCUMENT>',raw,re.S):
            b=m[1]
            fm=re.search(rb'<TYPE>\s*([^\n\r<]+)',b)
            if not fm:continue
            f=fm[1].decode('ascii','replace').strip()
            if f not in {cells.get('form',{}).get('text'),'EX-99.1','EX-99'}:continue
            tx=re.search(rb'<TEXT>(.*?)</TEXT>',b,re.S)
            if not tx:continue
            from lxml import html
            try:text=' '.join(html.fromstring(tx[1]).text_content().split())
            except (ValueError,TypeError):continue
            if len(text)>=25:spans.append(locator({'type':'sec_document_bytes','start':m.start(),'end':m.end(),
                'form':f,'normalized_start':0,'normalized_end':min(12500,len(text))},text[:12500]))
            if len(spans)>=3:break
    elif fmt=='pdf':
        _,p=pdfium_read(raw,5)
        for text,kind,coord in p:
            if len(text)>20:spans.append(locator({'type':kind,**coord,'normalized_start':0,'normalized_end':min(8000,len(text))},text[:8000]))
    elif fmt=='html':
        from metadata_profile_native import read
        f,p=read(fmt,raw,{'allow_body_text':True})
        if 'title' in f:cells['title']=locator({'type':f['title'][1],**f['title'][2]},f['title'][0])
        for t,k,d in p:
            if len(t)>20:spans.append(locator({'type':k,**d,'normalized_start':0,'normalized_end':min(10000,len(t))},t[:10000]))
    elif fmt=='json':
        data=json.loads(raw)
        if r:=find_bound_json(data,o,cat):
            d,path=r
            stack=[(d,path,0)]
            while stack and len(cells)<175:
                v,pp,l=stack.pop()
                if l>3 or not isinstance(v,dict):continue
                for k,x in v.items():
                    at=pp+'/'+str(k).replace('~','~0').replace('/','~1')
                    if isinstance(x,dict):
                        stack.append((x,at,l+1));continue
                    if isinstance(x,(str,int,float)) and not isinstance(x,bool):
                        key=str(k).casefold()
                        cells.setdefault(key,locator({'type':'json_pointer','pointer':at},str(x)[:5000]))
        elif cat=='066':
            ctx=((o.get('payload') or {}).get('data') or {})
            key=ctx.get('series_id');native=data.get('observations') if isinstance(data,dict) else None
            for i,r in enumerate(native or []):
                k=ctx.get('observation_date') or ctx.get('date')
                if isinstance(r,dict) and k and r.get('date')==k:
                    cells['date']=locator({'type':'json_pointer','pointer':f'/observations/{i}/date'},str(k))
                    if key:cells['series hint']=str(key)
                    break
    elif fmt=='xml' and cat=='042':
        from lxml import etree
        rt=etree.fromstring(raw,parser=etree.XMLParser(resolve_entities=False,no_network=True,load_dtd=False))
        tree=rt.getroottree()
        nodes=rt.xpath('//*[local-name()="NoticeTypeCode" or local-name()="FormTypeCode" or local-name()="Title" or local-name()="PartyName" or local-name()="Winner" or local-name()="BusinessTypeCode"]')
        for n in nodes[:45]:
            t=' '.join(n.itertext()).strip()
            if t:cells.setdefault(etree.QName(n).localname.casefold(),locator({'type':'xml_path','path':tree.getelementpath(n)},' '.join(t.split())[:3000]))
        code=etree.QName(rt).localname
        cells['xml document type']=locator({'type':'xml_path','path':'/'},code)
        # eForms authoring formats vary. Unless party IDs bind, leave tender
        # parties unresolved rather than interpreting supplier names by position.
    cells={k:v for k,v in cells.items() if isinstance(v,dict) and v.get('text')}
    return {'format':fmt,'cells':cells,'spans':spans[:7]}

def admit_one(arg):
    r,paths,root=arg
    e=r['entry'];o=r['observation'];cat=e['id']
    try:
        d=run_record(e,o,r['receipt'],root,paths,{},parser_seconds=23,pdf_pages=5,table_pages=1,
                     fast_pdf=True,use_exact_committed_url=True)
    except (Exception,) as ex:
        return {'row':r,'status':'failed','reason':type(ex).__name__}
    keep={k:v for k,v in d.items() if k not in {'record_output','checked'}}
    if d.get('status')!='processed_partial' or not all((d.get('checked') or {}).values()):
        return {'row':r,'status':d.get('status') or 'failed','reason':d.get('reason'),'runner':keep}
    out0=d['record_output']
    h=out0['artifacts'][0]['sha256']
    a=next((u for u in r['candidate_refs'] if hash_art(u)==h),None)
    if not a or h not in paths:return {'row':r,'status':'failed','reason':'admitted_original_not_bound'}
    raw=paths[h].read_bytes()
    try:extras=raw_view(raw,o,cat)
    except Exception as ex:extras={'format':out0.get('parser_id'),'cells':{},'spans':[],'gap':type(ex).__name__}
    if out0.get('isic_scope') in {'object','actor'} and not out0.get('isic_assignment_evidence'):
        return {'row':r,'status':'failed','reason':'missing_classification_evidence'}
    active={k:out0.get(k) for k in ('observation_version_id','coverage_flags','isic_section','isic_division','isic_scope',
             'isic_assignment_basis','isic_assignment_evidence','entity_mentions','entity_links','provider_identifiers',
             'field_records','evidence','available_at','metadata_profile_id','parser_id','artifacts')}
    return {'row':r,'status':'admitted','original':a,'runner':active,'raw':extras}

def allocate(rows,amount):
    """Weighted source selection followed by chronological, source-stratified splits."""
    by=defaultdict(list)
    for r in rows:by[r['row']['entry']['id']].append(r)
    for cat in by:by[cat].sort(key=lambda r:fingerprint('sample',r['row']['observation']['observation_id']))
    selected=defaultdict(list);total=0
    while total<amount:
        progress=False
        for cat in sorted(by,key=lambda x:(x not in FOCAL,x)):
            for _ in range(3 if cat in FOCAL else 1):
                if len(selected[cat])<len(by[cat]) and total<amount:
                    selected[cat].append(by[cat][len(selected[cat])]);total+=1;progress=True
        if not progress:break
    rem={c:sorted(v,key=lambda x:(x['row']['frame_time'],fingerprint(x['row']['observation']['observation_id']))) for c,v in selected.items()}
    folds=[]
    for n in (300,300,300,100):
        avail=sum(map(len,rem.values()));target=min(n,avail)
        quotas={c:len(v)*target//avail if avail else 0 for c,v in rem.items()}
        seats=target-sum(quotas.values())
        for c in sorted(rem,key=lambda c:(-(len(rem[c])*target%avail) if avail else 0,c))[:seats]:quotas[c]+=1
        rows=[]
        for c in rem:
            v=rem[c];k=quotas[c];rows+=v[:k];rem[c]=v[k:]
        folds.append(sorted(rows,key=lambda x:(x['row']['frame_time'],x['row']['observation']['observation_id'])))
    return folds

def allocate_expanded(rows,root):
    """Larger dev rounds. Reserve the later untouched suffix of each source."""
    earlier=root.parent/'non-news-calibration-1000-2026-12-10'
    used=set();used_groups=set()
    for stage in ('round1','round2','round3'):
        p=earlier/(stage+'-scored.jsonl.gz')
        if p.exists():
            for r in read_rows(p):
                used.add(r['observation_id']);used_groups.add(r['known_event_group'])
    by=defaultdict(list);chosen=defaultdict(list)
    for r in rows:by[r['row']['entry']['id']].append(r)
    want=min(3000,len(rows))
    for v in by.values():v.sort(key=lambda r:fingerprint('expanded-sample',r['row']['observation']['observation_id']))
    for total in range(want):
        # First coverage, then balance across the available long tail.
        pick=min((k for k,v in by.items() if len(chosen[k])<len(v)),key=lambda k:(len(chosen[k]),0 if k in FOCAL else 1,k))
        chosen[pick].append(by[pick][len(chosen[pick])])
    for v in chosen.values():v.sort(key=lambda x:(x['row']['frame_time'],x['row']['observation']['observation_id']))
    hold=[];hc=Counter()
    target=min(300,max(100,want//10))
    while len(hold)<target:
        sources=[k for k,v in chosen.items() if v and (v[-1]['row']['observation']['observation_id'] not in used)
                 and v[-1]['known_event_group'] not in used_groups]
        if not sources:break
        # At least one per usable source where possible before taking a second.
        best=min(sources,key=lambda k:(hc[k],-len(chosen[k]),k))
        hold.append(chosen[best].pop());hc[best]+=1
    leftover=sum(map(len,chosen.values()))
    dev=[]
    for i in range(3):
        target=leftover//(3-i)
        quotas={k:len(v)*target//leftover if leftover else 0 for k,v in chosen.items()}
        seats=target-sum(quotas.values())
        for k in sorted(chosen,key=lambda k:(-(len(chosen[k])*target%leftover) if leftover else 0,k))[:seats]:
            quotas[k]+=1
        stage=[]
        for k,v in list(chosen.items()):
            stage+=v[:quotas[k]];chosen[k]=v[quotas[k]:]
        dev.append(stage);leftover-=len(stage)
    folds=dev+[hold]
    for f in folds:f.sort(key=lambda x:(x['row']['frame_time'],x['row']['observation']['observation_id']))
    if {x['row']['observation']['observation_id'] for x in hold}&used or {x['known_event_group'] for x in hold}&used_groups:
        raise ValueError('verification overlaps the earlier pilot')
    return folds,{'earlier_pilot_scored_observation_count':len(used),'earlier_pilot_scored_event_groups':len(used_groups),
                  'holdout_prior_scored_overlap':0,'holdout_explicit_event_group_overlap':0}

def admit(root):
    states=[]
    bypath={h:Path(p) for h,p in json.loads((root/'preexisting-originals.json').read_text()).items() if Path(p).is_file()}
    bypath.update({p.name:p for p in (root/'originals').iterdir() if p.is_file() and HEX.fullmatch(p.name)})
    rows=list(read_rows(root/'frame.jsonl.gz'))
    eligible=[];checks=[];skips=[]
    groups=set();errors=Counter()
    quick=[(r,{hash_art(a):bypath[hash_art(a)] for a in r['candidate_refs'] if hash_art(a) in bypath},root) for r in rows]
    with ProcessPoolExecutor(max_workers=2) as ex:
        for i,x in enumerate(ex.map(admit_one,quick,chunksize=3),1):
            r=x['row'];o=r['observation'];cat=r['entry']['id']
            checks.append({'catalog_id':cat,'source_key':o['source_key'],'observation_id':o['observation_id'],
                'provider_record_id':o['source_record_id'],'status':x['status'],'reason':x.get('reason')})
            if x['status']=='admitted':
                event=root_event(x)
                if event not in groups:
                    groups.add(event);x['known_event_group']=event;eligible.append(x)
                else:checks[-1].update(status='cohort_duplicate',reason='same_explicit_event_group')
            elif isinstance(x.get('runner',{}).get('original_review'),dict):
                skips.append(x['runner']['original_review'])
            if i%100==0:print(json.dumps({'originals_checked':i,'admitted_distinct_so_far':len(eligible)}),flush=True)
    expanded=(root/'expanded-sources.json').exists()
    if expanded:folds,prior_protection=allocate_expanded(eligible,root)
    else:folds,prior_protection=allocate(eligible,1000),{}
    ids=[x['row']['observation']['observation_id'] for rows in folds for x in rows]
    if len(ids)!=len(set(ids)):raise ValueError('cohort identity overlap')
    n=len(ids)
    cs=[]
    for stage,rs in zip(('round1','round2','round3','verify'),folds):
        path=root/(stage+'-sealed.jsonl.gz');write_rows(path,rs);os.chmod(path,0o600)
        cs.append({'stage':stage,'count':len(rs),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                   'sources':dict(Counter(r['row']['observation']['source_key'] for r in rs)),
                   'observations_sha256':fingerprint(*[x['row']['observation']['observation_id'] for x in rs])})
    out(root/'cohort-manifest.json',{'worker':WORKER,'fixed_folds':cs,'count':n,'split':'chronological_within_source_and_known_event_groups_disjoint',
      'news_excluded':True,'seed':SALT,'version':VERSION,'source_count':len({r['row']['observation']['source_key'] for f in folds for r in f}),
      'metadata_profile_count':len({r['row']['entry']['profile'] for f in folds for r in f}),**prior_protection})
    out(root/'admission-summary.json',{'frame_records':len(rows),'eligible_distinct':len(eligible),'selected':n,
        'statuses':dict(Counter(x['status'] for x in checks)),'reasons':dict(Counter(x.get('reason') or '' for x in checks if x['status']!='admitted')),
        'preselection_verified_artifacts':sum(p.is_file() for p in bypath.values())})
    csv_out(root/'original-admission.csv',checks,'catalog_id source_key observation_id provider_record_id status reason'.split())
    write_rows(root/'owner-review.jsonl',skips)
    print((root/'cohort-manifest.json').read_text(),flush=True)
    if n<950:raise ValueError('insufficient eligible originals for a roughly 1000-record full split')

def root_event(x):
    r=x['row'];cs=x['raw']['cells']
    cat=r['entry']['id']
    def txt(*ks):return next((cs[k]['text'] for k in ks if k in cs),None)
    if cat in {'043','062'}:
        if ref:=txt('solicitationnumber','solicitation_number'):
            if re.fullmatch(r'[\w-]{5,45}',ref) and ref.casefold() not in {'none','unknown'}:
                return fingerprint('solicitation',ref.casefold())
    return r['split_group']

 
def textnorm(s):
    import unicodedata
    return ' '.join(unicodedata.normalize('NFKC',str(s or '')).split()).casefold()
def entity_key(s):return re.sub(r'[\W_]','',textnorm(s))
def valid_name(s):
    return (isinstance(s,str) and len(s.strip())>=3 and len(s)<=180
        and not s.lower().strip() in {'unidentified','individual','not reported','none','various','unknown','n/a','redacted','non-disclosed','new','combination'}
        and any(c.isalpha() for c in s) and '<' not in s and not s.startswith(('http://','https://')))
def get(c,*names):
    return next((c[n] for n in names if n in c and isinstance(c[n],dict) and c[n].get('text')),None)
def sec_purpose(s):
    s=re.sub(r'/A$','',str(s or '').strip().upper())
    if re.match(r'^(?:10-[KQ](?:SB)?|20-F|40-F|N-CSR|N-CSRS)',s):return 'file_periodic_report'
    if re.match(r'^(?:8-K|6-K)',s):return 'file_current_disclosure'
    if re.match(r'^(?:[345]$|144$|(?:SC |SCHEDULE )?13[DG]|13F)',s):return 'disclose_ownership_or_trading'
    if re.match(r'^(?:[SF]-[1348]|424B|FWP|POS |D$|C$)',s):return 'offer_or_register_securities'
    if re.match(r'^(?:DEF|PRE|DEFA|DEFM|PREC).*14',s):return 'solicit_proxy_or_vote'
    if re.match(r'^(?:NT 10-[KQ])',s):return 'notify_filing_delay'
    return 'file_other_regulatory_disclosure' if s else None

FAMILY_PURPOSE={'005':'file_regulatory_disclosure','007':'announce_issuer_information','042':'publish_procurement_notice',
 '043':'report_award','062':'publish_procurement_notice','048':'publish_government_notice','045':'publish_technical_guidance',
 '058':'publish_registry_record','151':'report_award','006':'publish_measurement','100':'publish_registry_record',
 '066':'publish_measurement','067':'publish_measurement','040':'publish_patent_record','074':'publish_patent_event',
 '147':'publish_research_record','D05':'publish_technical_guidance'}
META_NATIVE={'Required disclosure':1}
NOTICE_RULES=[
 ('announce_personnel_change',r'\b(?:appointment|re-designation|resignation|retirement|cessation|change)\s+(?:of|in)\s+(?:(?:an?|the|independent|executive|non.executive|chief|company)\s+){0,5}(?:director|chairman|officer|secretar|management|auditor)|董事(?:委任|辭任|變更)|委任(?:獨立)?非執行董事'),
 ('publish_financial_results',r'\b(?:annual|interim|quarterly|financial) results(?: announcement)?\b|\b(?:announcement of results|annual report|interim report)\b|全年業績|中期業績|年報'),
 ('announce_securities_transaction',r'\b(?:repurchase|buy.back) of shares\b|\b(?:issues? of shares|placing of new shares|share buy.back|issue of securities|exercise of options)\b|股份購回'),
 ('announce_distribution',r'\b(?:declare|announcement of|payment of|distribution of)\s+(?:(?:an?|the|interim|final|cash|special)\s+){0,4}dividend\b|末期股息|中期股息'),
 ('announce_shareholder_meeting',r'\b(?:notice|results|poll results) of (?:(?:the|an) )?(?:annual|extraordinary|special) general meeting\b|股東(?:週年|特別)大會'),
 ('announce_corporate_transaction',r'\b(?:disclos(?:e)?able transaction|connected transaction|major transaction|acquisition agreement|disposal agreement)\b|關連交易')]
NOTICE_RULES=[(x,re.compile(y,re.I)) for x,y in NOTICE_RULES]
def sam_purpose(s):
    s=textnorm(s)
    if any(a in s for a in ('award notice','contract award','notice of award')):return 'report_award'
    if any(a in s for a in ('sources sought','request for information','market research')):return 'seek_market_information'
    if any(a in s for a in ('pre-solicitation','presolicitation','prior information')):return 'announce_future_procurement'
    if any(a in s for a in ('solicitation','request for proposal','request for quote','invitation for bid','tender')):return 'solicit_offers'
    if s in {'special notice','specialnotice'}:return 'publish_procurement_notice'
    return None
def fed_purpose(s):
    s=textnorm(s)
    return {'rule':'publish_final_rule','proposed rule':'propose_rule','notice':'publish_government_notice',
            'presidential document':'publish_executive_document'}.get(s)
def hk_gold(s):
    n=textnorm(s)
    rules=[
     ('announce_personnel_change',r'change in directors|change of directors|appointment of director|resignation of director|change of company secretary|change of auditors'),
     ('publish_financial_results',r'final results|interim results|quarterly results|annual report|interim report'),
     ('announce_securities_transaction',r'next day disclosure return|share buyback|share repurchase|new issue of securities'),
     ('announce_distribution',r'dividend or distribution|dividend announcement|declaration of dividend'),
     ('announce_shareholder_meeting',r'notice of annual general meeting|results of annual general meeting|notice of extraordinary general meeting|poll results'),
     ('announce_corporate_transaction',r'discloseable transaction|disclosable transaction|connected transaction|major transaction')]
    matches={code for code,p in rules if re.search(p,n,re.I)}
    return next(iter(matches)) if len(matches)==1 else None

# Deliberately narrow section mappings. Broad or one-to-many bridges abstain.
NAICS={'11':'A','21':'B','23':'F','31':'C','32':'C','33':'C','42':'G','44':'G','45':'G','48':'H','49':'H',
       '52':'L','54':'N','61':'Q','62':'R','71':'S','72':'I','92':'P','722':'I','517':'K','511':'J'}
US_SIC={'2000':'C','2011':'C','2020':'C','2080':'C','2834':'C','3571':'C','3674':'C','3711':'C',
        '4011':'H','4210':'H','4512':'H','4812':'K','4813':'K','4911':'D','4941':'E',
        '5000':'G','5411':'G','5812':'I','6021':'L','6022':'L','6200':'L','6211':'L','6311':'L',
        '6510':'M','7011':'I','7361':'O','7372':'J','7373':'K','8011':'R','8062':'R','8200':'Q','8731':'N'}
IND_RULES=[
 ('C',r'\b(?:manufactur\w*|assembl\w*|produc\w*)\b.{0,60}\b(?:semiconductors?|vehicles?|equipment|steel|pharmaceuticals?|food products?|machinery|packag\w+)\b'),
 ('D',r'\b(?:generat\w* (?:electricity|power)|electricity generation|electricity transmission|electric power distribution)\b'),
 ('E',r'\b(?:wastewater treatment|operation of water treatment|solid waste collection)\b'),
 ('F',r'\b(?:construct\w*|renovat\w*|rebuild\w*)\b.{0,65}\b(?:buildings?|highways?|bridges?|facility|roof|roads?|hospital|laboratory)\b'),
 ('G',r'\b(?:retail chain|wholesale distribution|operat\w* (?:retail stores|supermarkets))\b'),
 ('H',r'\b(?:freight transportation|operat\w* (?:container terminals?|airlines)|passenger air transport)\b'),
 ('I',r'\b(?:food service operation|catering services|operat\w* (?:restaurants|hotels))\b'),
 ('K',r'\b(?:software development services|computer programming services|cloud computing services|telecommunications services)\b'),
 ('L',r'\b(?:commercial banking|provides (?:consumer|commercial) loans|underwriting (?:insurance|mortgages)|insurance and reinsurance)\b'),
 ('M',r'\b(?:real estate investment trust|operat\w* rental properties|property leasing business)\b'),
 ('N',r'\b(?:scientific research services|engineering consulting services|testing laboratory services|management consulting services)\b'),
 ('O',r'\b(?:security guard services|janitorial services|temporary staffing services)\b'),
 ('Q',r'\b(?:classroom instruction|provid\w* vocational training|operat\w* schools)\b'),
 ('R',r'\b(?:operat\w* hospitals|provid\w* outpatient care|clinical care services|hospital services)\b')]
IND_RULES=[(c,re.compile(p,re.I)) for c,p in IND_RULES]
PEER_NATIVE_IDS={
 '002':('code','symbol'),'015':('nctid','nct_id','trial_id'),'016':('eudractnumber','ctisnumber','trialid'),
 '017':('application_number','event_id','recall_number'),'018':('application_number','applicationnumber'),
 '022':('submissionid','submissionnumber','controlnumber'),'023':('registrationnumber','registrationid','trialid','regno'),
 '029':('documentid','lcdid','ncdid','id'),'030':('documentid','lcdid','ncdid','id'),
 '032':('actionid','recordid','fei'),'033':('refusalid','recordid','fei'),'034':('inspectionid','inspectionsid','fei'),
 '036':('recall_number','recallnumber','recallid'),'038':('appl_id','applid','project_num','projectnum'),
 '039':('publication_number','publicationnumber','patentnumber'),'041':('recordid','reel_frame','reelframe'),
 '047':('recallid','recallnumber','recall_number'),'058':('id',),'072':('document_symbol','documentsymbol'),
 '073':('id','notificationid'),'077':('id',),'156':('id','modelid','datasetid')}
PEER_NAMES={
 '002':(('registered_entity','organization',('name','general.name')),),
 '015':(('sponsor','organization',('leadsponsor.name','sponsorname','leadsponsorname')),),
 '016':(('sponsor','organization',('sponsorname','sponsor.name','primarysponsor')),),
 '018':(('applicant','organization',('sponsor_name','sponsorname','applicantname')),),
 '019':(('applicant','organization',('marketingauthorisationholder','mah.name','authorisationholder')),),
 '022':(('applicant','organization',('manufacturer_name','manufacturername','companyname')),),
 '023':(('sponsor','organization',('primarysponsor','sponsorname','sponsor.name')),),
 '032':(('regulated_organization','organization',('firmname','legalname','companyname')),),
 '033':(('regulated_organization','organization',('firmname','legalname','manufacturername')),),
 '034':(('inspected_organization','organization',('firmname','legalname','companyname')),),
 '036':(('recalling_organization','organization',('recalling_firm','recallingfirm')),),
 '038':(('recipient','organization',('organization.org_name','org_name','organizationname')),),
 '039':(('inventor','person',('inventor_harmonized.name','inventorname')),),
 '041':(('assignor','organization',('assignorname','assignor.name')) ,('assignee','organization',('assigneename','assignee.name'))),
 '047':(('manufacturer','organization',('manufacturers.name','manufacturername')),),
 '058':(('registered_entity','organization',('names.display_name','names.label')),),
 '072':(('notifier','organization',('notifyingmember','notifyingmember.name')),),
 '073':(('notifier','organization',('notifying_member','notifyingmember.name')),)}

def broaden_native_cells(x,root,cachepaths):
    cat=x['row']['entry']['id'];orig=x['row']['observation'];cellmap=x['raw']['cells']
    if cat not in PEER_NATIVE_IDS or x['raw']['format']!='json':return
    h=hash_art(x['original']);src=root/'originals'/h
    if not src.is_file() and h in cachepaths:src=Path(cachepaths[h])
    if not src.is_file():return
    raw=src.read_bytes()
    if sha(raw)!=h:raise ValueError('resolved original changed between admission and tagging')
    data=json.loads(raw)
    idnames={entity_key(k) for k in PEER_NATIVE_IDS[cat]}
    _,d=committed_context(x)
    pid=str(orig['source_record_id']).strip()
    ids={pid}
    for k in PEER_NATIVE_IDS[cat]:
        if isinstance(d.get(k),(str,int)) and len(str(d[k]))>=3:ids.add(str(d[k]).strip())
    # EODHD snapshot IDs encode venue separately. Bind ticker only when both
    # the row and the committed context agree on that binding.
    eod=pid.rsplit('.',1) if cat=='002' and '.' in pid else None
    stack=[(data,[],0)]; matches=[];n=0
    while stack and n<25000:
        curr,path,dep=stack.pop();n+=1
        if dep>12:continue
        if isinstance(curr,dict):
            for k,v in curr.items():
                if isinstance(v,(str,int)) and entity_key(k) in idnames and (str(v).strip() in ids or
                     eod and entity_key(k)=='code' and eod[0]==v and str(curr.get('Exchange') or '').upper()==eod[1].upper()):
                    matches.append((curr,path,k,v))
                    break
            stack.extend((v,path+[k],dep+1) for k,v in curr.items() if isinstance(v,(dict,list)))
        elif isinstance(curr,list):
            stack.extend((v,path+[i],dep+1) for i,v in enumerate(curr) if isinstance(v,(dict,list)))
    if len(matches)!=1:return
    c,path,key,val=matches[0]
    def resolve_at(data,keys):
        for k in keys:data=data[k]
        return data
    def ptr(l):return ''.join('/'+str(i).replace('~','~0').replace('/','~1') for i in l)
    def store(k,p,v):
        if isinstance(v,(str,int)) and str(v).strip():
            cellmap.setdefault(k,{'locator':{'type':'json_pointer','pointer':ptr(p)},'text':str(v)[:260]})
    store('expanded_native_identifier',path+[key],val)
    if cat=='015' and path and str(path[-1]).casefold()=='identificationmodule':
        parent=resolve_at(data,path[:-1])
        if 'sponsorCollaboratorsModule' in parent:
            sp=parent['sponsorCollaboratorsModule'].get('leadSponsor') or {}
            if isinstance(sp,dict):store('leadsponsor.name',path[:-1]+['sponsorCollaboratorsModule','leadSponsor','name'],sp.get('name'))
    for k,v in c.items():
        if isinstance(v,(str,int)):store(str(k).casefold(),path+[k],v)
    permitted_nested={'organization','organization.org_name','sponsor','leadSponsor','manufacturers','names','inventor_harmonized','assignor','assignee','mah','General'}
    for k,v in c.items():
        if k.casefold() not in {y.casefold() for y in permitted_nested}:continue
        arr=v if isinstance(v,list) else [v]
        # Choose a display name only from an explicit display-name tag. For
        # repeat participant roles retain the first native row as one mention.
        for j,it in enumerate(arr[:15]):
            if not isinstance(it,dict):continue
            if k=='names' and 'ror_display' not in (it.get('types') or []):continue
            for u,t in it.items():
                if entity_key(u) in {'name','orgname','displayname','label'}:
                    store(str(k).casefold()+'.'+str(u).casefold(),path+[k]+([j] if isinstance(v,list) else [])+[u],t)
            if k=='names':break

def native_naics(s):
    m=re.search(r'\b(\d{2,6})\b',str(s or ''))
    if m:
        code=m[1]
        return NAICS.get(code[:3]) or NAICS.get(code[:2])
def evidence(row,anchor):
    x={'original_sha256':hash_art(row['original']),'uri':row['original']['s3_uri'],**anchor}
    x['evidence_id']=fingerprint('evidence',x)
    return x
def proposal(row,v,a,method,scope=None):
    if not a:return None
    return {'value':v,'method':method,'scope':scope,'evidence':evidence(row,a),
      'state':'source_reported' if method.startswith('native') else 'model_candidate' if 'cue' in method else 'deterministically_derived'}

def committed_context(x):
    p=x['row']['observation'].get('payload') or {}
    d=p.get('data') or {};return p,d if isinstance(d,dict) else {}
def value_of(x,*ks):
    if not isinstance(x,dict):return None
    canon={entity_key(k):v for k,v in x.items() if isinstance(v,(str,int,float))}
    return next((canon[entity_key(k)] for k in ks if entity_key(k) in canon and canon[entity_key(k)] not in ('',None)),None)

def references(x):
    """Independent representations of native controls, not human semantic gold."""
    cat=x['row']['entry']['id'];p,d=committed_context(x);purpose=None;subjects=[]
    sector=None
    if cat=='005':
        purpose=sec_purpose(p.get('form'))
        for row in p.get('issuer_rows') or []:
            s=row.get('company_name')
            if valid_name(s):subjects.append( ('organization','registrant',entity_key(s)) )
    elif cat=='007':
        purpose=hk_gold(' '.join(str(d.get(k) or '') for k in ('LONG_TEXT','SHORT_TEXT')))
        # The archive indexes the quoted exchange issuer, which can be an alias.
    elif cat=='062':
        purpose=sam_purpose(value_of(d,'type','opportunityType','noticeType'))
        agency=value_of(d,'fullParentPathName','department','fullParentPathCode')
        if valid_name(agency):subjects.append(('organization','buyer',entity_key(agency)))
        sector=native_naics(value_of(d,'naicsCode','naics'))
    elif cat=='043':
        if value_of(d,'Award ID','generated_internal_id','award_id'):
            purpose='report_award'
        for role,ks in [('recipient',('Recipient Name','recipient_name')),('awarding_agency',('Awarding Agency','awarding_agency_name'))]:
            n=value_of(d,*ks)
            if valid_name(n):subjects.append(('organization',role,entity_key(n)))
        sector=native_naics(value_of(d,'NAICS Code','naics_code','naics'))
    elif cat=='048':
        purpose=fed_purpose(value_of(d,'type','document_type'))
    elif cat=='151':
        # The committed NSF envelope is often a native row, not payload.data.
        if value_of(d,'id','award_id'):purpose='report_award'
        n=value_of(d,'awardeeName')
        if valid_name(n):subjects.append(('organization','recipient',entity_key(n)))
    elif cat=='100':
        n=value_of(d,'公司名稱')
        if valid_name(n):subjects.append(('organization','registered_entity',entity_key(n)))
    if cat in PEER_NAMES:
        for role,typ,keys in PEER_NAMES[cat]:
            k0=[k for k in keys if '.' not in k]
            n=value_of(d,*k0)
            if not n and cat=='038':
                obj=d.get('organization') or {}
                n=value_of(obj,'org_name')
            if valid_name(n):subjects.append((typ,role,entity_key(n)))
    return {'purpose':purpose,'entity_controls':sorted(set(subjects)),'isic_mapping_control':sector}

def extract_candidates(x):
    c=x['raw']['cells'];cat=x['row']['entry']['id'];p,d=committed_context(x)
    span=x['raw']['spans']
    fallback=x['runner'].get('isic_section')
    primary0=None;purpose=None;names=[];checked=set()
    keytxt=lambda *keys:(get(c,*keys) or {}).get('text')
    def person(keys,role,type_='organization',idkeys=(),namespace=None):
        item=get(c,*keys)
        if not item or not valid_name(item['text']):return
        native=get(c,*idkeys)
        if namespace=='cik' and (not native or not re.fullmatch(r'\d{1,10}',native['text'])):native=None
        if namespace=='us_uei' and (not native or not re.fullmatch(r'[A-Z0-9]{12}',native['text'])):native=None
        if namespace=='ror' and (not native or not re.fullmatch(r'https://ror\.org/[0-9a-z]{9}',native['text'])):native=None
        if not native:namespace=None
        if (type_,role,entity_key(item['text'])) in checked:return
        checked.add((type_,role,entity_key(item['text'])))
        names.append({'name':item['text'],'entity_type':type_,'role':role,
                      'entity_subtype':'person' if type_=='person' else 'agency' if role in {'buyer','awarding_agency','regulator'} else 'organization',
                      'proposed_namespace':namespace,'proposed_native_id':native['text'] if native and namespace else None,
                      'occurrence_method':'native_field','evidence':evidence(x,item),
                      'identity_evidence':evidence(x,native) if native and namespace else None})
    if cat=='005':
        if (f:=get(c,'form')) and (purpose0:=sec_purpose(f['text'])):
            purpose=proposal(x,purpose0,f,'native_sec_submission_type','publication')
        person(('name',),'registrant',idkeys=('cik',),namespace='cik')
        sic=get(c,'sic')
        if sic and (m:=re.search(r'\[(\d{4})\]',sic['text'])) and m[1] in US_SIC:
            primary0=proposal(x,US_SIC[m[1]],sic,'native_us_sic_crosswalk_subset','actor')
    if cat=='007':
        h=[]
        for sp in span[:3]:
            t=sp['text'][:4200]
            for code,rx in NOTICE_RULES:
                if m:=rx.search(t):
                    h.append((m.start(),code,{'locator':{**sp['locator'],'normalized_start':m.start(),'normalized_end':m.end()},'text':m[0]}))
        if h:
            at,code,ev=min(h,key=lambda a:a[0])
            purpose=proposal(x,code,ev,'document_hkex_title_cue','publication')
    if cat=='042':
        e=get(c,'noticetypecode','formtypecode','xml document type')
        if e:
            s=textnorm(e['text'])
            q='report_award' if s in {'can','can-standard','can-social','result','contractawardnotice'} else 'solicit_offers' if s in {'cn-standard','cn-social','competition','contractnotice'} else None
            if q:purpose=proposal(x,q,e,'native_ted_notice_type','publication')
    if cat=='043':
        person(('recipient name','recipient_name'),'recipient',idkeys=('recipient uei','recipient_uei','uei'),namespace='us_uei')
        person(('awarding agency','awarding_agency_name'),'awarding_agency',idkeys=('awarding_agency_id',),namespace='usa_spending_agency')
        person(('funding agency','funding_agency_name'),'funding_agency')
        if a:=get(c,'award id','award_id','generated_internal_id'):
            purpose=proposal(x,'report_award',a,'native_usa_spending_award_id','publication')
    if cat=='062':
        person(('fullparentpathname','department','organizationname'),'buyer',idkeys=('fullparentpathcode',),namespace='sam_org_path')
        n=get(c,'type','noticetype','opportunitytype')
        if n and (q:=sam_purpose(n['text'])):purpose=proposal(x,q,n,'native_sam_notice_type','publication')
    if cat in {'043','062'}:
        if (a:=get(c,'naics code','naicscode','naics_code','naics')) and (sect:=native_naics(a['text'])):
            primary0=proposal(x,sect,a,'native_naics_crosswalk_subset','object')
    if cat=='048':
        n=get(c,'type','document_type')
        if n and (q:=fed_purpose(n['text'])):purpose=proposal(x,q,n,'native_federal_register_document_type','publication')
        person(('agencyname','raw_name','agency_name'),'regulator')
    if cat=='058':
        person(('name','label','ror_display'),'registered_entity',idkeys=('id',),namespace='ror')
    if cat=='151':
        person(('awardeename',),'recipient',idkeys=('awardeeuei','uei'),namespace='us_uei')
        person(('pdpiname',),'principal_investigator',type_='person')
        person(('agency',),'awarding_agency',idkeys=('awardagencycode',),namespace='us_agency_code')
        if a:=get(c,'awardid','id','award_id'):
            purpose=proposal(x,'report_award',a,'native_nsf_award_identifier','publication')
    if cat=='100':person(('公司名稱',),'registered_entity',idkeys=('公司代號',),namespace='twse_issuer_code')
    if cat=='040':person(('firstinventorname','inventorname',),'inventor',type_='person')
    if cat in PEER_NATIVE_IDS and (nid:=get(c,'expanded_native_identifier')):
        family=FAMILY_PURPOSE[cat]
        if not purpose:
            purpose=proposal(x,family,nid,'native_bound_registry_record_class','publication')
        for role,typ,keys in PEER_NAMES.get(cat,()):
            person(keys,role,type_=typ,idkeys=('expanded_native_identifier',) if cat=='058' else (),
                   namespace='ror' if cat=='058' else None)
    # A second, explicitly lower-confidence object-activity method uses titles
    # of structured opportunities, not industry words in issuer boilerplate.
    primary1=None
    if cat in {'043','062','042'}:
        a=get(c,'title','description','award description','award_description')
        if a:
            hits=[(key,m) for key,rx in IND_RULES if (m:=rx.search(a['text'][:2200]))]
            sects={k for k,_ in hits}
            if len(sects)==1:
                primary1=proposal(x,next(iter(sects)),a,'document_object_activity_cue','object')
    if not purpose:
        for name in ('title','h1'):
            if a:=get(c,name):
                purpose=proposal(x,FAMILY_PURPOSE[cat],a,'document_family_default','publication');break
    return {'purpose':purpose,'isic_native':primary0,'isic_text_candidate':primary1,'names':names,
            'fallback':fallback,'runner_basis':x['runner'].get('isic_assignment_basis'),
            'available_at':x['runner'].get('available_at')}


SAFE_LOCAL_NAMESPACES={'cik','ror','us_uei','usa_spending_agency','sam_org_path','twse_issuer_code','us_agency_code'}
FOLD_ORDER=('round1','round2','round3','verify')
SOURCES_MAJOR={'005','007','042','043','062'}

def guarded_extra_entities(x,include_doc):
    c=x['raw']['cells'];cat=x['row']['entry']['id'];results=[]
    if not include_doc or cat!='007':return results
    _,d=committed_context(x)
    quoted=str(d.get('STOCK_NAME') or '').strip()
    if not valid_name(quoted) or len(entity_key(quoted))<4:return results
    org=re.compile(r'(?i)(?<![A-Za-z])[A-Z][A-Za-z0-9&.,()\-/ ]{4,95}\s(?:Limited|Ltd\.?|Holdings Limited|Corporation|Company Limited)\b')
    anchor=entity_key(quoted)
    for p in x['raw']['spans'][:2]:
        for m in org.finditer(p['text'][:2300]):
            s=m[0].strip()
            if re.search(r'hong kong exchanges|stock exchange of hong kong|securities and futures commission|take no responsibility',s,re.I):continue
            if anchor not in entity_key(s):continue
            ev=evidence(x,{'text':s,'locator':{**p['locator'],'normalized_start':m.start(),'normalized_end':m.end()}})
            results.append({'name':s,'entity_type':'organization','role':'issuer','entity_subtype':'company',
                  'occurrence_method':'document_cue_corrob_publisher_index','evidence':ev,'proposed_namespace':None,
                  'proposed_native_id':None,'identity_evidence':None})
            return results
    return results

def original_locator(x):
    return {'locator':{'type':'verified_whole_original','artifact_sha256':hash_art(x['original'])},
            'text':None}
def source_purpose(x):
    return proposal(x,FAMILY_PURPOSE[x['row']['entry']['id']],original_locator(x),'profile_publication_function','publication')

def source_isic(x):
    src=x['row']['entry']; existing=x['runner']
    anchor=original_locator(x)
    v=src['section']
    ev={'scope':'source','catalog_id':src['id'],'source_key':src['key'],'mapping_version':'source-isic-fallbacks@1.0.0',
       'source_registry_uri':f'data-source-overview.txt#catalog_id={src["id"]}&source_key={src["key"]}'}
    p=proposal(x,v,anchor,'source_grouping_fallback','source')
    p['source_registry_evidence']=ev
    return p

def base_entities(x):
    o=x['runner']
    refs={r['evidence_id']:r for r in o.get('evidence') or []}
    out=[]
    for r in o.get('entity_mentions') or []:
        ev=refs.get(r.get('evidence_id'))
        if not ev or not r.get('surface_text'):continue
        # Exact runner mention, not a name guess. No link/promotion based on a
        # descriptive label or because the tagging system produced it.
        out.append({'name':r['surface_text'],'entity_type':r['entity_type'],'entity_subtype':r.get('entity_subtype'),
          'role':r['role'],'occurrence_method':'existing_v11_runner','evidence':evidence(x,{'text':r['surface_text'],
            'locator':ev['locator'],'runner_evidence_id':r['evidence_id']}),
          'proposed_namespace':None,'proposed_native_id':None,'identity_evidence':None})
    return out

def registered_id(x,m,registry):
    ns=m.get('proposed_namespace');raw=m.get('proposed_native_id')
    if ns not in SAFE_LOCAL_NAMESPACES or not raw or not m.get('identity_evidence'):
        return fingerprint('mention_node',x['row']['observation']['observation_id'],m['entity_type'],m['role'],entity_key(m['name'])),'mention_only',None
    normalized=raw.zfill(10) if ns=='cik' else textnorm(raw)
    matches=registry.get(ns+':'+normalized,[])
    at=x['runner'].get('available_at')
    from metadata_profile_runner import valid_time,earlier
    date=valid_time(at)
    qualified=[]
    if date:
        for r in matches:
            known=valid_time(r.get('known_at'))
            start=valid_time(r.get('valid_from'));stop=valid_time(r.get('valid_to'))
            if known and earlier(known,date) and (not start or earlier(start,date)) and (not stop or not earlier(stop,date)):
                qualified.append(r['uuid'])
    if len(set(qualified))==1:
        return qualified[0],'exact_canonical_registry_as_of',qualified[0]
    return fingerprint('source_identifier_candidate',ns,normalized),'source_identified_candidate',None

def stage_config(root,stage):
    i=FOLD_ORDER.index(stage)
    if i==0:return {'mode':'baseline','purpose_cue_sources':[],'object_cue_sources':[],'entity_doc_sources':[],
                    'version':VERSION,'training_folds':[]}
    previous=FOLD_ORDER[i-1]
    conf=json.loads((root/(previous+'-next-config.json')).read_text())
    if conf.get('trained_for')!=stage or 'verify' in conf.get('training_folds',[]):raise ValueError('calibration config is out of sequence')
    return conf

def predict(x,alt,conf,registry):
    cat=x['row']['entry']['id'];mode=conf['mode']
    if mode=='baseline':
        purpose=source_purpose(x);isic=source_isic(x);entities=base_entities(x)
    else:
        c=alt['purpose']
        use=bool(c and (c['method'].startswith('native') or
                        c['method']=='document_hkex_title_cue' and cat in conf['purpose_cue_sources']))
        purpose=c if use else source_purpose(x)
        native=alt['isic_native']
        cue=alt['isic_text_candidate'] if cat in conf['object_cue_sources'] else None
        isic=(native if native and native.get('scope')=='object' else cue or native) or source_isic(x)
        entities=alt['names']+guarded_extra_entities(x,cat in conf['entity_doc_sources'])
        covered={r['role'] for r in entities}
        entities+= [y for y in base_entities(x) if y['role'] not in covered]
    applied=[]
    for y in entities:
        node,status,canonical=registered_id(x,y,registry)
        applied.append({**y,'node_id':node,'registry_status':status,'canonical_uuid':canonical})
    return {'purpose':purpose,'primary_isic':isic,'secondary_isic':[],'entities':applied,
            'available_at':x['runner'].get('available_at')}

def confusion_metrics(pairs):
    pairs=list(pairs);n=len(pairs)
    codes=sorted({g for g,_ in pairs})
    tp=sum(g==p for g,p in pairs)
    coverage=sum(p is not None for _,p in pairs)
    macro=[];by={}
    for v in codes:
        pos=sum(g==v for g,p in pairs);guess=sum(p==v for g,p in pairs);correct=sum(g==p==v for g,p in pairs)
        f=2*correct/(pos+guess) if pos+guess else 0
        macro.append(f);by[v]={'reference_n':pos,'predicted_n':guess,'correct':correct,'f1':round(f,4)}
    return {'n':n,'covered':coverage,'correct':tp,'accuracy':round(tp/n,4) if n else None,
            'over_reference_labels_macro_f1':round(sum(macro)/len(macro),4) if macro else None,'per_reference_class':by}

def score(records):
    pur=[]; industry=[]; etp=efp=efn=0; cases=0
    activity=Counter();by=defaultdict(Counter);matched=Counter();identity=Counter()
    for row in records:
        ref=row['reference'];pred=row['prediction'];src=row['source_key'];c=by[src]
        c['observations']+=1
        if ref['purpose']:
            pur.append((ref['purpose'],pred['purpose']['value']))
            c['purpose_controls']+=1
            c['purpose_control_correct']+=int(pur[-1][0]==pur[-1][1])
        if ref['isic_mapping_control']:
            c['industry_controls']+=1
            p=pred['primary_isic']; iv=p['value'] if p['scope']=='object' else None
            c['industry_control_correct']+=int(iv==ref['isic_mapping_control'])
            industry.append((ref['isic_mapping_control'],iv))
        p=pred['primary_isic']
        activity[p['scope']]+=1
        c['content_or_actor_isic']+=int(p['scope']!='source')
        for x in pred['entities']:identity[x['registry_status']]+=1
        if pred['entities']:c['observations_with_entity']+=1
        if ref['entity_controls']:
            cases+=1
            g={tuple(x) for x in ref['entity_controls']}
            # This is a role-specific structured-name control, not full span/type
            # F1. Additional roles absent in a sparse native index aren't false.
            roles={(t,r) for t,r,_ in g}
            h={(y['entity_type'],y['role'],entity_key(y['name'])) for y in pred['entities'] if (y['entity_type'],y['role']) in roles}
            etp+=len(g&h);efn+=len(g-h);efp+=len(h-g)
            c['entity_reference_mentions']+=len(g);c['entity_control_hits']+=len(g&h)
        matched[pred['purpose']['method']]+=1
    return {'observations':len(records),'purpose_native_control_agreement':confusion_metrics(pur),'isic_native_mapping_control_agreement':confusion_metrics(industry),
            'entity_typed_role_name_controls':{'records':cases,'tp':etp,'fp':efp,'fn':efn,
                'f1':round(2*etp/(2*etp+efp+efn),4) if 2*etp+efp+efn else None,
                'note':'Partial native role/name controls, not span gold or UUID resolution accuracy'},
            'isic_scope_distribution':dict(activity),'purpose_assignment_basis':dict(matched),
            'entity_identity_status':dict(identity),'records_with_entities':sum(bool(r['prediction']['entities']) for r in records),
            'per_source':{k:dict(v) for k,v in by.items()}}

def learn(train,next_stage):
    if any(r['stage']=='verify' for r in train):raise ValueError('holdout leakage into learning')
    p=defaultdict(list);im=defaultdict(list);entities=set()
    for r in train:
        ref,alts,cat=r['reference'],r['alternatives'],r['catalog_id']
        x=alts['purpose']
        if x and x['method']=='document_hkex_title_cue' and ref['purpose']:
            p[cat].append(x['value']==ref['purpose'])
        if (x:=alts['isic_text_candidate']) and (sector:=ref['isic_mapping_control']):
            im[cat].append(x['value']==sector)
    def eligible(d,minn,minrate):
        return [cat for cat,x in sorted(d.items()) if len(x)>=minn and sum(x)/len(x)>=minrate]
    # Prioritize precision on tentative activity and prose-derived purpose.
    # Do not add names from an issuer-title heuristic to the canonical graph.
    return {'mode':'calibrated','training_folds':sorted({r['stage'] for r in train}),'trained_for':next_stage,
      'purpose_cue_sources':eligible(p,6,.80),'object_cue_sources':eligible(im,8,.85),
      'entity_doc_sources':sorted(entities),'version':VERSION,
      'calibration_support':{'purpose':{c:{'hits':sum(x),'support':len(x)} for c,x in p.items()},
                             'activity':{c:{'hits':sum(x),'support':len(x)} for c,x in im.items()}}}

def evidence_valid(x,r):
    wanted=hash_art(x['original'])
    p=r['prediction']
    evs=[p['purpose']['evidence'],p['primary_isic']['evidence']]
    for q in p['entities']:
        evs.append(q['evidence'])
        if q.get('identity_evidence'):evs.append(q['identity_evidence'])
    return all(t['original_sha256']==wanted and t['uri']==x['original']['s3_uri'] and t['locator'] for t in evs)

def execute(root,stage):
    manifest=json.loads((root/'cohort-manifest.json').read_text())
    meta=next(x for x in manifest['fixed_folds'] if x['stage']==stage)
    path=root/(stage+'-sealed.jsonl.gz')
    if hashlib.sha256(path.read_bytes()).hexdigest()!=meta['sha256']:raise ValueError('frozen fold changed')
    conf=stage_config(root,stage)
    registry=json.loads((root/'verified-registry.json').read_text()) if (root/'verified-registry.json').exists() else {}
    records=[];baselines=[]
    expanded=(root/'expanded-sources.json').exists()
    cachepaths=json.loads((root/'preexisting-originals.json').read_text()) if expanded else {}
    for x in read_rows(path):
        if expanded:broaden_native_cells(x,root,cachepaths)
        r=x['row'];o=r['observation'];rr=x['runner']
        ref=references(x);alt=extract_candidates(x)
        pred=predict(x,alt,conf,registry)
        z=dict(observation_id=o['observation_id'],observation_version_id=rr['observation_version_id'],
           committed_job_id=r['receipt']['job_id'],raw_source_url=x['original'].get('source_url'),catalog_id=r['entry']['id'],
           source_key=o['source_key'],provider_record_id=o['source_record_id'],stage=stage,reference=ref,prediction=pred,
           alternatives=alt,frame=r['frame'],original_uri=x['original']['s3_uri'],original_sha256=hash_art(x['original']),
           frame_time=r['frame_time'],frame_time_basis=r['frame_time_basis'],known_event_group=x['known_event_group'],
           publication_profile=f'ME-{r["entry"]["profile"]:02d}@1.1.0',coverage_flags=rr['coverage_flags'],
           native_cells=x['raw']['cells'])
        if not evidence_valid(x,z):raise ValueError('candidate detached from exact raw original')
        if stage=='verify':baselines.append({**z,'prediction':predict(x,alt,{'mode':'baseline'},registry)})
        records.append(z)
    if len(records)!=meta['count']:raise ValueError('fold size changed')
    earlier=[]
    for previous in FOLD_ORDER[:FOLD_ORDER.index(stage)]:
        earlier+=list(read_rows(root/(previous+'-scored.jsonl.gz')))
    if {r['known_event_group'] for r in records}&{r['known_event_group'] for r in earlier}:
        raise ValueError('explicit event group crossed calibration boundaries')
    write_rows(root/(stage+'-scored.jsonl.gz'),records)
    metrics=score(records);metrics['config_fingerprint']=fingerprint(conf);metrics['stage']=stage
    metrics['config_used']=conf
    if stage=='verify':
        metrics['baseline_same_untouched_holdout']=score(baselines)
    else:
        nxt=FOLD_ORDER[FOLD_ORDER.index(stage)+1]
        learned=learn(earlier+records,nxt)
        out(root/(stage+'-next-config.json'),learned)
        metrics['next_config']=learned
    out(root/(stage+'-metrics.json'),metrics)
    print(json.dumps({'stage':stage,'n':len(records),'purpose_controls':metrics['purpose_native_control_agreement']['n'],
          'purpose_correct':metrics['purpose_native_control_agreement']['correct'],'scope':metrics['isic_scope_distribution'],
          'entity_controls':metrics['entity_typed_role_name_controls'],'next_config':metrics.get('next_config')},ensure_ascii=False),flush=True)
    if stage=='verify':finalize(root,earlier+records,baselines,manifest,metrics,registry)


def graph(records):
    nodes={};edges={};evs={};assertions=[]
    def node(id_,kind,label,status):
        nodes.setdefault(id_,{'node_id':id_,'node_type':kind,'label':label,'identity_status':status})
        return id_
    def add_evidence(x):
        evs.setdefault(x['evidence_id'],x);return x['evidence_id']
    def edge(row,left,pred,right,anchors,assertion_class,role=None,event=None,effective=None):
        if not anchors or left not in nodes or right not in nodes:raise ValueError('graph edge ungrounded')
        ids=sorted({add_evidence(x) for x in anchors if x})
        if not ids:raise ValueError('edge has no evidence')
        key=fingerprint('edge',row['observation_version_id'],left,pred,right,ids)
        available=row['prediction']['available_at']
        edges[key]={'edge_id':key,'from_node_id':left,'predicate':pred,'to_node_id':right,
          'observation_id':row['observation_id'],'source_key':row['source_key'],'assertion_class':assertion_class,
          'role':role,'event_node_id':event,'evidence_ids':ids,'available_at':available,
          'effective_at':effective,'point_in_time_eligible':bool(available),
          'endpoints_resolved':nodes[left]['identity_status'] in {'exact_canonical_registry_as_of','source_identified_candidate'}
              and nodes[right]['identity_status'] in {'exact_canonical_registry_as_of','source_identified_candidate'}}
    for r in records:
        pred=r['prediction'];oid=r['observation_id'];typ=r['catalog_id']
        raw=r['native_cells'];h=r['original_sha256']
        src=node(oid,'observation',r['source_key']+' / '+r['provider_record_id'],'committed_original')
        for key,p in [('publication_purpose',pred['purpose']),('primary_isic',pred['primary_isic'])]:
            e=add_evidence(p['evidence'])
            assertions.append({'assertion_id':fingerprint('tag',oid,key,p['value'],p['scope'],e),
                'observation_id':oid,'field':key,'value':p['value'],'scope':p['scope'],
                'basis':p['method'],'evidence_id':e,'record_stage':r['stage'],'available_at':pred['available_at']})
        roles=defaultdict(list)
        for m in pred['entities']:
            mid=m['node_id']
            node(mid,m['entity_type'] if m['registry_status']!='mention_only' else 'entity_mention',
                 m['name'],m['registry_status'])
            edge(r,src,'mentions',mid,[m['evidence']], 'documented_mention',m['role'])
            roles[m['role']].append(m)
        study={'015','016','023'};recall={'036','047'};grant={'151','038'}
        if typ not in {'043','062'}|study|recall|grant:continue
        purpose=pred['purpose']['value']
        if not pred['purpose']['method'].startswith('native'):continue
        if typ=='043':
            id_=get(raw,'generated_internal_id','award id','award_id')
            eidp=get(raw,'award id','award_id') or id_
        elif typ in grant:
            id_=get(raw,'id','awardid','appl_id','expanded_native_identifier')
            eidp=id_
        elif typ in study|recall:
            id_=get(raw,'expanded_native_identifier')
            eidp=id_
        else:
            id_=get(raw,'noticeid')
            eidp=id_
        if not id_ or not eidp:continue
        event_type=('registry_study_record' if typ in study else 'recall_report' if typ in recall
                    else 'grant_award_report' if typ in grant else 'award_report' if typ=='043' else 'procurement_notice')
        eid=node(fingerprint('source_event',typ,id_['text'],event_type),event_type,eidp['text'],'source_event_identifier')
        ea={'uri':r['original_uri'],'original_sha256':h,**eidp}
        ea['evidence_id']=fingerprint('evidence',ea)
        edge(r,src,'reports_'+event_type,eid,[ea,pred['purpose']['evidence']],
             'source_reported_record',event=eid)
        for role in ('awarding_agency','funding_agency','recipient','buyer','principal_investigator','sponsor','recalling_organization','manufacturer'):
            for m in roles[role]:
                edge(r,eid,'has_'+role,m['node_id'],[ea,m['evidence']],'source_reported_participant_role',role,eid)
        if typ in {'043','151'} and purpose=='report_award' and len(roles['awarding_agency'])==len(roles['recipient'])==1:
            ag=roles['awarding_agency'][0];rr=roles['recipient'][0]
            if ag['node_id']!=rr['node_id']:
                edge(r,ag['node_id'],'reports_award_to',rr['node_id'],
                  [ea,ag['evidence'],rr['evidence']],'source_reported_relationship',event=eid)
    return nodes,edges,evs,assertions

def store_ledger(root,rows,nodes,edges,evs,assertions):
    path=root/'pilot-ledger.sqlite3';temp=path.with_suffix('.sqlite3.part')
    if temp.exists():temp.unlink()
    with sqlite3.connect(temp) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript("""
            CREATE TABLE observations (id TEXT PRIMARY KEY, source TEXT, record_id TEXT, fold TEXT,
                committed_job_id TEXT, original_uri TEXT, original_sha256 TEXT, available_at TEXT);
            CREATE TABLE evidence (id TEXT PRIMARY KEY, original_sha256 TEXT, locator_json TEXT NOT NULL,
                original_uri TEXT NOT NULL, evidence_json TEXT NOT NULL);
            CREATE TABLE tag_assertions (id TEXT PRIMARY KEY, observation_id TEXT NOT NULL REFERENCES observations(id),
                field TEXT NOT NULL, value TEXT NOT NULL, scope TEXT, basis TEXT, evidence_id TEXT REFERENCES evidence(id));
            CREATE TABLE graph_nodes (id TEXT PRIMARY KEY, type TEXT, label TEXT, identity_status TEXT);
            CREATE TABLE graph_edges (id TEXT PRIMARY KEY, edge_from TEXT REFERENCES graph_nodes(id), predicate TEXT,
                edge_to TEXT REFERENCES graph_nodes(id), observation_id TEXT REFERENCES observations(id),
                assertion_class TEXT, available_at TEXT, effective_at TEXT, event_id TEXT REFERENCES graph_nodes(id));
            CREATE TABLE edge_evidence (edge_id TEXT REFERENCES graph_edges(id), evidence_id TEXT REFERENCES evidence(id),
                PRIMARY KEY(edge_id,evidence_id));
            CREATE INDEX obs_source_fold ON observations(source,fold);
            CREATE INDEX assertions_type ON tag_assertions(field,scope);
            CREATE INDEX edge_from_by_predicate ON graph_edges(edge_from,predicate);
        """)
        db.executemany('INSERT INTO observations VALUES (?,?,?,?,?,?,?,?)',
          ((r['observation_id'],r['source_key'],r['provider_record_id'],r['stage'],r['committed_job_id'],
            r['original_uri'],r['original_sha256'],r['prediction']['available_at']) for r in rows))
        db.executemany('INSERT INTO evidence VALUES (?,?,?,?,?)',
          ((i,e['original_sha256'],json.dumps(e['locator'],ensure_ascii=False),e['uri'],
            json.dumps(e,ensure_ascii=False)) for i,e in evs.items()))
        db.executemany('INSERT INTO tag_assertions VALUES (?,?,?,?,?,?,?)',
          ((r['assertion_id'],r['observation_id'],r['field'],r['value'],r['scope'],r['basis'],r['evidence_id']) for r in assertions))
        db.executemany('INSERT INTO graph_nodes VALUES (?,?,?,?)',
          ((i,x['node_type'],x['label'],x['identity_status']) for i,x in nodes.items()))
        db.executemany('INSERT INTO graph_edges VALUES (?,?,?,?,?,?,?,?,?)',
          ((i,e['from_node_id'],e['predicate'],e['to_node_id'],e['observation_id'],e['assertion_class'],
            e['available_at'],e['effective_at'],e['event_node_id']) for i,e in edges.items()))
        db.executemany('INSERT INTO edge_evidence VALUES (?,?)',
          ((i,u) for i,e in edges.items() for u in e['evidence_ids']))
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
        assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
    temp.replace(path)

def appointments_fixture():
    """No news sources. Synthetic regression, not corpus accuracy."""
    reference=[('issuer_release','example-CIK','Alex Morgan','chief_executive_officer','2026-03-10','2026-03-01','permanent'),
               ('sec_filing','example-CIK','Alex Morgan','chief_executive_officer','2026-03-10','2026-03-02','permanent'),
               ('regulator_followup','example-CIK','Alex Morgan','chief_executive_officer','2026-03-10','2026-03-03','permanent'),
               ('issuer_release','example-CIK','Alex Morgan','chief_executive_officer','2026-03-08','2026-03-07','interim')]
    events=defaultdict(list)
    for publisher,org,person,role,effective,known,term in reference:
        k=fingerprint('appointment_fixture',org,entity_key(person),role,effective,term)
        events[k].append((publisher,known))
    before=sum(any(known<'2026-03-01' for _,known in v) for v in events.values())
    middle=sum(any(known<'2026-03-07' for _,known in v) for v in events.values())
    assert len(events)==2 and sorted(map(len,events.values()))==[1,3] and before==0 and middle==1
    return {'kind':'synthetic_non_news_temporal_control','observations':len(reference),'events':len(events),
      'event_observation_sizes':sorted(map(len,events.values())),'no_prepublication_event':before==0,'duplicate_and_interim_distinguished':True}

def finalize(root,records,baselines,manifest,verify_metrics,registry):
    assert len(records)==manifest['count']==len({r['observation_id'] for r in records})
    assert not any(r['source_key'] in {'finlight','people_rss','marketaux','personnel_archive'} for r in records)
    nodes,edges,evs,assertions=graph(records)
    store_ledger(root,records,nodes,edges,evs,assertions)
    stage=defaultdict(Counter)
    event_keys=defaultdict(set)
    for e in edges.values():
        if e['predicate'].startswith('reports_') and e['event_node_id'] and e['assertion_class']=='source_reported_record':
            event_keys[e['event_node_id']].add((e['source_key'],e['observation_id']))
    positives=sum(len({s for s,o in v})>1 for v in event_keys.values())
    hold_pairs=[e for e in edges.values() if e['assertion_class']=='source_reported_relationship' and e['point_in_time_eligible']]
    for r in records:
        stage[r['stage']]['records']+=1
        if r['prediction']['available_at']:stage[r['stage']]['availability_known']+=1
    coverage={'graph_nodes':len(nodes),'graph_edges':len(edges),'evidence_records':len(evs),'tag_assertions':len(assertions),
              'graph_edges_by_type':dict(Counter(x['predicate'] for x in edges.values())),
              'source_reported_award_connections':sum(x['predicate']=='reports_award_to' for x in edges.values()),
              'point_in_time_award_connections':len(hold_pairs),
              'point_in_time_award_connections_with_resolved_endpoints':sum(bool(e['endpoints_resolved']) for e in hold_pairs),
              'verified_cross_source_event_positives':positives,
              'graph_lift_status':'not_measured_no_verified_cross_source_event_pairs' if not positives else 'insufficient_independent_cross_source_pairs_for_lift'}
    tag_csv=[];review=[]
    def columnify(r):
        p=r['prediction'];pr=p['purpose'];s=p['primary_isic']
        return {'stage':r['stage'],'source_key':r['source_key'],'catalog_id':r['catalog_id'],'publication_profile':r['publication_profile'],
         'observation_id':r['observation_id'],'provider_record_id':r['provider_record_id'],'original_uri':r['original_uri'],
         'original_sha256':r['original_sha256'],'source_url':r['raw_source_url'],'available_at':p['available_at'],
         'purpose':pr['value'],'purpose_basis':pr['method'],'purpose_excerpt':pr['evidence'].get('text'),
         'primary_isic':s['value'],'isic_scope':s['scope'],'isic_basis':s['method'],
         'isic_excerpt':s['evidence'].get('text'),'entity_count':len(p['entities']),
         'entity_names_and_roles':' | '.join(f"{a['name']} ({a['role']})" for a in p['entities']),
         'entity_statuses':' | '.join(a['registry_status'] for a in p['entities']),
         'availability_status':'known' if p['available_at'] else 'unknown','coverage_flags':' | '.join(r.get('coverage_flags') or []),
         'notes':'Source grouping, not grounded content ISIC' if s['scope']=='source' else 'Native industry crosswalk candidate, not verified economic classification'}
    for r in records:
        tag_csv.append(columnify(r))
        if r['stage']=='verify':
            ref=r['reference']
            review.append({**tag_csv[-1],'native_purpose_reference':ref['purpose'],
                           'purpose_check':'match' if ref['purpose']==tag_csv[-1]['purpose'] else 'review' if ref['purpose'] else 'no_native_control',
                           'native_isic_mapping_control':ref['isic_mapping_control'],
                           'entity_native_control_n':len(ref['entity_controls']),
                           'review_decision':''})
    csv_out(root/'observation-tags.csv',tag_csv,list(tag_csv[0]))
    csv_out(root/'review-sample.csv',review,list(review[0]))
    csv_out(root/'graph-nodes.csv',nodes.values(),'node_id node_type label identity_status'.split())
    csv_out(root/'graph-edges.csv',[{**e,'evidence_ids':' | '.join(e['evidence_ids'])} for e in edges.values()],
          'edge_id from_node_id predicate to_node_id source_key observation_id assertion_class role event_node_id evidence_ids available_at effective_at point_in_time_eligible endpoints_resolved'.split())
    write_rows(root/'tag-values-and-evidence.jsonl.gz',[{k:v for k,v in r.items() if k not in {'alternatives','native_cells'}} for r in records])
    write_rows(root/'graph-evidence.jsonl.gz',evs.values())
    bybaseline={r['observation_id']:r['prediction'] for r in baselines}
    diffs=[]
    for r in records:
        if r['stage']!='verify':continue
        p,b=r['prediction'],bybaseline[r['observation_id']]
        diffs.append({'source_key':r['source_key'],'observation_id':r['observation_id'],'baseline_purpose':b['purpose']['value'],
          'final_purpose':p['purpose']['value'],'native_purpose_control':r['reference']['purpose'],
          'baseline_isic_scope':b['primary_isic']['scope'],'final_isic_scope':p['primary_isic']['scope'],
          'baseline_entities':len(b['entities']),'final_entities':len(p['entities'])})
    csv_out(root/'calibration-diffs.csv',diffs,list(diffs[0]))
    metrics={s:json.loads((root/(s+'-metrics.json')).read_text()) for s in FOLD_ORDER}
    source_report=[]
    tags_group=defaultdict(list)
    for r in records:tags_group[(r['source_key'],r['publication_profile'])].append(r)
    graph_count_by_source=Counter(e['source_key'] for e in edges.values())
    for (name,profile),rs in sorted(tags_group.items()):
        v=[r for r in rs if r['stage']=='verify'];sv=score(v)
        source_report.append({'source':name,'profile':profile,'observations':len(rs),'holdout_n':len(v),
          'holdout_purpose_controls_n':sv['purpose_native_control_agreement']['n'],
          'holdout_purpose_control_correct':sv['purpose_native_control_agreement']['correct'],
          'holdout_grounded_isic_candidates_n':sum(r['prediction']['primary_isic']['scope']!='source' for r in v),
          'holdout_entity_name_role_reference_n':sv['entity_typed_role_name_controls']['tp']+sv['entity_typed_role_name_controls']['fn'],
          'holdout_entity_name_role_correct':sv['entity_typed_role_name_controls']['tp'],
          'holdout_usable_availability_n':sum(bool(r['prediction']['available_at']) for r in v),
          'edge_rows':graph_count_by_source[name]})
    csv_out(root/'source-coverage.csv',source_report,list(source_report[0]))
    import resource
    summary={'worker':WORKER,'version':VERSION,'news_articles':0,'total':len(records),'source_count':manifest.get('source_count'),
      'metadata_profile_count':manifest.get('metadata_profile_count'),'folds':{k:dict(v) for k,v in stage.items()},
      'metrics':metrics,'graph':coverage,'fixture':appointments_fixture(),'integrity':{'raw_provenance_complete':True,
        'distinct_observation_ids':len({r['observation_id'] for r in records}),'sqlite_foreign_key_check':'ok',
        'worker_vcpu':os.cpu_count(),'verification_peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss},
      'registry_snapshot_keys':len(registry),'canonical_registry_writes':0,'production_athena_writes':0,
      'evidence_basis':'Native record and disclosure-code controls, not independently human-reviewed ground truth'}
    out(root/'test-summary.json',summary)
    print(json.dumps({'graph':coverage,'fixture':summary['fixture'],'passed_integrity':True,'test_size':len(records),
      'heldout_scope_distribution':verify_metrics['isic_scope_distribution']},ensure_ascii=False),flush=True)

if __name__=='__main__':main()
