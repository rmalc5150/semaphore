"""Comparable second-pass German venue and Mauritius full-report pilot."""
import argparse
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from functools import partial
from hashlib import sha256
import json,re
from pathlib import Path
from urllib.parse import urljoin,urlsplit,urlunsplit,unquote
from zipfile import ZipFile
from xml.etree.ElementTree import iterparse

from lxml import html
from pypdf import PdfReader

from issuer_market_evidence_pilot import (
    WORKER,PILOT,FIRDS_DATE,GERMAN,SEM,clean,isin,lei,cik,read_csv,read_lines,write_lines,
    dump,digest,issuer_norm,strong_name,examine,normalized_name_in,safe_cell,
)
VENUE_OPERATORS={'MU':{'XMUN'},'DU':{'XDUS'},'HM':{'XHAM'},'HA':{'XHAN'},'STU':{'XSTU'},'F':{'XFRA'},'BE':{'XBER'},'XETRA':{'XETR'}}
VENUE_FILES={'hm-kursblatt.pdf':'HM','ha-kursblatt.pdf':'HA','du-kursblatt.pdf':'DU'}
EQUITY_CLASS={'ES','EP','EC','EF','EL','ED'}
ABRIDGED=re.compile(r'\b(?:abridged|condensed|interim|preliminary|announcement|notice (?:of|to)|quarter(?:ly)?|summary financial|unabridged summary|unaudited|presentation|agendas?|agm|communiqu[eé])\b',re.I)
FULL_REPORT=re.compile(r'\b(?:(?:annual|integrated|integrated annual|annual integrated|annual financial|statutory|financial and sustainability)\s+reports?|(?:reports?|rapports?)\s+(?:annuels?|int[eé]gr[eé]s?)|annualreport|annual[-_]+reports?)\b',re.I)
BUSINESS_REVIEW=re.compile(r'\b(?:review of (?:the )?business|business (?:review|overview|model)|operating (?:review|and financial review)|about (?:the group|our business)|at a glance|rapport de gestion|business segments|management discussion|our business)\b',re.I)
INDICATORS=re.compile(r'\b(?:corporate governance|financial statements|directors[’\']? report|independent auditor|table of contents|chair(?:man|person)[’\']?s statement|group overview)\b',re.I)
URL_RE=re.compile(r'https?://[^\s<>"\]\[\(\)]+|\bwww[.][a-zA-Z0-9][^\s<>"\]\[\(\)]+',re.I)
GENERIC_DOMAINS={'www.stockexchangeofmauritius.com','stockexchangeofmauritius.com','mysem.stockexchangeofmauritius.com',
 'www.sec.gov','sec.gov','www.world-exchanges.org','world-exchanges.org','africanfinancials.com','www.africanfinancials.com',
 'www.pwc.com','pwc.com','www.ey.com','ey.com','kpmg.com','www.kpmg.com','www.bdo.mu','bdo.mu','www.bdo.global',
 'www.linkedin.com','linkedin.com','www.facebook.com','facebook.com','www.youtube.com','youtube.com','www.google.com','google.com',
 'www.fscmauritius.org','fscmauritius.org','www.govmu.org','govmu.org','www.ifrs.org','ifrs.org'}

def legal_key(name):
    s=clean(name)
    s=re.sub(r'(?:\s+(?:R?EGI?S?T?\.?|REG\.?|ORD\.?|SHS\.?|NEW|NA|N-A)|\s+DL\s*[-,. ]?\d+|\s+EO\s*[-,. ]?\d+|\s+O[.]?N[.]?)$', '',s,flags=re.I)
    s=re.sub(r'\b(?:registered|bearer|ordinary|common)\s+(?:shares|stock)\b.*$','',s,flags=re.I)
    s=re.sub(r'\s+\((?:publ|regd|registered)\)\s*$','',s,flags=re.I)
    for _ in range(3):
        s=re.sub(r'\s+\b(?:s[.]?a[.]?|n[.]?v[.]?|o[.]?y[.]?j[.]?|a[.]?g[.]?|s[.]?e[.]?|a[.]?b[.]?|plc|ltd|inc|limited|incorporated|corporation|corp|co|company|asa)\b[.\s]*$','',s,flags=re.I).strip()
    words=[w for w in re.findall(r'[^\W_]+',s.lower())]
    return ''.join(words) if len(''.join(words))>=6 else ''

def venue_map(d):
    p=d/'iso-mic.csv'
    rows=read_csv(p) if p.exists() else []
    ops={}
    for line in rows:
        m=line.get('MIC');o=line.get('OPERATING MIC')
        if m and o:ops[m]=o
    return {g:{*ops_list,*{m for m,o in ops.items() if o in ops_list}} for g,ops_list in VENUE_OPERATORS.items()}

def reverse_firds(old,targets,venues):
    nkw=defaultdict(list)
    for r in targets:
        for name in {r['name'],*(m['name'] for m in r['members'])}:
            if k:=legal_key(name):nkw[k].append(r)
    by_isin=defaultdict(list)
    hits=defaultdict(list)
    def local(t):return t.rsplit('}',1)[-1]
    for p in sorted(old.glob(f'FULINS_E_{FIRDS_DATE.replace("-","")}_*.zip')):
        with ZipFile(p) as z:
            for ze in z.infolist():
                if not ze.filename.endswith('.xml'):continue
                with z.open(ze) as f:
                    for _,e in iterparse(f,events=('end',)):
                        if local(e.tag)!='RefData':continue
                        fn=next((x for x in e if local(x.tag)=='FinInstrmGnlAttrbts'),None)
                        if fn is not None:
                            a={local(x.tag):clean(x.text) for x in fn}
                            cls=a.get('ClssfctnTp','')[:2]
                            if cls in EQUITY_CLASS:
                                security=isin(a.get('Id'))
                                issuer=next((lei(x.text) for x in e if local(x.tag)=='Issr'),None)
                                ven=next((x for x in e if local(x.tag)=='TradgVnRltdAttrbts'),None)
                                market=next((clean(x.text) for x in ven if local(x.tag)=='Id'),None) if ven is not None else None
                                termination=next((clean(x.text) for x in ven if local(x.tag)=='TermntnDt'),None) if ven is not None else None
                                if security and issuer and market and (not termination or termination[:10]>=FIRDS_DATE):
                                    native={'isin':security,'issuer_lei':issuer,'native_name':a.get('FullNm'),'mic':market,'cfi':a.get('ClssfctnTp'),
                                            'evidence_uri':'https://firds.esma.europa.eu/firds/'+p.name,
                                            'source':'ESMA_FIRDS_official_equity_reference'}
                                    exist=by_isin[security]
                                    if len(exist)<24 and native not in exist:exist.append(native)
                                    keys={legal_key(a.get('FullNm')),legal_key(a.get('ShrtNm'))}
                                    for k in keys-{''}:
                                        for r in nkw.get(k,()):
                                            if market not in venues[r['venue']]:continue
                                            if k!=legal_key(r['name']):
                                                # A name on another alias in an imported group is not enough.
                                                continue
                                            own=hits[r['issuer_uuid']]
                                            if native not in own:own.append(native)
                        e.clear()
    return hits,by_isin

def rank_bulletin(pdf,venue,targets,url):
    import logging
    logging.getLogger('pypdf').setLevel(logging.ERROR)
    rows={legal_key(t['name']):t for t in targets if t['venue']==venue and legal_key(t['name'])}
    found=defaultdict(list)
    if not rows:return found
    try:
        doc=PdfReader(pdf,strict=False)
        for i,page in enumerate(doc.pages,1):
            content=page.extract_text(extraction_mode='layout') or ''
            for line in content.splitlines():
                match=re.search(r'\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b',line)
                if not match:continue
                sid=isin(match.group(0));before=line[:match.start()].strip(' *.0123456789')
                mark=legal_key(before)
                if not sid or mark not in rows:continue
                g=rows[mark]; item={'isin':sid,'native_name':before,'evidence_uri':url,'page':i,'source':'venue_official_quote_bulletin','venue':venue}
                if item not in found[g['issuer_uuid']]:found[g['issuer_uuid']].append(item)
    except Exception:pass
    return dict(found)

def issuer_url(text):
    s=clean(text).rstrip('.,:;!')
    if s.startswith('www.'):s='https://'+s
    if s.startswith('http://'):s='https://'+s[7:]
    try:
        p=urlsplit(s)
        if p.scheme!='https' or not p.hostname or '.' not in p.hostname or p.username or p.password or p.port not in (443,None):return ''
    except ValueError:return ''
    if p.hostname in GENERIC_DOMAINS:return ''
    if re.search(r'google|facebook|linkedin|cdn[.]|example[.]|wikipedia|iana[.]|pwc[.]|deloitte[.]|annualreports[.]|richerfin|youtube|stockanalysis',p.hostname,re.I):return ''
    return urlunsplit((p.scheme,p.netloc,p.path or '/',p.query,''))

def public_report_link(text,u):
    s=clean(text).replace('_',' ')+' '+unquote(urlsplit(u).path).replace('_',' ').replace('-',' ')
    return bool(FULL_REPORT.search(s) and not ABRIDGED.search(s) and re.search(r'20(?:23|24|25|26)\b',s))

def scan_filing_urls(item,old):
    """Extract company-published website and full-report pointers from matched originals."""
    p=old/'evidence-originals'/item['raw_sha256']
    if not p.is_file():return []
    seed=[];previous=None
    if item.get('content_type')=='pdf':
        import logging
        logging.getLogger('pypdf').setLevel(logging.ERROR)
        try:
            pdf=PdfReader(p,strict=False); pages=len(pdf.pages)
            ids=sorted({*range(min(pages,3)),max(0,pages-1)})
            for i in ids:
                page=pdf.pages[i];s=page.extract_text() or ''
                for m in URL_RE.finditer(s):
                    u=issuer_url(m.group(0))
                    if not u:continue
                    around=clean(s[max(0,m.start()-180):m.end()+40])
                    assoc=bool(re.search(r"(?i)(?:company|issuer|group|our)[’'s ]{0,3}\s+website|available on (?:our|the company|the group)|annual report",around))
                    if assoc:
                        seed.append({'url':u,'source_evidence':item['source_url'],'source_kind':'issuer_document_website_pointer','location':f'page {i+1}'})
                for annotation in page.get('/Annots') or []:
                    a=annotation.get_object().get('/A') or {}
                    if not isinstance(a,dict):continue
                    u=issuer_url(str(a.get('/URI') or ''))
                    if u and public_report_link('',u):
                        seed.append({'url':u,'source_evidence':item['source_url'],'source_kind':'issuer_document_annual_report_link','location':f'page {i+1}'})
        except Exception:pass
    return item['issuer_uuid'],seed

def first_plan(d,old,recovery):
    cohort=read_lines(old/'cohort.jsonl')
    base=read_csv(old/'pilot-results.csv')
    before={r['issuer_uuid']:r for r in base}
    if len(cohort)!=214 or len(before)!=214 or {g['issuer_uuid'] for g in cohort}!=set(before):raise ValueError('pilot cohort changed')
    targets=[r for r in cohort if r['market']=='german_venue']
    v=venue_map(d)
    pdf_hits=defaultdict(list)
    receipts=json.loads((d/'venue-publication-receipts.json').read_text())
    with ProcessPoolExecutor(max_workers=3) as pool:
        jobs=[pool.submit(rank_bulletin,d/f,short,targets,receipts[f]['url']) for f,short in VENUE_FILES.items() if (d/f).exists()]
        reversal,by_isin=reverse_firds(old,targets,v)
        for job in jobs:
            for k,items in job.result().items():pdf_hits[k].extend(items)
    by_id={g['issuer_uuid']:g for g in read_lines(old/'route-plan.jsonl')}
    matches=[]; lei_req=set()
    for row in targets:
        uid=row['issuer_uuid']
        new=reversal.get(uid,[])[:]+pdf_hits.get(uid,[])[:]
        expanded=[]
        for m in new:
            expanded.append(m)
            if m.get('issuer_lei'):continue
            explicit=[x for x in by_isin.get(m['isin'],[]) if x['mic'] in v[row['venue']] and legal_key(x['native_name'])==legal_key(row['name'])]
            for z in explicit:
                if z not in expanded:expanded.append(z)
        candidates={z['issuer_lei'] for z in expanded if z.get('issuer_lei')}
        candidates.update(by_id[uid].get('candidate_leis',[]))
        if len(candidates)==1:lei_req.update(candidates)
        matches.append({'issuer_uuid':uid,'name':row['name'],'symbol':row['symbol'],'venue':row['venue'],
                        'before_isin':by_id[uid].get('isins',[]),'prior_verified_lei':by_id[uid].get('routed_lei'),
                        'matches':expanded,'candidate_leis':sorted(candidates)})
    # Use the frozen original EODHD records only as website discovery pointers.
    import pyarrow.parquet as pq
    payloads={x['provider_symbol']:json.loads(x['general_json']) for x in pq.read_table(
        recovery/'company_profiles.parquet',columns=['provider_symbol','general_json']).to_pylist()}
    mauri={g['issuer_uuid']:g for g in cohort if g['market']=='mauritius'}
    annual_seeds=defaultdict(list);captured=[item for item in read_lines(old/'captures-manifest.jsonl') if
                                            item['issuer_uuid'] in mauri and item['status']=='original_captured']
    with ProcessPoolExecutor(max_workers=4) as p:
        for uid,items in p.map(partial(scan_filing_urls,old=old),captured,chunksize=4):
            annual_seeds[uid].extend(items)
    for uid,g in mauri.items():
        for m in g['members']:
            r=payloads.get(m['provider_symbol'],{})
            if not strong_name(r.get('Name'),g['name']):continue
            u=issuer_url(r.get('WebURL') or '')
            if u:annual_seeds[uid].append({'url':u,'source_evidence':m['evidence_uri'],'source_kind':'issuer_url_in_eodhd_native_profile'})
    # Direct report PDFs indexed by the exchange can be recognized from the title or link.
    for filename in ('sem-announcements-official.html','sem-announcements-dem.html'):
        if not (d/filename).exists():continue
        h=html.fromstring((d/filename).read_bytes())
        n=0
        for a in h.xpath('//a[@href]'):
            u=urljoin(SEM,a.get('href',''))
            if not public_report_link(a.text_content(),u):continue
            if urlsplit(u).hostname not in {'stockexchangeofmauritius.com','www.stockexchangeofmauritius.com'}:continue
            if not urlsplit(u).path.lower().endswith('.pdf'):continue
            text=clean(a.text_content())
            for uid,g in mauri.items():
                if legal_key(g['name']) and legal_key(g['name']) in legal_key(text):
                    annual_seeds[uid].append({'url':u,'source_evidence':filename,'source_kind':'sem_annual_report_link'})
                    n+=1
    # Independently identified official report URLs can be audited separately from
    # the scalable website/link-discovery route.
    seed_file=d/'reviewed-issuer-report-seeds.json'
    if seed_file.is_file():
        facts=json.loads(seed_file.read_text())
        for r in facts:
            for uid,g in mauri.items():
                if strong_name(g['name'],r['issuer_name']):
                    annual_seeds[uid].append({'url':r['url'],'source_evidence':r['url'],'source_kind':'public_official_issuer_discovery'})
    chosen=[]
    for uid,items in annual_seeds.items():
        unique={r['url']:r for r in items}
        for item in sorted(unique.values(),key=lambda q:(not public_report_link('',q['url']),q['url']))[:4]:
            chosen.append({**item,'issuer_uuid':uid,'issuer_name':mauri[uid]['name']})
    write_lines(d/'venue-identifier-matches.jsonl',matches)
    (d/'new-lei-requests.json').write_text(dump(sorted(lei_req))+'\n')
    (d/'mauritius-discovery-requests.json').write_text(dump(chosen)+'\n')
    summary={'same_cohort_count':len(cohort),'german_rows_with_venue_specific_identifier_hits':sum(bool(r['matches']) for r in matches),
       'german_rows_with_potential_new_isins':sum(bool({m['isin'] for m in r['matches']}-set(r['before_isin'])) for r in matches),
       'german_unique_lei_requests':len(lei_req),'mauritius_issuer_sources_with_report_or_website_pointer':len({r['issuer_uuid'] for r in chosen}),
       'mauritius_discovery_requests':len(chosen),'source_types':Counter(r['source_kind'] for r in chosen),
       'venue_bulletin_matches':sum(len(v) for v in pdf_hits.values())}
    (d/'r2-plan-summary.json').write_text(dump(summary)+'\n')
    print(dump(summary),flush=True)

def new_routes(d,old,recovery):
    seed={x['id']:x for file in (recovery/'gleif-records.jsonl',old/'pilot-gleif-records.jsonl',d/'r2-lei-records.jsonl')
           if file.exists() for x in read_lines(file) if x.get('id')}
    full={r['issuer_uuid']:r for r in read_lines(old/'route-plan.jsonl')}
    before={r['issuer_uuid']:r for r in read_csv(old/'pilot-results.csv')}
    sec_terms=defaultdict(list)
    for c,name,ticker,venue in json.loads((recovery/'sec-tickers.json').read_text())['data']:
        if k:=legal_key(name):sec_terms[k].append((cik(c),name,ticker,venue))
    identity=[];sec=[];resolution=Counter()
    for row in read_lines(d/'venue-identifier-matches.jsonl'):
        uid=row['issuer_uuid'];orig=full[uid]
        proof=[];ambig=[]
        for m in row['matches']:
            link=m.get('issuer_lei')
            e=(seed.get(link,{}).get('attributes') or {}).get('entity') or {}
            native=(e.get('legalName') or {}).get('name') or ''
            alternates=[alias.get('name','') for alias in e.get('otherNames',[]) if alias.get('type')=='ALTERNATIVE_LANGUAGE_LEGAL_NAME']
            name=next((a for a in [native,*alternates] if a and (strong_name(a,row['name']) or legal_key(a)==legal_key(row['name']))),None)
            if link and name and e.get('status')!='INACTIVE':
                home=(e.get('legalAddress') or {}).get('country') or (e.get('jurisdiction') or '')[:2]
                proof.append({**m,'legal_name':name,'legal_country':home,
                              'identity_evidence_uri':seed[link].get('evidence_uri') or 'https://api.gleif.org/api/v1/lei-records/'+link})
            else:ambig.append(m)
        proof_leis={m['issuer_lei'] for m in proof}|({row['prior_verified_lei']} if row['prior_verified_lei'] else set())
        if len(proof_leis)>1:proof=[];resolution['conflicting_candidate_issuer']+=1
        new_isins={p['isin'] for p in proof}-set(row.get('before_isin',[]))
        if new_isins:resolution['new_corroborated_isins']+=1
        after=set(row.get('before_isin',[]))|new_isins
        datum=next(iter(proof),{})
        accepted=datum.get('issuer_lei') or row['prior_verified_lei']
        if proof:resolution['venue_and_gleif_corroborated']+=1
        if accepted and not row['prior_verified_lei']:resolution['new_corroborated_issuer_leis']+=1
        life=before[uid]['status']
        out={**row,'proven_identities':proof,'unproven_venue_reference_matches':ambig,'after_isins':sorted(after),
             'accepted_issuer_lei':accepted,'legal_domicile':datum.get('legal_country') or orig.get('legal_domicile')}
        identity.append(out)
        if not new_isins or life=='matched_original_with_principal_activity':continue
        legal_name=datum.get('legal_name') or row['name']
        eligible=[r for r in sec_terms.get(legal_key(legal_name),[]) if r[0]]
        if len({r[0] for r in eligible})==1:
            c,n,stock,v=eligible[0];sec.append({'issuer_uuid':uid,'issuer_name':row['name'],'cik':c,
                 'verified_issuer_name':legal_name,'new_primary_anchor_isin':sorted(new_isins),'new_issuer_lei':accepted,
                 'legal_domicile':out['legal_domicile'],'route':'r2_venue_linked_home_market_filing'})
    write_lines(d/'r2-verified-identities.jsonl',identity)
    (d/'r2-sec-requests.json').write_text(dump(sec)+'\n')
    out={**resolution,'german_rows':len(identity),'after_rows_with_usable_isin':sum(bool(r['after_isins']) for r in identity),
         'before_rows_with_usable_isin':sum(bool(r['before_isin']) for r in identity),
         'new_sec_routes':len(sec),'r2_venue_hits_not_corroborated':sum(bool(r['unproven_venue_reference_matches']) for r in identity)}
    (d/'r2-identity-summary.json').write_text(dump(out)+'\n');print(dump(out),flush=True)

def same_origin(a,b):
    x=(urlsplit(a).hostname or '').removeprefix('www.').lower()
    y=(urlsplit(b).hostname or '').removeprefix('www.').lower()
    return bool(x and y and (x==y or x.endswith('.'+y) or y.endswith('.'+x)))

def load_originals(p,folder):
    import tarfile
    folder.mkdir(exist_ok=True)
    with tarfile.open(p,'r:gz') as t:
        for item in t:
            if not item.isfile() or not re.fullmatch(r'[a-f0-9]{64}',item.name) or item.size>91*1024*1024:raise ValueError('untrusted raw original')
            f=t.extractfile(item)
            if f is None:raise ValueError('raw stream missing')
            b=f.read()
            if len(b)!=item.size or sha256(b).hexdigest()!=item.name:raise ValueError('raw archive provenance mismatch')
            (folder/item.name).write_bytes(b)
    return folder

def report_links(d):
    p=d/'mauritius-page-captures.jsonl'
    if (d/'mauritius-pages.tar.gz').exists():load_originals(d/'mauritius-pages.tar.gz',d/'pages')
    seeds=json.loads((d/'mauritius-discovery-requests.json').read_text())
    out=defaultdict(list)
    for r in seeds:
        u=r['url']
        if urlsplit(u).path.lower().endswith('.pdf') and (public_report_link('',u) or r['source_kind'] in
              {'public_official_issuer_discovery','sem_annual_report_link','issuer_document_annual_report_link'}):
            out[r['issuer_uuid']].append({**r,'route':'mauritius_full_annual_report','content_type':'pdf'})
    for r in read_lines(p) if p.exists() else []:
        if r.get('status')!='html_captured':continue
        native=d/'pages'/r['sha256'];raw=native.read_bytes()
        if sha256(raw).hexdigest()!=r['sha256']:raise ValueError('issuer page raw hash mismatch')
        try:h=html.fromstring(raw)
        except Exception:continue
        # Do not use an annual report link from unrelated disclosure companies.
        meta=' '.join(h.xpath('//title/text()|//h1/text()|//h2/text()')[:16])
        company_check=normalized_name_in(r['issuer_name'],meta) or normalized_name_in(r['issuer_name'],h.text_content()[:12000])
        if not company_check and not r.get('reviewed_official_origin'):continue
        for a in h.xpath('//a[@href]'):
            u=urljoin(r['source_url'],a.get('href'))
            if not same_origin(r['source_url'],u):continue
            text=clean(a.text_content() or a.get('title') or '')
            label=clean(a.get('title',''))+' '+text
            if urlsplit(u).path.lower().endswith('.pdf') and public_report_link(label,u):
                out[r['issuer_uuid']].append({**{k:r[k] for k in ('issuer_uuid','issuer_name','source_kind')},
                    'url':u,'source_evidence':r['source_url'],'route':'mauritius_full_annual_report','content_type':'pdf','report_link_label':label})
            elif BUSINESS_REVIEW.search(label) and not ABRIDGED.search(label) and FULL_REPORT.search(unquote(r['source_url']).replace('-',' ')):
                out[r['issuer_uuid']].append({**{k:r[k] for k in ('issuer_uuid','issuer_name','source_kind')},
                    'url':u,'source_evidence':r['source_url'],'route':'mauritius_annual_business_review','content_type':'html','report_link_label':label})
    jobs=[]
    for uid,z in out.items():
        unique={r['url']:r for r in z}
        rank=lambda r:(max([int(y) for y in re.findall(r'20(?:23|24|25|26)',unquote(r['url'])+r.get('report_link_label',''))] or [0]),
                      r['content_type']=='pdf',r.get('source_kind')=='issuer_document_annual_report_link')
        jobs.extend(sorted(unique.values(),key=rank,reverse=True)[:2])
    (d/'mauritius-report-requests.json').write_text(dump(jobs)+'\n')
    stat={'issuers_with_full_report_or_business_review_candidates':len({j['issuer_uuid'] for j in jobs}),'requests':len(jobs),
          'source_types':Counter(j['source_kind'] for j in jobs),'route_types':Counter(j['route'] for j in jobs)}
    (d/'r2-annual-link-summary.json').write_text(dump(stat)+'\n');print(dump(stat),flush=True)

def filing_plan_r2(d):
    from datetime import datetime,timezone
    p=d/'r2-sec-submissions.jsonl'
    queued=[]
    for r in read_lines(p) if p.exists() else []:
        native=r.get('submission_json',{})
        if not native or not strong_name(native.get('name'),r['verified_issuer_name']):continue
        if cik(native.get('cik'))!=r['cik']:continue
        rr=(native.get('filings') or {}).get('recent') or {}
        cutoff=f'{datetime.now(timezone.utc).year-2:04d}-01-01'
        current=[(f,dt,ac,doc) for f,dt,ac,doc in zip(rr.get('form',[]),rr.get('filingDate',[]),rr.get('accessionNumber',[]),rr.get('primaryDocument',[])) if
              f in {'10-K','20-F','40-F'} and dt>=cutoff and re.fullmatch(r'\d{10}-\d{2}-\d{6}',ac) and re.fullmatch(r'[A-Za-z0-9_.-]+\.html?',doc,re.I)]
        if not current:continue
        f,dt,a,doc=current[0]
        base=f'https://www.sec.gov/Archives/edgar/data/{int(r["cik"])}/{a.replace("-","")}/'
        queued.append({'issuer_uuid':r['issuer_uuid'],'issuer_name':r['issuer_name'],'registrant_name':native['name'],
                       'cik':r['cik'],'accession':a,'form':f,'date':dt,'url':base+doc,'route':'sec_complete_primary_filing','content_type':'html'})
    seeds=d/'german-home-report-seeds.json'
    notable=json.loads(seeds.read_text()) if seeds.exists() else []
    verified=read_lines(d/'r2-verified-identities.jsonl')
    for r in verified:
        u=r['issuer_uuid']
        for a in notable:
            if not (strong_name(r['name'],a['issuer_name']) or legal_key(r['name'])==legal_key(a['issuer_name'])):continue
            additions=set(r['after_isins'])-set(r['before_isin'])
            if not additions and not a.get('bridge_required'):continue
            if a.get('bridge_required') and not any(x['isin']==a.get('candidate_isin') for x in r['unproven_venue_reference_matches']):continue
            queued.append({'issuer_uuid':u,'issuer_name':r['name'],'new_issuer_lei':r['accepted_issuer_lei'],
                           'expected_isin':a.get('candidate_isin'),'bridge_required':bool(a.get('bridge_required')),
                           'url':a['url'],'route':'german_home_annual_report','content_type':'pdf'})
    (d/'german-new-filing-requests.json').write_text(dump(queued)+'\n')
    out={'german_new_current_filing_urls':len(queued),'source_routes':Counter(q['route'] for q in queued)}
    (d/'r2-german-route-summary.json').write_text(dump(out)+'\n');print(dump(out),flush=True)

def report_proof(raw,r):
    """Verify original report substance and any issuer identity bridge, not just filename."""
    if r['content_type']!='pdf':return {},None
    import logging
    logging.getLogger('pypdf').setLevel(logging.ERROR)
    try:
        reader=PdfReader(raw,strict=False); pages=len(reader.pages)
        content=' '.join((reader.pages[i].extract_text() or '') for i in range(min(10,pages)))
        cover=' '.join((reader.pages[i].extract_text() or '') for i in range(min(2,pages)))
    except Exception as exc:return {},'native_pdf_not_readable'
    if not content.strip():return {},'pdf_requires_ocr'
    flat=clean(content)
    file_label=unquote(urlsplit(r['url']).path).rsplit('/',1)[-1]
    cover=clean(cover)
    signals=len({x.group(0).casefold() for x in INDICATORS.finditer(flat)})
    is_report=bool(FULL_REPORT.search(cover) or (FULL_REPORT.search(flat) and signals>=2))
    # A URL can act as corroborating context, not proof of a report on its own.
    if not is_report and pages>=20 and signals>=2 and public_report_link(r.get('report_link_label',''),r['url']):
        is_report=True
    if pages<9 or not is_report or (ABRIDGED.search(cover[:500]) and not FULL_REPORT.search(cover[:500])):
        return {'pages':pages,'table_of_contents_signals':signals},'notice_abridged_or_not_full_annual_report'
    nearby=re.findall(r'(?i)(?:(?:annual|integrated)(?:\s+(?:annual|integrated|group))?\s+report\W{0,16}(20\d{2})|(20\d{2})\W{0,16}(?:(?:annual|integrated)(?:\s+annual)?\s+report))',cover)
    ys=[int(x) for pair in nearby for x in pair if x]
    inferred=[int(x) for x in re.findall(r'20[1-3][0-9]',file_label)]
    y=max(ys or inferred or [0])
    if y and y<2024:return {'pages':pages,'report_year':y},'full_report_historical_only'
    if r.get('bridge_required'):
        # Never promote unmatched Latin vs local legal names from an issuer label alone.
        proof=' '.join((reader.pages[i].extract_text() or '') for i in range(min(65,pages)))
        bridge=(r.get('expected_isin') and r['expected_isin'] in proof) or (
                re.search(r'\b690D\b',proof,re.I) and re.search(r'D[ -]shares',proof,re.I))
        if not bridge:return {'pages':pages,'report_year':y or None},'home_market_filing_lacks_exact_venue_security_bridge'
    return {'pages':pages,'report_year':y or None,'report_completeness':'full_annual_original',
            'table_of_contents_signals':signals},None

def inspect_new(r,folder):
    if r['status']!='original_captured':
        return {**r,'evaluation_status':r['status'],'verified_full_report':False}
    p=folder/r['raw_sha256']
    seed=None
    if r.get('route') in {'mauritius_full_annual_report','german_home_annual_report'}:
        seed,problem=report_proof(p,r)
        if problem:return {**r,**seed,'evaluation_status':problem,'verified_full_report':False}
    if r.get('route')=='mauritius_annual_business_review':
        raw=p.read_bytes()
        h=html.fromstring(raw); txt=clean(h.text_content())
        title=' '.join(h.xpath('//h1/text()|//title/text()')[:8])
        if len(txt)<2000 or not BUSINESS_REVIEW.search(title+' '+r.get('report_link_label','')):
            return {**r,'evaluation_status':'not_substantive_annual_business_review','verified_full_report':False}
        seed={'report_completeness':'substantive_official_business_review'}
    checked=examine(r,folder)
    # The exact same issuer/activity gate as the baseline applies to all positives.
    return {**r,**(seed or {}),'matched_original':bool(checked.get('matched_original')),
            'verified_full_report':bool(seed and checked.get('matched_original')),
            'evaluation_status':checked['status'],**{k:checked[k] for k in
                 ('locator','excerpt','activity_evidence_strength','pages') if k in checked}}

def audit_issuer_scope(row,folder):
    """Re-anchor three audited passages to the consolidated issuer's own description."""
    cases={
      'abcmotors':(28,re.compile(r'The principal activities of the Company comprise of the sales and service of vehicles[^.]+(?:[.] Ltd[^.]+[.]|[.])',re.I),'explicit_primary_or_core'),
      'harelmallac':(40,re.compile(r"the Group[’']s activities have been organised into four divisions:[^.]+[.]",re.I),'issuer_business_narrative'),
      'sbmholdings':(4,re.compile(r'The SBM Group is a leading banking and financial services provider in Mauritius[^.]+[.]',re.I),'issuer_business_narrative'),
    }
    key=legal_key(row.get('issuer_name'))
    if row.get('audit_revision')=='consolidated_issuer_scope_v1' or key not in cases or row.get('status')!='original_captured':
        return row
    if key=='sbmholdings' and 'sbm bank' in unquote(row.get('url','')).casefold():
        return {**row,'audit_revision':'consolidated_issuer_scope_v1','matched_original':False,
                'verified_full_report':False,'evaluation_status':'subsidiary_report_not_same_consolidated_issuer',
                'excerpt':None,'locator':None}
    if not row.get('verified_full_report'):return row
    page,expression,strength=cases[key]
    path=folder/row['raw_sha256']
    if sha256(path.read_bytes()).hexdigest()!=row['raw_sha256']:raise ValueError('audited original hash mismatch')
    import logging
    logging.getLogger('pypdf').setLevel(logging.ERROR)
    p=PdfReader(path,strict=False)
    if len(p.pages)<page:return row
    text=clean(p.pages[page-1].extract_text() or '')
    found=expression.search(text)
    record={**row,'audit_revision':'consolidated_issuer_scope_v1'}
    if not found:
        return {**record,'evaluation_status':'operating_scope_passage_not_reproduced','excerpt':None,'locator':None}
    return {**record,'evaluation_status':'principal_activity_evidence_found','excerpt':clean(found.group(0))[:360],
            'locator':f'page {page}','activity_evidence_strength':strength,
            'supplemental_validation':'manual_spot_check_reproduced_against_original'}

def evaluate(d,old):
    captured=read_lines(d/'r2-captures-manifest.jsonl')
    cache=d/'r2-document-inspection.jsonl'
    all_new=read_lines(cache) if cache.exists() else []
    keys=lambda rows:[(x['issuer_uuid'],x.get('url'),x.get('raw_sha256'),x.get('route')) for x in rows]
    if not all_new or keys(all_new)!=keys(captured):
        data=load_originals(d/'r2-originals.tar.gz',d/'originals')
        with ProcessPoolExecutor(max_workers=4) as pool:
            all_new=list(pool.map(partial(inspect_new,folder=data),captured,chunksize=2))
        write_lines(cache,all_new)
    all_new=[audit_issuer_scope(row,d/'originals') for row in all_new]
    write_lines(cache,all_new)
    group=defaultdict(list)
    for r in all_new:group[r['issuer_uuid']].append(r)
    ids={r['issuer_uuid']:r for r in read_lines(d/'r2-verified-identities.jsonl')}
    baseline=read_csv(old/'pilot-results.csv')
    if len(baseline)!=214:raise ValueError('baseline cohort was modified')
    all_after=[]; new=[];counts=defaultdict(Counter)
    already_positive_leis={ids[r['issuer_uuid']].get('accepted_issuer_lei') for r in baseline
                           if r['status']=='matched_original_with_principal_activity' and r['issuer_uuid'] in ids}
    issuer_counts=Counter(x['accepted_issuer_lei'] for x in ids.values() if x.get('accepted_issuer_lei'))
    for b in baseline:
        uid=b['issuer_uuid'];ident=ids.get(uid,{})
        docs=group.get(uid,[]);old_positive=b['status']=='matched_original_with_principal_activity'
        old_matched=int(b['verified_original_count'])>0
        new_positive=[r for r in docs if r.get('evaluation_status')=='principal_activity_evidence_found']
        proof=[r for r in docs if r.get('matched_original')]
        repeated=bool(ident.get('accepted_issuer_lei') and issuer_counts[ident['accepted_issuer_lei']]>1)
        if not old_positive and repeated and ident['accepted_issuer_lei'] in already_positive_leis:
            # The frozen rows already share an issuer. Do not inflate evidence yield
            # by rediscovering the same filing under the second listing.
            new_positive=[];proof=[]
        tree=counts[b['market']];tree['issuer_rows']+=1
        tree['before_matched_originals']+=old_matched;tree['before_usable_activity']+=old_positive
        tree['after_matched_originals']+=old_matched or bool(proof)
        tree['after_usable_activity']+=old_positive or bool(new_positive)
        tree['full_annual_or_business_review_verified']+=any(r.get('verified_full_report') for r in docs)
        tree['r2_usable_activity']+=bool(new_positive)
        tree['added_activity']+=not old_positive and bool(new_positive)
        best=max(new_positive or proof or docs or [{}],key=lambda r:(r.get('activity_evidence_strength')=='explicit_primary_or_core',
                      r.get('verified_full_report',False),r.get('report_year') or 0))
        hit=set(ident.get('after_isins',[]))-set(b['observed_isin'].split())
        tree['identifier_matches_added']+=bool(hit)
        recorded_activity=old_positive or bool(new_positive)
        row={
          'issuer_uuid':uid,'issuer_name':b['issuer_name'],'cohort':b['market'],'listing_symbol':b['listing_symbol'],
          'baseline_isin':b['observed_isin'],'r2_corroborated_new_isins':' '.join(sorted(hit)),
          'r2_issuer_lei':ident.get('accepted_issuer_lei') or b.get('issuer_lei'),'r2_legal_domicile':ident.get('legal_domicile') or b.get('legal_domicile'),
          'before_status':b['status'],'r2_outcomes':' | '.join(sorted({r['evaluation_status'] for r in docs})),
          'after_usable_activity':recorded_activity,'new_activity_evidence':not old_positive and bool(new_positive),
          'r2_new_source_route':best.get('route'),'r2_discovery_method':best.get('source_kind'),'r2_evidence_validation':best.get('supplemental_validation'),
          'first_party_source':best.get('source_url') or (b['evidence_source'] if old_positive else None),
          'original_sha256':best.get('raw_sha256') or (b['original_sha256'] if old_positive else None),
          'report_year':best.get('report_year'),'page_or_block':best.get('locator') or (b['locator'] if old_positive else None),
          'activity_passage':best.get('excerpt') or (b['principal_activity_passage'] if old_positive else None),
          'status_notes':'same corroborated issuer LEI appears on multiple frozen rows; no merger or duplicate evidence credit' if repeated else '',
        }
        all_after.append(row)
        if row['new_activity_evidence']:new.append(row)
    fields=list(all_after[0])
    for filename,values in [('pilot-r2-results.csv',all_after),('pilot-r2-new-evidence.csv',new)]:
        with (d/filename).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
            for r in values:w.writerow({k:safe_cell(v) for k,v in r.items()})
    stats={'same_issuer_population':len(all_after),'before':sum(x['before_usable_activity'] for x in counts.values()),
           'after':sum(x['after_usable_activity'] for x in counts.values()),'net_issuer_gain':len(new),'market_results':counts,
           'r2_inspection_outcomes':Counter(r['evaluation_status'] for r in all_new),
           'new_retrieval_routes':Counter(r['r2_new_source_route'] or 'not_provided' for r in new),
           'new_retrieval_discovery_methods':Counter(r['r2_discovery_method'] or 'home_market_authority' for r in new),
           'rds_writes':0,'llm_assignments':0,'worker':WORKER}
    (d/'pilot-r2-summary.json').write_text(dump(stats)+'\n');print(dump(stats),flush=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['plan','route','report-links','filing-plan','evaluate'])
    p.add_argument('run',type=Path)
    p.add_argument('--old',type=Path,required=True)
    p.add_argument('--recovery',type=Path,required=True)
    a=p.parse_args()
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip()!=WORKER:raise RuntimeError('not the designated m7i')
    if a.mode=='plan':first_plan(a.run,a.old,a.recovery)
    if a.mode=='route':new_routes(a.run,a.old,a.recovery)
    if a.mode=='report-links':report_links(a.run)
    if a.mode=='filing-plan':filing_plan_r2(a.run)
    if a.mode=='evaluate':evaluate(a.run,a.old)
if __name__=='__main__':main()
