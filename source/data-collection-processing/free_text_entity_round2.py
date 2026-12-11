"""Second free-text calibration and conservative as-of recovery on m7i."""
import argparse,gzip,hashlib,json,os,re,sys,time,unicodedata
from collections import Counter,defaultdict
from functools import lru_cache
from pathlib import Path

HOME=Path('/home/ec2-user/semiotic-run')
PREV=HOME/'non-news-free-text-entities-2026-12-10'
sys.path.insert(0,str(PREV))
import free_text_entity_worker as v1
from free_text_entity_worker import (DEPTH,WORKER,BOARD,CAT,MODEL,sha,fp,jd,out,read_rows,write_rows,csv_out,artifact_path,
    cached_paths,hash_art,utc,display_date,text_views,segment,is_prose,sec_multi,instances,boundary,row,norm,mkey,TYPES)
VERSION='nonnews-free-text-entities@2.0.0'
GEO=HOME/'hybrid/assets/geo/countryInfo.txt'
PRIOR_SEALS={'verify':'verify-sealed.jsonl.gz','development':'development-sealed.jsonl.gz'}
ANCHORS={
 '073': [('WTO','organization')],
 '005': [('EDGAR','information_resource'),('U.S. Securities and Exchange Commission','organization')],
 '062': [('WOSB','project'),('EDWOSB','project')],
 '043': [('USG','organization')],
}
STATES='Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming'
PROPER=r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ.'’-]+(?:[ -][A-Z][A-Za-zÀ-ÖØ-öø-ÿ.'’-]+){0,3}"
STREET=re.compile(r'\b(?P<name>'+PROPER+r' (?:Street|Boulevard|Avenue|Road|Lane|Drive))\s*(?=(?:,|\d{1,4}\b))')
CITY_STATE=re.compile(r'\b(?P<city>'+PROPER+r'),\s*(?P<state>'+STATES+r')\b',re.I)
RULE_CHAIN=re.compile(r'\bRule\s+\d+[a-z]-\d+[a-z]?\s+(?:or|and)\s+(?P<other>\d+[a-z]-\d+[a-z]?)\b',re.I)
NAMED_UNIT=re.compile(r'\b(?P<unit>'+PROPER+r' (?:Contracting Command|Research Division|Program Office))\b')
NAMED_URI=re.compile(r'\b(?:ON-LINE|WEB(?:SITE)?):\s*(?P<website>(?:https?://)?(?:www\.)[A-Z0-9][A-Z0-9.-]+\.[A-Z]{2,15})\b',re.I)
FUND_FAMILY=re.compile(r'\b(?P<fund>(?:[A-Z][A-Za-z0-9&.-]+\s+){1,5}Family of Funds)\b')
GENERIC={
 'administration','amendment','board of trustees','citizen','commission','congressional district','government agency',
 'contract','contract type','court','division','education','family','finance','food products','fund','funds','general counsel',
 'government','government employees','investment adviser','local authority','management','market','office','project',
 'provider','public company','regulation','registrant','residential reentry center','rrc','rrc facility','hc','home confinement',
 'the trust','trust','program office','standards','wto members','draft east african standard','east african standard',
 'this draft east african standard','amendment no','vice president','ladies and gentlemen','business operations','congress',
 'fabric softeners','protection products','cage','sai','state','city limits','any county','government employees','army personnel'}
AMBIG_PLACE={'chad','georgia','china','jordan','jersey','guernsey','cyprus','mali','turkey','oman','peru','indiana'}
# Nonpublic/global labels in geographic assets are admitted by lexical mention only.
GEO_ALIAS={'United States':'US','United States of America':'US','United Kingdom':'GB','South Korea':'KR',
 'North Korea':'KP','Czechia':'CZ','Czech Republic':'CZ','Vietnam':'VN','Viet Nam':'VN','Russia':'RU',
 'Taiwan':'TW','Hong Kong':'HK','Tanzania':'TZ','Türkiye':'TR','Republic of Korea':'KR'}
def canonical(s):return ' '.join(unicodedata.normalize('NFKC',s).casefold().strip().split())
@lru_cache(maxsize=1)
def geo():
    facts=dict(GEO_ALIAS)
    data=GEO.read_bytes()
    for line in data.decode('utf-8').splitlines():
        if not line or line.startswith('#'):continue
        f=line.split('\t')
        if len(f)>5 and len(f[4])>=4 and re.fullmatch('[A-Z]{2}',f[0]):
            facts.setdefault(f[4],f[0])
    pattern=re.compile(r'(?<![\w])(?:'+'|'.join(re.escape(k) for k in sorted(facts,key=lambda n:(-len(n),n)))+r')(?![\w])',re.I)
    return pattern,{canonical(k):v for k,v in facts.items()},sha(data)

def compile_timestamp(x,committed_manifest):
    """An exact archived retrieval is an observed-as-of cutoff, not a publication time."""
    r=x['row'];ob=r['observation'];a=x['original']; sealed=x['runner']
    h=hash_art(a); q=r.get('receipt') or {}
    receipt_bound=bool(all(re.fullmatch('[a-f0-9]{64}',str(q.get(key,''))) for key in ('sha256','receipt_sha256','job_id')) and
                       '/jobs/'+q['job_id']+'/data/'+q['sha256']+'/' in q.get('key',''))
    matched=next((d for d in sealed.get('artifacts',[]) if hash_art(d)==h),None)
    retrieved_raw=a.get('retrieved_at'); label_raw=ob.get('labelled_at')
    publisher_raw=ob.get('source_published_at'); ingested_raw=ob.get('ingested_at')
    def precise(s):
        # No dates without a clock/timezone and no event-time substitutions.
        return utc(s) if isinstance(s,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)',s) else None
    retrieved=precise(retrieved_raw);label=precise(label_raw)
    explicit_raw=sealed.get('available_at') or ob.get('available_at')
    if isinstance(explicit_raw,dict):explicit_raw=explicit_raw.get('value')
    explicit=precise(explicit_raw)
    why=None;usable=None;kind=None
    if not receipt_bound or not matched:why='unbound_committed_original'
    elif retrieved and label and retrieved>label:why='original_retrieval_after_label_time'
    elif explicit and retrieved and explicit<=retrieved:
        usable=explicit;kind='explicit_committed_availability'
    elif retrieved:
        usable=retrieved;kind='exact_original_archive_retrieval'
    elif label:
        usable=label;kind='receipt_bound_labelled_at_upper_bound'
    else:why='no_precise_clock_for_exact_original'
    return {'observation_id':ob['observation_id'],'source':ob['source_key'],'provider_record_id':ob['source_record_id'],
       'as_of_utc':usable.isoformat() if usable else None,'clock_basis':kind,'reason':why,
       'prior_available_at':explicit_raw,'source_retrieved_at':retrieved_raw,'labelled_at':label_raw,'row_ingested_at':ingested_raw,
       'source_published_at':publisher_raw,'original_sha256':h,'original_uri':a['s3_uri'],
       'committed_job_id':q.get('job_id'),'committed_receipt_uri':q.get('publication_receipt_uri'),
       'committed_receipt_sha256':q.get('receipt_sha256'),'original_bound_to_parquet_sha256':q.get('sha256'),
       'sealed_cohort_sha256':committed_manifest,'publication_time_inferred':False}
def fframe(root):
    manifest=jd(DEPTH/'cohort-manifest.json')
    files={}
    for k,n in PRIOR_SEALS.items():
        p=DEPTH/n
        h=sha(p.read_bytes());expected=next(a['sealed_sha256'] for a in manifest['folds'] if a['stage']==k)
        if h!=expected:raise ValueError('changed committed admitted frame')
        files[k]=(p,h)
    prev=mapping(PREV/'documents.json','observation_id')
    old_panel=jd(PREV/'passage-panel.json')
    taken_sha={d['artifact_sha256'] for d in prev.values()};seen_groups=set();prior_groups=set()
    for k,(p,h) in files.items():
        for x in read_rows(p):
            if x['row']['observation']['observation_id'] in prev:prior_groups.add(x['known_event_group'])
    cache=cached_paths(DEPTH);prior_hashes={p['text_sha256'] for p in read_rows(PREV/'passages.jsonl.gz')}
    previous_times={};times=[];eligible=[]
    for k,(p,h) in files.items():
        for x in read_rows(p):
            o=x['row']['observation'];obs=o['observation_id'];cat=x['row']['entry']['id']
            if obs in prev:
                artifact_path(DEPTH,x,cache)
                previous_times[obs]=compile_timestamp(x,h)
            elif cat in CAT and x['known_event_group'] not in prior_groups and hash_art(x['original']) not in taken_sha:
                eligible.append((x,h,k))
    groups=set();counts=Counter();passes=[];docs=[];panel=[];skips=Counter();seen_text=set(prior_hashes);seen_templates=set()
    def template(s):
        s=canonical(s)
        s=re.sub(r'\b(?:[a-z]{2,}/)+[a-z\d/-]+|\b\d+[\d:. -]*',' # ',s)
        return re.sub(r'\s+',' ',s)
    for x,h,fold in sorted(eligible,key=lambda t:fp(VERSION,t[0]['known_event_group'])):
        r=x['row'];o=r['observation'];cat=r['entry']['id'];obs=o['observation_id'];src=o['source_key']
        gh=x['known_event_group']
        if counts[src]>=8 or gh in groups:continue
        try:
            raw=artifact_path(DEPTH,x,cache)
            views=list(text_views(x,raw));total=sum(len(t) for t,l in views)
            if not 35<=total<=24000:
                skips[src+':text_budget_or_no_prose']+=1;continue
            ds=[]
            for i,(text,l) in enumerate(views,1):
                for a,b in segment(text):
                    s=text[a:b]; th=sha(s.encode())
                    if is_prose(s) and th not in seen_text:
                        ds.append({'passage_id':fp(obs,i,a,b)[:14],'observation_id':obs,'source':src,
                                   'locator':{**l,'view':i,'transcript_start':a,'transcript_end':b},
                                   'original_uri':x['original']['s3_uri'],'original_sha256':hash_art(x['original']),
                                   'text':s,'text_sha256':th})
            candidates=[p for p in ds if template(p['text']) not in seen_templates]
            if not candidates:skips[src+':duplicate_or_no_distinct_passage']+=1;continue
            from entity_depth_worker import apply
            _,native,_,_=apply(x,DEPTH,cache)
            ids=[{'name':m['name'],'cik':m['proposed_native_id'],'role':m['role'],'id_evidence':m['identity_evidence']['locator']}
                  for m in sec_multi(x,raw) if m['proposed_native_id']] if cat=='005' else []
        except (ValueError,KeyError,TypeError,OSError) as e:
            skips[src+':'+type(e).__name__]+=1;continue
        def choose(p):
            s=p['text']
            n=len(re.findall(r'\b[A-Z][a-z]{2,}\b',s))
            return (-min(n,12),fp(VERSION,p['passage_id']))
        winner=min(candidates,key=choose)
        evidence=compile_timestamp(x,h)
        panel.append({**winner,'sec_header_controls':ids})
        times.append(evidence)
        counts[src]+=1;groups.add(gh)
        seen_templates.add(template(winner['text']))
        seen_text.update(p['text_sha256'] for p in ds)
        passes.extend(ds)
        docs.append({'observation_id':obs,'source':src,'cat':cat,'native_entities':native,'sec_header_controls':ids,
                     'available_at':evidence['as_of_utc'],'artifact_sha256':hash_art(x['original']),
                     'known_event_group':gh,'source_fold':fold})
    assert set(previous_times)==set(prev)
    assert len(panel)==len({x['text_sha256'] for x in panel})
    assert not ({p['text_sha256'] for p in passes} & prior_hashes)
    cols=['cohort',*next(iter(previous_times.values()))]
    csv_out(root/'timestamps.csv',[{'cohort':'previous_pilot',**x} for x in previous_times.values()]+[
        {'cohort':'new_holdout',**x} for x in times],cols)
    out(root/'timestamp-overlay.json',previous_times)
    write_rows(root/'passages.jsonl.gz',passes)
    out(root/'documents.json',docs)
    out(root/'passage-panel.json',panel)
    m={'version':VERSION,'worker':WORKER,'records':len(docs),'windows':len(passes),'source_counts':dict(counts),
       'skips':dict(skips),'selected_against_prior_free_text_passage_content':True,
       'previous_cutoffs_recovered':sum(bool(x['as_of_utc']) for x in previous_times.values()),
       'previous_records':len(previous_times),'new_cutoffs_recovered':sum(bool(x['as_of_utc']) for x in times),
       'originals_sealed_hashes':{k:h for k,(p,h) in files.items()},
       'files':{s:sha((root/s).read_bytes()) for s in ('timestamps.csv','timestamp-overlay.json','passages.jsonl.gz','documents.json','passage-panel.json')}}
    out(root/'manifest.json',m);print(json.dumps(m),flush=True)
def mapping(path,key):
    return {r[key]:r for r in jd(path)}
def claims(p,d,m1):
    s=p['text'];cat=d['cat'];cands=[]
    def add(a,b,typ,kind):
        m=row(s,a,b,typ,kind)
        if m:cands.append(m)
    for surface,t in ANCHORS.get(cat,[]):
        for a,b in instances(s,surface):add(a,b,t,'source_vocabulary_anchor')
    names,_,_=geo()
    for hit in names.finditer(s):
        text=hit[0];a,b=hit.span();lower=canonical(text)
        if text[0].islower() or 'united states securities and exchange commission' in s[a:a+65].casefold():continue
        # A country embedded inside a named company does not independently
        # become a geographic target of that mention.
        enclosed=any(m['type'] in {'organization','product','facility','legal_or_regulatory_instrument','standard'} and
                     m['start']<=a<b<=m['end'] and (a,b)!=(m['start'],m['end'])
                     for m in m1 if len(m['text'])>len(text)+3 and norm(m['text']) not in GENERIC)
        if enclosed:continue
        if lower in AMBIG_PLACE and not re.search(r'(?:\bin|\bby|\bfrom|\bto|\bof|,|\bfor|\bwithin)\s*$',s[max(0,a-15):a],re.I):continue
        add(a,b,'place','geonames_country_vocabulary')
    for m in CITY_STATE.finditer(s):
        city=m['city']; start=m.start('city')
        bits=city.split()
        # A comma/state pair is a strong cue but regex is case-insensitive
        # to admit uppercase US award descriptions. Do not include verbs.
        if not (city.isupper() or all(b[0].isupper() for b in bits)):continue
        if city.upper().startswith(('CITY LIMITS OF ','CITY OF ')):
            m0=re.match(r'(?:CITY LIMITS OF |CITY OF )',city,re.I);start+=len(m0[0])
        if s[m.end('city'):m.end('state')].upper()==', D.C.':continue
        add(start,m.end('city'),'place','city_state_pair')
        add(m.start('state'),m.end('state'),'place','city_state_pair')
    for m in re.finditer(r'\bWashington, D\.C\.',s,re.I):add(m.start(),m.end(),'place','district_name')
    for rx,g,t,rule in (
        (STREET,'name','place','address_street'),
        (RULE_CHAIN,'other','legal_or_regulatory_instrument','coordinated_citation'),
        (NAMED_UNIT,'unit','organizational_unit','named_command_or_office'),
        (NAMED_URI,'website','information_resource','explicit_resource_label'),
        (FUND_FAMILY,'fund','product','named_fund_family'),
    ):
        for m in rx.finditer(s):add(*m.span(g),t,rule)
    return cands

def refined(p,d,m1):
    s=p['text']; decisions={}
    candidates=claims(p,d,m1)
    strong_spans=defaultdict(set)
    for m in candidates:strong_spans[(m['start'],m['end'])].add(m['type'])
    for m in m1:
        t=m['type'];a,b=m['start'],m['end'];term=canonical(m['text']).strip(' .,:')
        if term in GENERIC:continue
        if t in {'organization','organizational_unit','person','facility','place'} and re.search(r'\d{4,}',term) and t!='place':
            continue
        if t=='standard' and re.fullmatch(r'[A-Z]{2}-\d{2}-\d{5,}',m['text']):continue
        if t=='substance' and s[a:b].isascii() and s[a:b]==s[a:b].lower() and not re.search(r'\b(?:CAS|EC No\.)\b',s[max(a-15,0):b+20]):
            # Untyped generic goods in prose aren't canonical named substances.
            continue
        st=strong_spans.get((a,b))
        if st and t not in st:continue
        # Addresses don't triple-count the normalized street/city and address
        # as one BROAD location. Strong geographic spans are retained.
        covered=[q for q in candidates if q['type']==t and a<=q['start']<q['end']<=b and (a,b)!=(q['start'],q['end'])]
        if t=='place' and covered and (re.search(r'\d|,',m['text']) or len(covered)>1):continue
        if t=='facility' and any(q['type']=='organizational_unit' and a<=q['start']<q['end']<b for q in candidates):continue
        decisions[mkey(m)]=m
    for a in candidates:
        k=mkey(a)
        if k in decisions:
            decisions[k]={**decisions[k],'methods':sorted(set(decisions[k]['methods']+a['methods']))}
        else:decisions[k]=a
    return sorted(decisions.values(),key=mkey)

def freeze(root):
    man=jd(root/'manifest.json');pnl=mapping(root/'passage-panel.json','passage_id')
    reviewed=jd(root/'reviewed-spans.json')
    if reviewed.keys()!=pnl.keys():raise ValueError('missing or extra reviewed passages')
    f={}
    for pid,p in pnl.items():
        rs=[]
        for item in reviewed[pid]:
            surf,t=item[:2];hits=instances(p['text'],surf); choose=item[2] if len(item)>2 else None
            if not hits or t not in TYPES.values():raise ValueError((pid,item,'bad review surface'))
            if len(hits)>1 and choose is None:raise ValueError((pid,item,'specify repeated occurrence'))
            selected=hits if choose=='all' else [hits[int(choose)-1]] if choose else hits
            rs.extend(row(p['text'],a,b,t,'assistant_reviewed_original') for a,b in selected)
        if len(set(map(mkey,rs)))!=len(rs):raise ValueError('duplicate reference')
        f[pid]=sorted(rs,key=mkey)
    manifest_sha=sha((root/'manifest.json').read_bytes())
    checks={'geo_asset_sha256':geo()[2],'worker_sha256':sha(Path(__file__).read_bytes()),
            'v1_module_sha256':sha(Path(v1.__file__).read_bytes()),'manifest_sha256':manifest_sha,
            'review_source_sha256':sha((root/'reviewed-spans.json').read_bytes()),'compiled_gold_sha256':fp(f)}
    if (root/'freeze.json').exists() and jd(root/'freeze.json')!=checks:raise ValueError('benchmark already frozen')
    out(root/'freeze.json',checks);out(root/'compiled-gold.json',f)
    print(json.dumps({'reviewed_passages':len(f),'mentions':sum(map(len,f.values())),'empty_passages':sum(not x for x in f.values())}),flush=True)
def checked(root):
    f=jd(root/'freeze.json');m=jd(root/'manifest.json')
    proof={'worker_sha256':sha(Path(__file__).read_bytes()),'v1_module_sha256':sha(Path(v1.__file__).read_bytes()),
           'geo_asset_sha256':geo()[2],'manifest_sha256':sha((root/'manifest.json').read_bytes()),
           'review_source_sha256':sha((root/'reviewed-spans.json').read_bytes()),
           'compiled_gold_sha256':fp(jd(root/'compiled-gold.json'))}
    if f!=proof:raise ValueError('benchmark rules, source clocks or references changed after freeze')
    for n,h in m['files'].items():
        if sha((root/n).read_bytes())!=h:raise ValueError('unsealed input '+n)
    return m

def infer(root):
    checked(root);os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    import torch
    torch.set_num_threads(3)
    from gliner import GLiNER
    gl=GLiNER.from_pretrained(str(MODEL),local_files_only=True)
    docs=mapping(root/'documents.json','observation_id');pp=list(read_rows(root/'passages.jsonl.gz'))
    r=[];t0=time.monotonic()
    for i in range(0,len(pp),8):
        block=pp[i:i+8]
        allpred=gl.batch_predict_entities([p['text'] for p in block],list(TYPES),threshold=.35,flat_ner=False)
        for w,m in zip(block,allpred,strict=True):
            d=docs[w['observation_id']];base,v=v1.variants(w,d,m)
            r.append({'passage_id':w['passage_id'],'text_sha256':w['text_sha256'],'gliner':base,'v1':v,'v2':refined(w,d,v)})
        if i%64==0:print(json.dumps({'processed':len(r),'of':len(pp)}),flush=True)
    write_rows(root/'predictions.jsonl.gz',r)
    out(root/'inference.json',{'seconds':round(time.monotonic()-t0,2),'windows':len(pp),
       'sha256':sha((root/'predictions.jsonl.gz').read_bytes())})

def compare_panel(label,panel,actual,reviewed):
    audit=[];stats={}
    assert set(reviewed)<=set(panel) and set(reviewed)<=set(actual)
    for round in ('v1','v2'):
        counts=Counter();src=defaultdict(Counter);typ=defaultdict(Counter)
        for pid,ref in reviewed.items():
            p=panel[pid];want={mkey(m):m for m in ref};got={mkey(m):m for m in actual[pid][round]}
            for k in sorted(set(want)|set(got)):
                outcome='tp' if k in want and k in got else 'fp' if k in got else 'fn'
                counts[outcome]+=1;src[p['source']][outcome]+=1;typ[k[2]][outcome]+=1
                m=got.get(k) or want[k]
                audit.append({'cohort':label,'variant':round,'outcome':{'fp':'extra','fn':'missed','tp':'matched'}[outcome],
                    'mention':m['text'],'entity_type':m['type'],'observation_id':p['observation_id'],'source':p['source'],
                    'start':k[0],'end':k[1],'passage_id':pid,'original_uri':p['original_uri'],
                    'locator':json.dumps(p['locator'],ensure_ascii=False),'methods':'|'.join(m['methods'])})
        stats[round]={'overall':v1.rates(counts),'sources':{k:v1.rates(v) for k,v in src.items()},
                     'types':{k:v1.rates(v) for k,v in typ.items()}}
    return stats,audit

def identity_reason(rows,typ,at):
    if not rows:return 'no_registry_row'
    if not at:return 'missing_cutoff'
    typed=[r for r in rows if r['entity_type']==typ]
    if not typed:return 'type_mismatch'
    verified=[r for r in typed if r['review_status']=='verified']
    if not verified:return 'identifier_not_verified'
    active=[r for r in verified if r['lifecycle_status']=='active' and r['evidence_uri']]
    if not active:return 'not_active_or_missing_evidence'
    if not any(utc(x.get('known_at')) for x in active):return 'registry_known_at_missing'
    if all((utc(x.get('known_at')) or at)>at or (utc(x.get('created_at')) or at)>at for x in active):
        return 'registry_assertion_known_after_cutoff'
    st=v1.registry_state(rows,typ,at)
    if st['uuid']:return 'eligible_verified_as_of'
    return st['status']
def credentials_client():
    blob=sys.stdin.buffer.read(8193)
    if len(blob)>8192:raise SystemExit('unexpected reader envelope size')
    z=json.loads(blob)
    if z.get('username')!='semiotic_registry_reader' or z.get('database')!='metadata_engine' or not z['host'].endswith('.us-east-1.rds.amazonaws.com'):
        raise SystemExit('not the dedicated read-only registry identity')
    factory=v1.db
    def client():
        result=factory()
        result.credentials=z
        return result
    v1.db=client
    with v1.db().tx() as c:
        c.execute('START TRANSACTION READ ONLY')
        c.execute('SELECT CURRENT_USER() AS u')
        assert c.fetchone()['u'].startswith('semiotic_registry_reader@')
        c.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        assert c.fetchone()['Value']
def time_tests(root):
    def fixture(clock, labelled, explicit=None):
        a='a'*64;b='b'*64;j='c'*64
        raw={'original':{'sha256':a,'s3_uri':'fixture','retrieved_at':clock},
          'row':{'observation':{'observation_id':'test','source_key':'test','source_record_id':'test',
                                'event_at':'2020-02-20','labelled_at':labelled},
                 'receipt':{'sha256':b,'receipt_sha256':a,'job_id':j,'key':'t/jobs/'+j+'/data/'+b+'/part.parquet'}},
          'runner':{'available_at':explicit,'artifacts':[{'sha256':a}]}}
        return raw
    a='2026-11-25T12:00:00Z';b='2026-11-25T15:00:00Z'
    cases={}
    cases['exact_clock']=compile_timestamp(fixture(a,b),'test')['clock_basis']=='exact_original_archive_retrieval'
    cases['row_date_is_not_an_availability_timestamp']=compile_timestamp(fixture('2026-11-25','2026-11-25'),'test')['as_of_utc'] is None
    cases['reject_backwards_capture_provenance']=compile_timestamp(fixture(b,a),'test')['reason']=='original_retrieval_after_label_time'
    cases['label_clock_marks_upper_bound_only']=compile_timestamp(fixture(None,b),'test')['clock_basis']=='receipt_bound_labelled_at_upper_bound'
    cases['declared_precise_availability_preserved']=compile_timestamp(fixture(b,b,a),'test')['clock_basis']=='explicit_committed_availability'
    r=fixture(a,b);r['runner']['artifacts'][0]['sha256']='d'*64
    cases['wrong_original_unusable']=compile_timestamp(r,'test')['reason']=='unbound_committed_original'
    r=fixture(a,b);r['row']['receipt']['receipt_sha256']='not-a-hash'
    cases['wrong_commit_provenance_unusable']=compile_timestamp(r,'test')['reason']=='unbound_committed_original'
    assert all(cases.values());return cases

def score(root):
    m=checked(root);data=root/'predictions.jsonl.gz'
    if sha(data.read_bytes())!=jd(root/'inference.json')['sha256']:raise ValueError('changed model results')
    new_docs=mapping(root/'documents.json','observation_id');prev_docs=mapping(PREV/'documents.json','observation_id')
    overlay=jd(root/'timestamp-overlay.json')
    pp={p['passage_id']:p for p in read_rows(root/'passages.jsonl.gz')}
    old_all={p['passage_id']:p for p in read_rows(PREV/'passages.jsonl.gz')}
    newrefs=jd(root/'compiled-gold.json');oldrefs=jd(PREV/'compiled-gold.json')
    actual={r['passage_id']:r for r in read_rows(data)}
    if set(actual)!=set(pp) or any(p['text_sha256']!=actual[k]['text_sha256'] for k,p in pp.items()):raise ValueError('incomplete model run')
    oldpred={}
    for p in read_rows(PREV/'predictions.jsonl.gz'):
        k=p['passage_id'];w=old_all[k]
        oldpred[k]={'v1':p['evidence_union'],'v2':refined(w,prev_docs[w['observation_id']],p['evidence_union'])}
    regression,old_audit=compare_panel('calibration_replay',old_all,oldpred,oldrefs)
    test,audit=compare_panel('fresh_passage_holdout',pp,actual,newrefs)
    previous_panel=v1.make_oracle(old_all.values(),prev_docs,oldrefs)
    fresh_panel=v1.make_oracle(pp.values(),new_docs,newrefs)
    for r in previous_panel:
        r['pre_recovery_available_at']=r['available_at']
        r['available_at']=overlay[r['observation_id']]['as_of_utc']
    req_ids={tuple(x['identifier']) for x in previous_panel+fresh_panel}
    names={norm(x['text']) for z in actual.values() for x in z['v2']}
    names.update(norm(x['text']) for x in previous_panel+fresh_panel)
    credentials_client()
    snap=v1.read_snapshot({'names':sorted(n for n in names if 2<=len(n)<=180),'ids':sorted(req_ids)})
    uuid_audit=[];status=defaultdict(Counter)
    for cohort,cases in [('previous_pilot',previous_panel),('fresh_holdout',fresh_panel)]:
        for c in cases:
            ts=utc(c['available_at']); ids=c['identifier'];idkey='|'.join(ids);records=snap['ids'].get(idkey,[])
            why=identity_reason(records,c['type'],ts);status[cohort][why]+=1
            expected=v1.registry_state(records,c['type'],ts)['uuid']
            found=v1.resolve_link(c,ts,snap)
            assisted=v1.resolve_link(c,ts,snap,ids)
            outcome=(('pass' if found['uuid']==expected else 'wrong_uuid' if found['uuid'] else 'miss') if expected else 'unscorable')
            uuid_audit.append({'cohort':cohort,'source':c['source'],'observation_id':c['observation_id'],'passage_id':c['passage_id'],
                'mention':c['text'],'native_id':idkey,'as_of_utc':c['available_at'],
                'pre_recovery_available_at':c.get('pre_recovery_available_at'),'registry_identifier_rows':len(records),
                'registry_state':why,'verified_expected_uuid':expected,'name_only_uuid':found['uuid'],
                'source_id_assisted_uuid':assisted['uuid'],'name_only_outcome':outcome})
    entity=[];linked=Counter()
    for k,p in pp.items():
        d=new_docs[p['observation_id']]; at=utc(d['available_at'])
        for m0 in actual[k]['v2']:
            g=v1.resolve_link(m0,at,snap)
            linked[g['status']]+=1
            entity.append({'source':p['source'],'observation_id':p['observation_id'],'passage_id':k,
                'mention':m0['text'],'type':m0['type'],'start':m0['start'],'end':m0['end'],'archive_known_by_utc':d['available_at'],
                'registry_uuid':g['uuid'],'registry_state':g['status'],'methods':'|'.join(m0['methods']),
                'original_uri':p['original_uri'],'original_sha256':p['original_sha256'],'locator':json.dumps(p['locator'])})
    old_case=[u for u in uuid_audit if u['cohort']=='previous_pilot']
    fresh_case=[u for u in uuid_audit if u['cohort']=='fresh_holdout']
    uuid_result=lambda r:dict(Counter(x['name_only_outcome'] for x in r))
    tests=time_tests(root)
    fixtures=v1.fixture()
    summary={'worker':WORKER,'manifest':m,'free_text':{'previous_panel_replay':regression,'fresh_holdout':test},
       'recoveries':{'old_oracle_cutoffs_recovered':sum(x['as_of_utc'] is not None and x['pre_recovery_available_at'] is None for x in old_case),
                     'fresh_oracle_cutoffs_available':sum(bool(x['as_of_utc']) for x in fresh_case)},
       'uuid_registry_state':{k:dict(v) for k,v in status.items()},
       'uuid_live_outcomes':{'previous_pilot':uuid_result(old_case),'fresh_holdout':uuid_result(fresh_case)},
       'uuid_controls':{'prior_cases':len(old_case),'fresh_cases':len(fresh_case),'fixture_passed':len(fixtures)},
       'rds_direct_tls_read_only':True,'registry_writes':0,'athena_writes':0,'extracted_mentions':len(entity),
       'result_registry_states':dict(linked),'clock_integrity_fixtures':tests}
    out(root/'metrics.json',summary)
    csv_out(root/'span-audit.csv',old_audit+audit,list(audit[0]))
    csv_out(root/'uuid-audit.csv',uuid_audit,list(uuid_audit[0]))
    csv_out(root/'mention-output.csv',entity,list(entity[0]))
    b=test['v1']['overall'];a=test['v2']['overall'];j=regression['v2']['overall']
    text_out=[
        '# Free-text mention calibration and archived cutoff recovery','',
        f"m7i processed {len(pp)} windows from {m['records']} non-news originals across {len(m['source_counts'])} sources. "
        f"One distinct passage per original was assistant-reviewed before inference, covering {a['reviewed_occurrences']} exact typed occurrences. "
        'No record, exact original hash, event key or exact scored text was reused from the previous free-text pilot.',
        '',
        '## Entity extraction',
        f"- Fresh V1 matched {b['matched']}/{b['reviewed_occurrences']} with {b['extra']} extras (F1 {b['f1']:.3f}).",
        f"- Fresh V2 matched {a['matched']}/{a['reviewed_occurrences']} with {a['extra']} extras and {a['missed']} misses (F1 {a['f1']:.3f}).",
        f"- The previous review panel was used for calibration. V2 matched {j['matched']}/{j['reviewed_occurrences']} with {j['extra']} extras there (F1 {j['f1']:.3f}). Treat that as a replay, not fresh accuracy.",
        '- V2 adds archive-local country vocabulary, source-specific acronym anchors, context-shaped places and citations, and generic-reference / overlap checks. Evidence keeps exact original text offsets.',
        '',
        '## Timestamp recovery and independent UUID check',
        f"- Recovered {m['previous_cutoffs_recovered']}/{m['previous_records']} earlier cutoffs and {m['new_cutoffs_recovered']}/{m['records']} new cutoffs. The clock marks when the exact archived original was known to the pipeline. It is neither event time nor assumed publication time.",
        f"- Previous {len(old_case)} source-backed identity controls after recovery: {dict(status['previous_pilot'])}. Fresh {len(fresh_case)} controls: {dict(status['fresh_holdout'])}.",
        f"- Independent name-only live outcomes: {summary['uuid_live_outcomes']}. Missing, unverified or out-of-time registry evidence is not a link and is not counted as a wrong link.",
        f"- Passed {len(tests)} timestamp integrity fixtures and {len(fixtures)} UUID decision fixtures. RDS queries ran directly over TLS from m7i with the dedicated read-only reader. No registry or Athena writes.",
        '',
        '[Span audit](span-audit.csv) · [Timestamp receipts and clock audit](timestamps.csv) · [UUID audit](uuid-audit.csv) · [All mentions](mention-output.csv)',
    ]
    (root/'README.md').write_text('\n'.join(text_out)+'\n')
    print('\n'.join(text_out[:17]),flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('phase',choices=('prepare','freeze','infer','score'))
    p.add_argument('root',type=Path)
    a=p.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('expected m7i worker')
    globals()[{'prepare':'fframe','freeze':'freeze','infer':'infer','score':'score'}[a.phase]](a.root)
if __name__=='__main__':main()
