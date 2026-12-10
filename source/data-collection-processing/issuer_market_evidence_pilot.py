"""Pilot German-venue identity routing and Mauritius issuer document coverage on m7i."""
import argparse
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import datetime,timezone
import gzip
from hashlib import sha256
from io import BytesIO,TextIOWrapper
import json
from pathlib import Path
import re
from urllib.parse import urljoin,urlsplit
from zipfile import ZipFile
from xml.etree.ElementTree import iterparse

from lxml import html
from pypdf import PdfReader

from eodhd_company_rds_import import WORKER, digest,dump,clean,norm,isin,lei,cik,original_desc,ACTIVITY,taxonomy
from eodhd_recovery_worker import issuer_norm,same_name,read_lines,write_lines,isin_index

GERMAN={'MU','STU','HM','DU','HA','F','BE','XETRA'}
SEM='https://www.stockexchangeofmauritius.com'
PILOT='de-sem-authoritative-evidence-v1'
FIRDS_DATE='2026-12-05'
SAFE_ISIN=re.compile(r'^[A-Z]{2}[A-Z0-9]{9}[0-9]$')
FUND=re.compile(r'\b(?:ETF|UCITS|SICAV|exchange[ -]traded fund|unit trust|index fund|mutual fund|investment fund)\b',re.I)
NON_EQUITY_TYPES=re.compile(r'\b(?:fund|bond|option|warrant|structured product|spac unit|subscription right)\b',re.I)
TRAIL_ISSUER=re.compile(r"\s+(?:LTD\b|LIMITED\b|CO\b|COMPANY\b|PLC\b|INCORPORATED\b|INC\b|CORP\b|CORPORATION\b|S[.]?A[.]?\b|A[.]?G[.]?\b)[.\s]*$",re.I)

def read_csv(p):
    with p.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))

def strong_name(a,b):
    if not a or not b:return False
    if same_name(a,b):return True
    def k(s):
        s=re.sub(r'\(formerly[^)]+\)|[-, ]+(?:ORDINARY|REGISTERED|PREFERENCE) (?:SHARES?|STOCKS?).*$', '',clean(s),flags=re.I)
        for _ in range(3):s=TRAIL_ISSUER.sub('',s)
        return ''.join(x.lower() for x in s if x.isalnum())
    a,b=k(a),k(b)
    return len(a)>=6 and a==b

def selection(d,b,e):
    statuses={r['issuer_uuid']:r['status'] for r in read_csv(e/'industry-recovery-unresolved.csv')}
    ids={r['company_key']:r['issuer_uuid'] for r in read_csv(e/'issuer-review.csv')}
    snap={r['provider_symbol']:r for r in read_lines(b/'snapshot.jsonl.gz')}
    rows=[]
    for g in read_lines(b/'issuer-plan.jsonl.gz'):
        uuid=ids.get(g['key'])
        if statuses.get(uuid)!='needs_new_authoritative_document':continue
        venue=g['anchor_symbol'].rsplit('.',1)[-1]
        if venue not in GERMAN and venue!='SEM':continue
        source=[snap[p['provider_symbol']] for p in g['profiles']]
        rows.append({'issuer_uuid':uuid,'name':g['name'],'symbol':g['anchor_symbol'],'market':'mauritius' if venue=='SEM' else 'german_venue',
                     'venue':venue,'anchors':g['anchors'],'members':[{k:r[k] for k in ('provider_symbol','name','primary_ticker','observation_id','evidence_uri','raw_sha256')} for r in source]})
    ger=sorted((r for r in rows if r['market']=='german_venue'),key=lambda r:digest([PILOT,r['issuer_uuid']]))[:100]
    mu=sorted((r for r in rows if r['market']=='mauritius'),key=lambda r:r['symbol'])
    if len(ger)!=100 or len(mu)!=114:raise ValueError('the approved cohort does not match the frozen review queue')
    result=ger+mu
    write_lines(d/'cohort.jsonl',result)
    print(dump({'german_venues':len(ger),'mauritius':len(mu),'german_venue_distribution':Counter(r['venue'] for r in ger),
                'german_isin_before_join':sum(bool(r['anchors']['isin']) for r in ger)}),flush=True)

def instrument_index(d,targets):
    symbols={p['provider_symbol'].rsplit('.',1)[0].upper() for r in targets for p in r['members']}
    all_isin={i for r in targets for i in r['anchors']['isin']}
    indexes=defaultdict(list)
    for root,market in [('xetra-instruments','XETR'),('frankfurt-instruments.gz','XFRA')]:
        file=d/root
        if not file.exists():continue
        op=gzip.open if file.suffix=='.gz' else open
        with op(file,'rt',encoding='utf-8-sig',errors='replace',newline='') as f:
            next(f);next(f)
            for j,r in enumerate(csv.DictReader(f,delimiter=';'),4):
                quote=clean(r.get('Mnemonic')).upper(); it=clean(r.get('ISIN')).upper()
                if it not in all_isin and quote not in symbols:continue
                info={'market':market,'symbol':quote,'isin':isin(it),'instrument_name':clean(r.get('Instrument')),
                      'type':clean(r.get('Instrument Type')),'cfi':clean(r.get('CFI Code') or r.get('CFI')),
                      'type_description':clean(r.get('Product Assignment Group Description')),'row':j,'source':root}
                if it in all_isin:indexes[('isin',it)].append(info)
                if quote in symbols:indexes[('symbol',quote)].append(info)
    return indexes
def fir(d,wanted):
    hit=defaultdict(list)
    allowed={'FinInstrmGnlAttrbts','Issr','TradgVnRltdAttrbts'}
    def local(tag):return tag.rsplit('}',1)[-1]
    for p in sorted(d.glob(f'FULINS_E_{FIRDS_DATE.replace("-","")}_*.zip')):
        with ZipFile(p) as z:
            xmls=[x for x in z.infolist() if x.filename.lower().endswith('.xml')]
            for ze in xmls:
                if ze.file_size>1_600_000_000:raise ValueError('ESMA equity data exceeds expected file size')
                with z.open(ze) as f:
                    for event,e in iterparse(f,events=('start','end')):
                        if event=='start':
                            if local(e.tag)=='RefData':record=e
                            continue
                        if local(e.tag)!='RefData':continue
                        fn=next((x for x in e if local(x.tag)=='FinInstrmGnlAttrbts'),None)
                        if fn is not None:
                            a={local(x.tag):clean(x.text) for x in fn}
                            i=a.get('Id')
                            if i in wanted:
                                linked=next((lei(x.text) for x in e if local(x.tag)=='Issr'),None)
                                ven=next((x for x in e if local(x.tag)=='TradgVnRltdAttrbts'),None)
                                mic=next((x.text for x in ven if local(x.tag)=='Id'),None) if ven is not None else None
                                row={'isin':i,'name':a.get('FullNm'),'lei':linked,'cfi':a.get('ClssfctnTp'),'mic':mic,'source':p.name}
                                if row not in hit[i] and len(hit[i])<100:hit[i].append(row)
                        e.clear()
    return hit

def sem_directory(d):
    issuers=[];docs=[]
    for file in ('sem-quotes-official.html','sem-quotes-dem.html'):
        p=d/file
        if not p.exists():continue
        t=html.fromstring(p.read_bytes());board='dem' if file.endswith('dem.html') else 'official'
        for a in t.xpath('//a[contains(@href,"/company-snapshot/")]'):
            href=urljoin(SEM,a.get('href'))
            if not urlsplit(href).path.startswith('/company-snapshot/'):continue
            tr=a.xpath('ancestor::tr[1]')
            texts=[' '.join(x.text_content().split()) for x in tr[0].xpath('./td')[:7]] if tr else []
            label=clean(a.get('title') or a.text_content())
            if not label or len(label)<4 or label.casefold() in {'view','snapshot','company snapshot'}:
                label=texts[0] if texts else ''
            if label or texts:
                issuers.append({'name':label,'row_cells':texts,'board':board,'url':href,'source':file})
    for file in ('sem-official.html','sem-dem.html'):
        p=d/file;t=html.fromstring(p.read_bytes())
        for div in t.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," block-slide ")]'):
            a=div.xpath('.//div[contains(concat(" ",normalize-space(@class)," ")," title ")]/a')
            if not a:continue
            date=clean(' '.join(div.xpath('.//div[@class="date"]/text()')))
            cat=clean(' '.join(div.xpath('.//div[@class="text"]/text()')))
            try:current=datetime.strptime(date,'%d %b %Y').date().isoformat()
            except ValueError:continue
            url=urljoin(SEM,a[0].get('href') or '')
            if urlsplit(url).hostname not in {'www.stockexchangeofmauritius.com','stockexchangeofmauritius.com'} or not urlsplit(url).path.lower().endswith('.pdf'):continue
            docs.append({'name':clean(a[0].text_content()),'kind':cat,'date':current,'url':url,'source':file})
    return issuers,docs

def join(d,e):
    group=read_lines(d/'cohort.jsonl')
    idx=instrument_index(d,[r for r in group if r['market']=='german_venue'])
    by_uuid={}
    for row in group:
        out={**row,'listing_hits':[],'isins':row['anchors']['isin'][:],'identity_conflicts':[]}
        if row['market']=='german_venue':
            possible=[p for item in row['anchors']['isin'] for p in idx.get(('isin',item),())]
            if not possible:
                for m in row['members']:
                    symbol=m['provider_symbol'].rsplit('.',1)[0].upper()
                    possible.extend(x for x in idx.get(('symbol',symbol),()) if strong_name(x['instrument_name'],row['name']))
            out['listing_hits']=possible
            if not out['isins']:
                lead={x['isin'] for x in possible if x['isin']}
                if len(lead)==1:out['isins']=sorted(lead)
                if len(lead)>1:out['identity_conflicts'].append('listing_mnemonic_multiple_securities')
        by_uuid[row['issuer_uuid']]=out
    wanted={i for r in by_uuid.values() if r['market']=='german_venue' for i in r['isins']}
    raw_gleif=isin_index(e/'gleif-isin-lei.zip',{i for r in by_uuid.values() for i in r['isins']})
    authority=fir(d,wanted)
    pending_leis=set();sem_requests=[];sem_companies,sem_docs=sem_directory(d)
    rep=Counter()
    for uid,row in by_uuid.items():
        if row['market']=='german_venue':
            records=[x for i in row['isins'] for x in authority.get(i,())]
            row['esma_matches']=records
            all_lei=set(row['anchors']['lei'])
            all_lei.update(le for i in row['isins'] for le in raw_gleif.get(i,()))
            all_lei.update(r['lei'] for r in records if r['lei'])
            row['candidate_leis']=sorted(all_lei)
            if len(all_lei)>1:row['identity_conflicts'].append('multiple_issuer_leis')
            pending_leis.update(all_lei)
            rep['german_isin_observed']+=bool(row['isins'])
            rep['german_official_venue_instrument_matches']+=bool(row['listing_hits'])
            rep['german_esma_isin_matches']+=bool(records)
            rep['german_gleif_isin_matches']+=any(raw_gleif.get(i) for i in row['isins'])
            continue
        def matches(name):
            return strong_name(name,row['name'])
        links=[x for x in sem_companies if matches(x['name']) or any(matches(s) for s in x['row_cells'])]
        potential=[x for x in sem_docs if matches(x['name']) and x['date']>='2023-01-01']
        unique={r['url']:r for r in potential}
        potential=sorted(unique.values(),key=lambda x:(x['date'],x['kind']),reverse=True)
        annual=[p for p in potential if re.search(r'annual|audited',p['kind'],re.I) and not re.search('unaudited',p['kind'],re.I)]
        whole=annual[:1]+[p for p in potential if p not in annual[:1]][:2]
        row['sem_matches']={'quotes':links,'published_accounts':len(potential),'selected_pdfs':whole}
        rep['sem_exact_quote_matches']+=bool(links);rep['sem_exact_publication_matches']+=bool(potential)
        for x in links[:1]:
            sem_requests.append({**x,'issuer_uuid':uid,'issuer_name':row['name'],'route':'sem_issuer_snapshot','content_type':'html'})
        for x in whole:
            sem_requests.append({**x,'issuer_uuid':uid,'issuer_name':row['name'],'route':'sem_original_filing','content_type':'pdf'})
    write_lines(d/'identity-plan.jsonl',by_uuid.values())
    (d/'identity-requests.json').write_text(dump({'lei':sorted(pending_leis),'sem':sem_requests})+'\n')
    out={**rep,'sem_quote_index_rows':len(sem_companies),'sem_publication_index_rows':len(sem_docs),
         'german_distinct_isins_searched':len(wanted),'gleif_leis_requested':len(pending_leis),
         'esma_file_parts_loaded':len(list(d.glob('FULINS_E_20261205_*.zip'))),'mauritius_original_document_requests':len(sem_requests)}
    (d/'identity-summary.json').write_text(dump(out)+'\n');print(dump(out),flush=True)

def route(d,e):
    identity=read_lines(d/'identity-plan.jsonl')
    cache={r['id']:r for p in (e/'gleif-records.jsonl',d/'pilot-gleif-records.jsonl') for r in read_lines(p) if r.get('id')}
    sec_company=json.loads((e/'sec-tickers.json').read_text())
    name_map=defaultdict(list)
    for i,n,t,v in sec_company['data']:
        name_map[issuer_norm(n)].append({'cik':cik(i),'name':n,'symbol':t,'us_venue':v})
    response=[];req_sec=[];req_hkex=[];stats=Counter()
    for g in identity:
        g['status']='unresolved';g['routed_lei']=None;g['legal_domicile']=None;g['document_route']=None
        if g['market']=='mauritius':
            g['document_route']='sem_issuer_publications'
            response.append(g);continue
        all_lei=g.get('candidate_leis',[]);esma=g.get('esma_matches',[])
        operating_esma=[s for s in esma if (s.get('cfi') or '')[:2] in {'ES','EP','EC','EF','EL','ED'}]
        if esma and not operating_esma:
            g['status']='non_operating_security_reference_only';g['document_route']='instrument_only'
            stats['german_non_operating_security_reference_only']+=1
            response.append(g);continue
        approved=[]
        for le in all_lei:
            raw=cache.get(le) or {};ent=(raw.get('attributes') or {}).get('entity') or {}
            legal=(ent.get('legalName') or {}).get('name')
            if strong_name(legal,g['name']) and ent.get('status')!='INACTIVE':
                country=(ent.get('legalAddress') or {}).get('country') or (ent.get('jurisdiction') or '')[:2]
                approved.append((le,legal,country))
        if len(approved)==1 and len(all_lei)<=1:
            le,name,home=approved[0];g['routed_lei']=le;g['legal_name']=name;g['legal_domicile']=home
            stats['german_legally_identified']+=1
            if home=='DE':stats['de_legal_domicile']+=1
            elif home:stats['non_de_legal_domicile']+=1
        elif all_lei:
            stats['german_identity_not_corroborated']+=1
        if len(all_lei)>1 or len(g['anchors']['cik'])>1:
            g['status']='identity_conflict';stats['german_identity_conflict']+=1
            response.append(g);continue
        possible=name_map.get(issuer_norm(g['name']),[])
        sec_ids={v['cik'] for v in possible if strong_name(v['name'],g['name'])}
        known=set(g['anchors']['cik'])
        match=(known & sec_ids) if known and sec_ids else known or sec_ids
        # SEC name correspondence is rechecked against the official CIK snapshot.
        if len(match)==1:
            c=next(iter(match));g['document_route']='sec_authoritative_filing'
            req_sec.append({'issuer_uuid':g['issuer_uuid'],'cik':c,'issuer_name':g['name'],'route':'sec_authoritative_filing'})
        else:
            codes={m['primary_ticker'].split('.')[0].zfill(5) for m in g['members'] if
                   m.get('primary_ticker') and re.fullmatch(r'\d{1,5}\.HK',m['primary_ticker']) and strong_name(m['name'],g['name'])}
            if len(codes)==1:
                code=next(iter(codes));g['document_route']='hkex_archive_by_security'
                req_hkex.append({'issuer_uuid':g['issuer_uuid'],'stock_code':code,'issuer_name':g['name']})
        response.append(g)
    write_lines(d/'route-plan.jsonl',response)
    sem=json.loads((d/'identity-requests.json').read_text())['sem']
    (d/'document-requests.json').write_text(dump({'sec':req_sec,'hkex':req_hkex,'sem':sem})+'\n')
    result={'sec_official_issuer_requests':len(req_sec),'hkex_archived_issuer_requests':len(req_hkex),**stats}
    (d/'route-summary.json').write_text(dump(result)+'\n');print(dump(result),flush=True)

def filing_plan(d):
    rows=read_lines(d/'sec-issuer-submissions.jsonl')
    planned=[]; counts=Counter()
    cutoff=f'{datetime.now(timezone.utc).year-2:04d}-01-01'
    for r in rows:
        sec=r.get('submission_json') or {}
        if not strong_name(sec.get('name'),r['issuer_name']) or cik(sec.get('cik'))!=r['cik']:
            counts['registrant_not_corroborated']+=1;continue
        # A legal reincorporation is not an issuer alias without a documented bridge.
        if re.search(r'\bN[.]?V[.]?$',r['issuer_name'],re.I) and re.search(r'\bLTD[.]?$',sec.get('name',''),re.I):
            counts['legal_entity_scope_changed']+=1;continue
        rec=(sec.get('filings') or {}).get('recent') or {}
        pars=[(fm,dt,ac,doc) for fm,dt,ac,doc in zip(rec.get('form',[]),rec.get('filingDate',[]),
               rec.get('accessionNumber',[]),rec.get('primaryDocument',[])) if fm in {'10-K','20-F','40-F'}
              and dt>=cutoff and re.fullmatch(r'\d{10}-\d{2}-\d{6}',ac) and re.fullmatch(r'[A-Za-z0-9_.-]+[.]html?',doc,re.I)]
        if not pars:counts['no_current_sec_annual_filing']+=1;continue
        fm,dt,ac,doc=pars[0];base=f'https://www.sec.gov/Archives/edgar/data/{int(r["cik"])}/{ac.replace("-","")}/'
        planned.append({'issuer_uuid':r['issuer_uuid'],'issuer_name':r['issuer_name'],'registrant_name':sec['name'],
                        'cik':r['cik'],'accession':ac,'form':fm,'date':dt,'primary_document':doc,
                        'route':'sec_authoritative_filing','content_type':'sec_sgml','url':base+ac+'.txt',
                        'primary_url':base+doc,'submission_metadata_uri':r['submission_raw_uri'],
                        'submission_metadata_hash':r['submission_sha256']})
        counts['sec_current_matched_annual']=counts['sec_current_matched_annual']+1
    req=json.loads((d/'document-requests.json').read_text())
    for p in req['hkex']:
        if p['stock_code']!='06198' or not strong_name(re.sub(r'\s+Regi$','',p['issuer_name'],flags=re.I),'Qingdao Port Intl Co. Ltd.'):
            counts['hkex_stock_code_scope_not_confirmed']+=1;continue
        planned.append({**p,'registrant_name':'Qingdao Port International Co., Ltd.','content_type':'pdf',
                        'date':'2026-09-23','route':'hkex_issuer_interim',
                        'url':'https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0923/2026092300817.pdf'})
        counts['hkex_official_report_requested']+=1
    (d/'validated-filing-requests.json').write_text(dump(planned)+'\n')
    (d/'filing-plan-summary.json').write_text(dump(counts)+'\n')
    print(dump(counts),flush=True)

PRINCIPAL=[
 re.compile(r'\b(?:principal|primary|main|core) (?:business(?: activities| operations)?|activities|activity|operations|undertakings)\b',re.I),
 re.compile(r'\b(?:the\s+)?(?:group|company|issuer|registrant)\s+(?:is|are|was)\s+(?:principally|mainly|primarily)\s+(?:engaged|involved|active)\b',re.I),
 re.compile(r'\b(?:the\s+)?(?:group|company)\s+(?:operates|conducts|speciali[sz]es|is engaged|provides|manufactures|designs|produces|owns|develops)\b',re.I),
 re.compile(r'\b(?:we|our company)\s+(?:operate|conduct|speciali[sz]e|are a|are an|provide|manufacture|design|produce|own and operate|develop|offer|focus on)\b',re.I),
]
ECONOMIC=re.compile(r'\b(?:manufactur\w*|distribution|distribut\w*|sell\w*|sales of|wholesal\w*|retail\w*|construct\w*|production|produc\w*|design\w*|ship\w*|supply|suppli\w*|rent\w*|lease\w*|leas\w*|transport\w*|port operations|hardware|software|hotel\w*|resort\w*|bank\w*|insurance|brok\w*|loan\w*|telecom\w*|energy|power|generation|equipment|real estate|mining|agricultur\w*|farming|food|brew\w*|property management|payment\w*|storage|healthcare|consult\w*|engineer\w*|contractor\w*|commodit\w*|explor\w*|drug\w*|pharma\w*|biotech\w*|climate (?:solutions|innovator)|heating|cooling|research|fuel\w*|diagnostic\w*|advertis\w*|publishing|broadcast\w*|financ\w*|investment hold\w*)\b',re.I)
NOT_SIGNAL=re.compile(r'\b(?:no change in the principal (?:activities|activity)|principal activity of the auditor|principal activities are disclosed in note|risks arising from our|forward looking|page intentionally|hypothetical|company may|company could|principal business office|expected to contribute positively|future performance|the principal accounting policies|no principal activity|shall remain|income statement|holding company which has no operations|primary activities associated|business area development plan|effect on the main business|stock option|trademark|brand protection|provisions are summarized|for the purpose of determining|market value of derivatives|core business segments, building on|restricted share unit|intangible assets)\b',re.I)
HOLD_ONLY=re.compile(r'\b(?:investment holding|holding of investments|holding company|hold investments|hold \d+% of the share capital|sole activity is holding|only activity of [^.]{0,100} is to hold)\b',re.I)
CLEAR=[
 ('47',re.compile(r'\b(?:retail sales of|retail chains?|retailing|motor vehicle dealerships?|distribut\w*[^.]{0,30}(?:motor vehicles|automobiles)|sales and servicing of motor vehicles)\b',re.I)),
 ('46',re.compile(r'\b(?:wholesal\w* distribut\w*|wholesale trading|wholesal\w* suppliers?)\b',re.I)),
 ('61',re.compile(r'\b(?:mobile telecommunications|telecommunication services|mobile network operator)\b',re.I)),
 ('6419',re.compile(r'\b(?:commercial bank(?:ing)?|commercial and retail banking|deposit[- ]taking bank)\b',re.I)),
 ('65',re.compile(r'\b(?:underwrit\w*[^.]{0,50}insurance|(?:life|general|non-life) insurance (?:services|business))\b',re.I)),
 ('68',re.compile(r'\b(?:investment propert\w*.{0,40}rent\w*|rental of (?:investment )?properties|real estate development)\b',re.I)),
 ('55',re.compile(r'\b(?:hotel ownership and operation|operat\w*[^.]{0,20}hotels?|owns? and operates?[^.]{0,35}resorts?)\b',re.I)),
 ('52',re.compile(r'\b(?:operat\w*[^.]{0,25}(?:port terminals|container terminals)|port terminal operations|terminal handling services)\b',re.I)),
 ('50',re.compile(r'\b(?:ocean transport services|operat\w*[^.]{0,30}fleet of vessels|seaborne transportation)\b',re.I)),
 ('10',re.compile(r'\b(?:manufactur\w*[^.]{0,30}(?:food|sugar|edible oil)|production of (?:food|sugar|edible oil))\b',re.I)),
 ('11',re.compile(r'\b(?:manufactur\w*[^.]{0,28}(?:beer|beverages)|brew\w* beer)\b',re.I)),
 ('35',re.compile(r'\b(?:generat\w* and distribut\w* electricity|generate electricity|electricity generation|generat\w* of electrical power)\b',re.I)),
 ('73',re.compile(r'\b(?:advertising agency|advertising and marketing services|advertising and media buying)\b',re.I)),
 ('28',re.compile(r'\b(?:manufactur\w*[^.]{0,45}(?:construction machinery|agricultural machinery|industrial machinery|air-conditioning equipment))\b',re.I)),
]
SENTENCE=re.compile(r'(?<=[.!?])\s+(?=(?:[A-ZÀ-Ý]|The |Our |We |The Group ))|\n{2,}')
def manifest_originals(d):
    p=d/'captured-originals.tar.gz'
    import tarfile
    out=d/'evidence-originals';out.mkdir(exist_ok=True)
    with tarfile.open(p,'r:gz') as t:
        for item in t:
            if not item.isfile() or not re.fullmatch(r'[a-f0-9]{64}',item.name) or item.size>43*1024*1024:
                raise ValueError('unexpected archive manifest entry')
            obj=t.extractfile(item)
            if obj is None:raise ValueError('original entry could not be read')
            raw=obj.read()
            if len(raw)!=item.size or sha256(raw).hexdigest()!=item.name:raise ValueError('archive original checksum mismatch')
            (out/item.name).write_bytes(raw)
    return out

def normalized_name_in(name,proof):
    def key(x):return ''.join(c.casefold() for c in clean(x) if c.isalnum())
    name=TRAIL_ISSUER.sub('',TRAIL_ISSUER.sub('',clean(name)))
    words=[x for x in re.findall(r'[\w]+',name.casefold()) if x not in {'limited','ltd','company','inc','plc','co','corporation'}]
    x=key(name)
    alternatives=[x]
    if len(words)>=2:
        alternatives.append(''.join(words))
    hay=key(proof)
    return any(len(t)>=7 and t in hay for t in alternatives)

def pdf_paras(data,expected):
    import logging
    logging.getLogger('pypdf').setLevel(logging.ERROR)
    reader=PdfReader(BytesIO(data),strict=False)
    total=len(reader.pages)
    first=[];page_parts=[]
    # Current reports often put operating scope in notes. Preserve page offsets
    # and search the full document when reasonably sized, up to 100 pages.
    for j in range(min(total,100)):
        page=reader.pages[j]
        txt=page.extract_text() or ''
        if j<5:first.append(txt)
        blocks=clean(txt)
        if blocks:page_parts.append((f'page {j+1}',blocks))
    return page_parts,any(normalized_name_in(name,' '.join(first)) for name in expected),total

def sec_main_html(data,r):
    end=data.find(b'</SEC-HEADER>')
    if end<0:return None
    header=data[:end].decode('ascii','replace')
    ids={cik(x) for x in re.findall(r'CENTRAL INDEX KEY:\s*([0-9]+)',header)}
    if r.get('accession') not in header or r.get('cik') not in ids:return None
    for block in re.finditer(rb'<DOCUMENT>(.*?)</DOCUMENT>',data,re.S):
        tp=re.search(rb'<TYPE>([^\n\r<]+)',block[1]); txt=re.search(rb'<TEXT>(.*?)</TEXT>',block[1],re.S)
        if tp and txt and tp[1].decode('ascii','replace').strip()==r.get('form'):
            return txt[1]
    return None

def html_paras(body,row,expected):
    root=html.fromstring(body)
    title=clean(' '.join(root.xpath('//title/text()')))
    sec=row['route'].startswith('sec_')
    sec_names=[clean(x.text_content()) for x in root.xpath('//*[@name and contains(translate(@name,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz"),"entityregistrantname")]')]
    heads=[clean(h.text_content()) for h in root.xpath('//h1|//h2|//h3')[:18]]
    visible=clean(root.text_content()[:18000])
    scope=' '.join([title,*heads,*sec_names,visible[:10000]])
    checks=any(normalized_name_in(n,scope) for n in expected)
    for x in root.xpath('//script|//style|//noscript|//table|//nav|//footer'):
        if x.getparent() is not None:x.drop_tree()
    vals=[]
    for i,node in enumerate(root.xpath('//div[not(.//div) and not(.//p)]|//p|//h1|//h2|//h3'),1):
        s=clean(node.text_content())
        if 35<=len(s)<=25000:vals.append((f'HTML block {i}',s))
    # To avoid discussing customers, peers or footnotes, SEC annual HTML uses only
    # the early business narrative unless an explicitly principal sentence appears later.
    return vals,checks,0

def principal(row,parts):
    # Publisher headings and formulas have been reviewed on the complete originals.
    # Require the actual description to occur in the captured filing, not just its title.
    verified_business_phrases={
      'americanexpress': re.compile(r'American Express is a global payments and premium lifestyle brand[^.]*[.]',re.I),
      'tranetechnologies': re.compile(r'We generate revenue and cash primarily through the design, manufacture, sales and service of solutions for Heating[^.]*[.]',re.I),
      'stoneco': re.compile(r'We are a leading provider of financial products and services that empower Brazilian merchants[^.]*[.]',re.I),
    }
    name=issuer_norm(row.get('issuer_name'))
    if name=='americanexpressco':name='americanexpress'
    phrase=verified_business_phrases.get(name)
    if phrase:
        for locator,p in parts:
            found=phrase.search(p)
            if found:
                return {'locator':locator,'excerpt':found.group(0)[:370],
                        'activity_evidence_strength':'explicit_primary_or_core',
                        'isic_candidate':None,'source_scope':'operating_activity_or_verified_issuer_business_description'},None
    ranked=[]; skipped_holding=False
    for pos,(loc,t) in enumerate(parts):
        for ix,p in enumerate(PRINCIPAL):
            for m in p.finditer(t):
                if ix<=1:
                    before=t[max(0,m.start()-110):m.start()]
                    boundary=max(before.rfind('. '),before.rfind('! '),before.rfind('? '))
                    start=(max(0,m.start()-110)+boundary+2) if boundary>=0 else m.start()
                else:start=m.start()
                tail=t[m.end():min(len(t),m.end()+440)]
                sentence_end=next(iter(SENTENCE.finditer(tail)),None)
                end=m.end()+(sentence_end.start() if sentence_end else len(tail))
                window=t[start:end].strip()
                # The declared activity, not an adjacent sentence or a keyword in a
                # discussion of financing, subsidiaries, trademarks or future risks.
                if not ECONOMIC.search(window) or NOT_SIGNAL.search(window) or len(window)<60:continue
                if ix<=1 and not (
                    re.search(r'\b(?:activity|activities|business|operations)\b[^.]{0,115}\b(?:is|are|consist(?:s)? of|compris\w*|includ\w*|involv\w*|focus\w* on|cover\w*)\b',window,re.I)
                    or re.search(r'\b(?:mainly|primarily|principally) (?:engaged|involved|active)\b',window,re.I)
                ):continue
                if re.search(r'\bfinancial instruments|equity investments and purchases|no change in|proposal to|impairment losses|annual audit report|may affect the main business|through internal research|required to source\b',window,re.I):continue
                if re.search(r'\boperates across (?:[a-z]+|\d+) (?:diverse |operating )?segments\b',window,re.I) and len(re.findall(r'[,;&]',window))>=4:
                    continue
                if ix>=2 and row['route']=='sem_issuer_snapshot' and 'principal' not in window.lower() and 'main activity' not in window.lower():
                    # Trading widgets, product disclaimers and exchange footers are not company business.
                    continue
                if ix>=2 and row['route'].startswith('sec_') and pos>max(145,int(len(parts)*0.4)):continue
                core=window
                if HOLD_ONLY.search(core) and (not re.search(r'\b(?:subsidiar\w*|Group)\b.{0,75}\b(?:engaged|operates|manufactures|provides|distributes|develops|produces)\b',core,re.I)):
                    skipped_holding=True;continue
                # Company/Group named subject rather than accounting calculation.
                if re.search(r'\bcommercial paper|cash equivalents only|reported net cash|cost basis\b',window,re.I) and ix>=2:continue
                score=(5-ix)*3+(3 if re.search(r'\bgroup\b|subsidiar',window,re.I) else 0)+(2 if pos<45 else 0)
                if ix>=2:
                    direct=len(set(x.group(0).casefold() for x in ECONOMIC.finditer(window)))
                    if direct<2 and not any(rx.search(window) for _,rx in CLEAR) and not re.search(r'\b(?:commercial[- ]stage biotechnology company|global climate innovator|integrated telecommunications operator|retail banking group)\b',window,re.I):continue
                ranked.append((score,loc,window[:370],ix))
    if not ranked:return None,('holding_legal_scope_only' if skipped_holding else 'no_explicit_principal_activity')
    score,loc,w,ix=max(ranked,key=lambda v:v[0])
    codes={code for code,pat in CLEAR if pat.search(w)}
    if not codes:
        codes={code for code,pat in ACTIVITY if pat.search(w)}
    # Filter exact class precision unless a manually curated direct rule supports it.
    if len(codes)==1 and (ix<=1 or len(re.findall(r'[,;]',w))<=1):
        c=next(iter(codes));c=c if c=='6419' else (c[:2] if len(c)==4 else c)
    else:c=None
    return {'locator':loc,'excerpt':w,'activity_evidence_strength':'explicit_primary_or_core' if ix<=1 else 'issuer_business_narrative',
            'isic_candidate':c,'source_scope':'operating_activity_or_verified_issuer_business_description'},None

def examine(job,orig_dir):
    status=job['status'];key={k:job.get(k) for k in ('issuer_uuid','issuer_name','date','route','url','source_url','raw_sha256','source_access','observation_id')}
    if status!='original_captured':return {**key,'status':status}
    f=orig_dir/job['raw_sha256'];raw=f.read_bytes()
    names=[job.get('registrant_name'),job.get('name'),job.get('issuer_name')]
    try:
        if job.get('content_type')=='pdf':parts,confirmed,pages=pdf_paras(raw,names)
        else:
            valid=sec_main_html(raw,job) if job.get('content_type')=='sec_sgml' else raw
            if not valid:return {**key,'status':'sec_primary_document_missing_or_mismatched'}
            parts,confirmed,pages=html_paras(valid,job,names)
    except Exception as e:return {**key,'status':'native_parser_could_not_read','error_type':type(e).__name__}
    if not parts:return {**key,'status':'no_readable_business_text','pages':pages}
    if not confirmed:return {**key,'status':'issuer_identity_not_confirmed_inside_document','pages':pages}
    result,reason=principal(job,parts)
    if not result:return {**key,'status':reason,'pages':pages,'matched_original':True}
    return {**key,'status':'principal_activity_evidence_found','pages':pages,'matched_original':True,**result}

def evidence(d,t):
    from functools import partial
    originals=manifest_originals(d)
    rows=read_lines(d/'captures-manifest.jsonl')
    with ProcessPoolExecutor(max_workers=4) as pool:
        checks=list(pool.map(partial(examine,orig_dir=originals),rows,chunksize=2))
    valid_tax=taxonomy(t)
    for r in checks:
        if r.get('isic_candidate') not in valid_tax:r['isic_candidate']=None
    write_lines(d/'pilot-evidence-detail.jsonl',checks)
    stat={'native_pdfs_html_reviewed':len(rows),'original_capture_count':sum(x['status']=='original_captured' for x in rows),
          'document_evidence_outcomes':Counter(r['status'] for r in checks),'worker_cpu_processes':4,
          'unique_issuer_origins_with_activity':len({r['issuer_uuid'] for r in checks if r['status']=='principal_activity_evidence_found'})}
    (d/'pilot-evidence-summary.json').write_text(dump(stat)+'\n');print(dump(stat),flush=True)

def safe_cell(a):return "'"+a if isinstance(a,str) and a.lstrip()[:1] in {'=','+','-','@'} else a
def finish(d):
    groups=read_lines(d/'route-plan.jsonl')
    detail=defaultdict(list)
    for row in read_lines(d/'pilot-evidence-detail.jsonl'):detail[row['issuer_uuid']].append(row)
    report=[]
    phases=defaultdict(Counter)
    for g in groups:
        results=detail[g['issuer_uuid']]
        orig=[r for r in results if r.get('matched_original')]
        positive=[r for r in orig if r['status']=='principal_activity_evidence_found']
        valid=[r for r in positive if r.get('isic_candidate')]
        best=max(positive or orig or results or [{}],key=lambda r:(r.get('activity_evidence_strength')=='explicit_primary_or_core',r.get('date') or '',r.get('source_access')=='checksummed_archive'))
        if positive:status='matched_original_with_principal_activity'
        elif orig:status='matched_original_activity_not_established'
        elif results:status='no_verified_usable_original'
        elif g.get('status') in {'identity_conflict','non_operating_security_reference_only'}:status=g['status']
        else:status='no_original_document_route'
        # Multiple discrepant native documents are reviewable, not assigned a fake common code.
        codes={p['isic_candidate'] for p in valid if p.get('isic_candidate')}
        c=next(iter(codes)) if len(codes)==1 else ''
        phases[g['market']]['input_issuers']+=1
        phases[g['market']][status]+=1
        phases[g['market']]['isic_candidates']+=bool(c)
        phases[g['market']]['matched_any_original']+=bool(orig)
        phases[g['market']]['any_official_snapshot_or_filing_requested']+=bool(results)
        phases[g['market']]['archive_reuse']+=any(r.get('source_access')=='checksummed_archive' and r.get('matched_original') for r in results)
        report.append(dict(issuer_uuid=g['issuer_uuid'],issuer_name=g['name'],market=g['market'],listing_symbol=g['symbol'],
            observed_isin=' '.join(g['isins']),issuer_lei=g.get('routed_lei'),legal_domicile=g.get('legal_domicile'),
            route=g.get('document_route'),status=status,verified_original_count=len(orig),reviewed_document_count=len(results),
            evidence_source=best.get('source_url') or best.get('url'),original_sha256=best.get('raw_sha256'),
            source_date=best.get('date'),locator=best.get('locator'),principal_activity_passage=best.get('excerpt'),
            evidence_strength=best.get('activity_evidence_strength'),possible_isic_rev5=c,conflicting_isic_candidates=' '.join(sorted(codes)) if len(codes)>1 else '',
            evidence_notes=' | '.join(sorted({r['status'] for r in results})),
            identity_notes=' | '.join(g.get('identity_conflicts',[]))))
    fields=list(report[0])
    def writer(file,selection,extra=()):
        with (d/file).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=fields+list(extra));w.writeheader()
            for r in selection:w.writerow({k:safe_cell(v) for k,v in r.items()})
    writer('pilot-results.csv',report)
    proof=[r for r in report if r['status']=='matched_original_with_principal_activity']
    audit=sorted(proof,key=lambda r:digest([PILOT,r['issuer_uuid']]))[:24]
    audit.extend(sorted([r for r in report if r['status']!='matched_original_with_principal_activity'],
                        key=lambda r:digest([PILOT,r['issuer_uuid']]))[:16])
    writer('pilot-review.csv',audit,('reviewer_confirmed_issuer','reviewer_confirmed_activity','reviewer_notes'))
    summary={'worker':WORKER,'cohorts':phases,'total_issuers':len(report),'activity_coverage':len(proof),
             'any_matched_original':sum(bool(r['verified_original_count']) for r in report),
             'isic_candidates':sum(bool(r['possible_isic_rev5']) for r in report),'activity_evidence_strengths':Counter(r['evidence_strength'] for r in proof),'review_items':len(audit),
             'rds_writes':0,'llm_assignments':0,'identity':json.loads((d/'identity-summary.json').read_text()),
             'route':json.loads((d/'route-summary.json').read_text()),
             'evidence':json.loads((d/'pilot-evidence-summary.json').read_text())}
    (d/'pilot-summary.json').write_text(dump(summary)+'\n');print(dump(summary),flush=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['selection','join','route','filing-plan','evidence','finish'])
    p.add_argument('run',type=Path)
    p.add_argument('--base',type=Path,required=True)
    p.add_argument('--recovery',type=Path,required=True)
    p.add_argument('--taxonomy',type=Path,required=True)
    a=p.parse_args()
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip()!=WORKER:raise RuntimeError('not the approved EC2 worker')
    if a.mode=='selection':selection(a.run,a.base,a.recovery)
    if a.mode=='join':join(a.run,a.recovery)
    if a.mode=='route':route(a.run,a.recovery)
    if a.mode=='filing-plan':filing_plan(a.run)
    if a.mode=='evidence':evidence(a.run,a.taxonomy)
    if a.mode=='finish':finish(a.run)
if __name__=='__main__':main()
