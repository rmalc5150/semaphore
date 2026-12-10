"""Prepare EODHD issuer groups on the semiotic worker, then load via the RDS controller."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from os import cpu_count
import csv
from datetime import datetime, timezone
from hashlib import sha256
import gzip
import json
from pathlib import Path
import re
import unicodedata
from uuid import UUID
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent
CROSSWALK_VERSION = 'eodhd-isic-rev5-v1'
BUCKET = 'data-collection-059416028963-us-east-1-an'
WORKER = 'i-0bc32e0dd5683f801'
GROUP_NS = 'EODHD_ISSUER'
KINDS = ('eodhd_company_profile', 'eodhd_isic_mapping')

def dump(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))

def digest(value):
    return sha256(dump(value).encode()).hexdigest()

def clean(value):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC',str(value or '')).replace('Â','')).strip()

def norm(value):
    return re.sub(r'(?<=\w)\s*-\s*(?=\w)', ' - ', clean(value)).casefold()

def name_key(value):
    return ''.join(c for c in norm(value) if c.isalnum())

def usable(value):
    s=clean(value)
    return s if s.casefold() not in {'','other','n/a','null','na','none','unknown','-','not available'} else ''

def lei(value):
    s=clean(value).upper()
    if not re.fullmatch(r'[A-Z0-9]{18}[0-9]{2}',s):
        return ''
    n=''.join(str(ord(c)-55) if c.isalpha() else c for c in s)
    return s if int(n)%97==1 else ''

def cik(value):
    s=clean(value)
    return s.zfill(10) if re.fullmatch(r'[0-9]{1,10}',s) and int(s) else ''

def isin(value):
    s=clean(value).upper()
    if not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}[0-9]',s):
        return ''
    n=''.join(str(ord(c)-55) if c.isalpha() else c for c in s)
    return s if sum(sum(map(int,str(int(c)*(1+i%2)))) for i,c in enumerate(reversed(n)))%10==0 else ''

def original_desc(value):
    s=usable(value)
    return '' if len(s)<35 or re.search(r'no profile data available|^not available',s,re.I) else s

def taxonomy(path):
    out={};section=''
    with path.open(encoding='utf-8-sig',newline='') as f:
        for code,title in list(csv.reader(f))[1:]:
            if code.isalpha():section=code
            if section and (len(code) in (1,2,4)):out[code]=(section,code[:2] if code.isdigit() else '',title.strip())
    return out

def mappings(path, tax):
    out={}
    for line in path.read_text().splitlines():
        if not line or line.startswith('#'):continue
        code,*labels=line.split('|'); weak=code.startswith('?');code=code.lstrip('?')
        if code not in tax or not labels:raise ValueError(line)
        for text in labels:
            label=norm(text)
            if label in out and out[label]!=(code,weak):raise ValueError('crosswalk conflict: '+text)
            out[label]=(code,weak)
    return out

SOURCE_REVIEWS = {
 '724500Y6DUVHQD6OXN27':('2829','Semiconductor lithography equipment','https://www.asml.com/investors/annual-report/2025'),
 '5493000LKVGOO9PELI61':('27','Electrical equipment and motion products','https://global.abb/content/dam/abb/global/group/about/corporate-governance/agm/2025-agm/agm-2025_speech_morten_wierod_english.pdf#page=2'),
 '549300EI6OKH5K5Q2G38':('2100','Commercial vaccine manufacturing','https://www.sec.gov/Archives/edgar/data/1682852/000168285226000033/mrna-20251231.htm'),
 '549300S4KLFTLO7GSQ80':('26','Electronics candidate, factoryless production control to be reviewed','https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm'),
 'HWUPKR0MPOU8FGXBT394':('26','Electronics candidate, factoryless production control to be reviewed','https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm'),
}
# Exact identifier or symbol + source-name match. URLs are primary issuer/regulator sources.
WEBSITE_REVIEWS = {
 'LEI:5493007DY18BGNLDWU14':('63','Cloudflare', 'Issuer operates cloud network infrastructure for security and performance',
     'https://www.sec.gov/Archives/edgar/data/1477333/000147733326000016/cloud-20251231.htm'),
 'LEI:635400RUXIFEZSRU8X70':('26','Seagate', 'Issuer designs and makes data storage hardware',
     'https://www.seagate.com/stories/corporate-overview/'),
 'LEI:549300EEJH4FEPDBBR25':('61','Telefónica', 'Issuer operates telecommunications networks and services',
     'https://www.telefonica.com/en/wp-content/uploads/sites/5/2026/02/Consolidated-Annual-Accounts-2025.pdf#page=233'),
 'LEI:7437007YPUOQZ8OV1R42':('68','Kojamo', 'Issuer owns and rents residential property',
     'https://www.kojamo.fi/wp-content/uploads/2026/02/financial-statements-release-2025.pdf#page=2'),
 'LEI:549300H8TYEUVTW14A54':('72','Medpace', 'Issuer provides outsourced clinical research services',
     'https://investor.medpace.com/sec-filings/sec-filing/10-k/0001668397-26-000006'),
 'LEI:529900UCNQ5H9FSL0Y70':('47','Advance Auto Parts', 'Issuer retails aftermarket replacement vehicle parts',
     'https://www.sec.gov/Archives/edgar/data/1158449/000119312526051305/aap-20260103.htm'),
 'LEI:QUIX8Y7A2WP0XRMW7G29':('26','Agilent', 'Issuer manufactures analytical measurement instruments alongside life sciences and diagnostics operations',
     'https://www.sec.gov/Archives/edgar/data/1090872/000109087225000087/a-20251031.htm'),
 'SYMBOL:AGP-CSEP.KAR':('2100','AGP Limited', 'Issuer produces pharmaceutical products',
     'https://agp.com.pk/company/about-agp/'),
 'SYMBOL:MTNN.XNSA':('61','MTN Nigeria', 'Issuer supplies mobile telecommunications services',
     'https://doclib.ngxgroup.com/Financial_NewsDocs/MTN_Nigeria_FY_2025_Earnings_Release.pdf#page=2'),
 'SYMBOL:NMG.XNAI':('J','Nation Media Group', 'Issuer operates newspapers, broadcasting and digital media',
     'https://www.nationmedia.com/financial_report/2025-annual-report-financial-statements/'),
 'SYMBOL:LETSHEGO.XBOT':('64','Letshego Holdings','Issuer provides consumer lending and other financial services',
     'https://www.letshego.com/latest-financial-results'),
 'SYMBOL:EBL.XNAI':('64','Equity Group Holdings','Operating group provides financial services through commercial bank subsidiaries',
     'https://equitygroupholdings.com/wp-content/uploads/2026/06/Equity-Group-Holdings-PLC-2025-Integrated-Report-and-Financial-Statements.pdf#page=131'),
 'SYMBOL:CUSTODIAN.XNSA':('L','Custodian Investment','Operating group contains insurance and pensions businesses',
     'https://doclib.ngxgroup.com/Financial_NewsDocs/46512_CUSTODIAN_INVESTMENT_PLC-_QUARTER_5_-_FINANCIAL_STATEMENT_FOR_2025_FINANCIAL_STATEMENTS_MARCH_2026.pdf#page=131'),
 'SYMBOL:1YD.MU':('26','Broadcom','Issuer reports semiconductor solutions as a principal operating segment, alongside infrastructure software',
     'https://investors.broadcom.com/financial-information/annual-reports'),
}
NON_OPERATING_SECURITY_ISSUERS={
 '25490053HIT83T54IO18':'https://senspdf.jse.co.za/documents/SENS_20260227_S517611.pdf#page=1'
}

ACTIVITY = [(code,re.compile(pattern,re.I)) for code,pattern in [
 ('2100',r'\bmanufactur\w*\b[^.]{0,100}\b(?:pharmaceuticals?|vaccines?|medicines?|generic drugs?)\b'),
 ('72',r'\b(?:research[- ]stage|clinical[- ]stage|preclinical[- ]stage|drug discovery company|contract research organi[sz]ation)\b'),
 ('2829',r'\b(?:lithography (?:systems|solutions|equipment)|semiconductor manufacturing (?:equipment|machinery))\b'),
 ('35',r'\b(?:generat\w* electricity|electricity generation|generation and distribution of (?:electricity|power)|operates?[^.]{0,42}(?:wind farms?|hydroelectric plants?|solar power plants?))\b'),
 ('36',r'\b(?:water utility|suppl(?:ies|y) of (?:potable|drinking) water|water supply and distribution)\b'),
 ('05',r'\b(?:coal mining|min(?:es|ing) (?:of )?coal)\b'),
 ('02',r'\b(?:forestry and logging|silviculture|manages [^.]{0,30}timberlands|harvests timber)\b'),
 ('16',r'\b(?:operates [^.]{0,25}sawmills?|manufactur\w* [^.]{0,25}(?:lumber|wood products))\b'),
 ('07',r'\b(?:mining and processing of (?:gold|copper|iron ore|silver)|gold mining|copper mining|iron ore (?:mining|mine)|mining of (?:gold|copper|silver|iron ore)|exploration and development of [^.]{0,35}(?:gold|copper|silver) (?:properties|projects|deposits))\b'),
 ('06',r'\b(?:exploration and production of (?:oil|natural gas|crude oil|hydrocarbons)|oil and gas exploration and production)\b'),
 ('19',r'\b(?:petroleum refining|refining of crude oil|refines crude oil)\b'),
 ('6419',r'\b(?:commercial bank(?:ing)?|retail banking|accepts deposits|deposit[- ]taking institution)\b'),
 ('65',r'\b(?:insurance and reinsurance|underwrit\w* [^.]{0,35}(?:insurance|reinsurance)|life insurance company|provides [^.]{0,28}(?:life|casualty|property) insurance)\b'),
 ('68',r'\b(?:real estate development|property development|real estate investment trust|operates? as a real estate company)\b'),
 ('61',r'\b(?:telecommunication services|mobile network operator|mobile telecommunications|fixed[- ]line telephony)\b'),
 ('62',r'\b(?:software development services|information technology consulting|IT consulting services)\b'),
 ('58',r'\b(?:publishes [^.]{0,25}(?:newspapers|books|magazines|video games)|software publishing)\b'),
 ('79',r'\b(?:travel agency|tour operator)\b'),
 ('55',r'\b(?:hotel operator|operation of hotels|operates hotels|owns and operates [^.]{0,45}hotels)\b'),
 ('56',r'\b(?:operates restaurants|restaurant chain|restaurant operator)\b'),
 ('86',r'\b(?:operates hospitals|hospital operator|operation of hospitals|medical clinic operator)\b'),
 ('85',r'\b(?:operates schools|education provider|operates [^.]{0,35}universit(?:y|ies))\b'),
 ('11',r'\b(?:brewery|breweries|brews beer|manufactur\w* [^.]{0,45}(?:beer|soft drinks|beverages))\b'),
 ('10',r'\b(?:food manufactur\w*|food processing company|processes [^.]{0,25}(?:meat|milk|seafood))\b'),
 ('23',r'\b(?:produces cement|cement manufactur\w*|manufactures glass)\b'),
 ('24',r'\b(?:steel manufactur\w*|produces [^.]{0,23}steel|steel producer|steel mill)\b'),
 ('29',r'\b(?:manufactur\w* [^.]{0,35}(?:motor vehicles|passenger cars|automobiles)|automobile manufacturer)\b'),
 ('27',r'\b(?:manufactur\w* [^.]{0,45}(?:electrical equipment|electric motors|switchgear|transformers))\b'),
 ('41',r'\b(?:constructs [^.]{0,30}(?:buildings|houses|homes)|residential construction)\b'),
 ('42',r'\b(?:civil engineering contractor|road construction contractor|constructs [^.]{0,35}(?:bridges|highways))\b'),
 ('51',r'\b(?:passenger airline|operates [^.]{0,25}(?:domestic|international) flights)\b'),
 ('53',r'\b(?:courier delivery|postal operator|postal services)\b'),
 ('47',r'\b(?:operates [^.]{0,35}(?:retail stores|department stores|supermarkets)|retail chain)\b'),
 ('46',r'\b(?:wholesale distribution|operates as a wholesaler)\b'),
 ('92',r'\b(?:operates casinos|sports betting operator|casino operator)\b'),
]]
NAME_ACTIVITY = [(code,re.compile(pattern,re.I)) for code,pattern in [
 ('6419',r'\b(?:bank|banco|banque|banking corp(?:oration)?|bank berhad)\b'),
 ('65',r'\b(?:life insurance|general insurance|reinsurance|insurance company|insurance corporation|assurance company)\b'),
 ('68',r'\b(?:real estate investment trust|reit)\b'),
 ('11',r'\b(?:breweries|brewery|refrigerantes)\b'),
 ('61',r'\b(?:telecommunications|telecom(?:munications)? (?:plc|ltd|limited|corp))\b'),
 ('85',r'\b(?:university|universit[eé])\b'),
]]

def classify(p, cross, tax):
    def response(code, method, detail, **extra):
        return dict(code=code,method=method,detail=detail,**extra)
    if p['lei'] in SOURCE_REVIEWS:
        code,reason,uri=SOURCE_REVIEWS[p['lei']]
        return response(code,'review_sample',reason,support_url=uri)
    web=WEBSITE_REVIEWS.get('LEI:'+p['lei']) if p['lei'] else None
    web=web or WEBSITE_REVIEWS.get('SYMBOL:'+p['provider_symbol'])
    if web and name_key(web[1]) in name_key(p['name']):
        code,name,reason,uri=web
        return response(code,'issuer_public_document',reason,support_url=uri)
    market=p.get('official_exchange_evidence') or {}
    def use_exchange():
        return response(market['code'],'exchange_industry_crosswalk',market.get('activity') or market['label'],
                        support_url=market['url'],support_raw_sha256=market['raw_sha256'],source_selector=market['selector'],
                        support_raw_s3_uri='s3://'+BUCKET+'/research-data/'+market['raw_key'] if market.get('raw_key') else '')
    description=p['description']
    section=lambda code:tax[code][0]
    primary=norm(p['industry'])
    sector=norm(p['sector'])
    secondary=norm(p['gics_subindustry'])
    # Cross-check catch-all tag used by the provider for missing profiles.
    suspect_default=secondary in {'diversified metals & mining','coal & consumable fuels'} and not usable(p['industry']) and (secondary=='diversified metals & mining' or not description)
    anchors={code:m.search(description[:420]).group(0) for code,m in ACTIVITY if m.search(description[:420])}
    if primary in {'biotechnology','biotechnology & medical research','diagnostics & research'} or secondary=='biotechnology':
        if len(anchors.keys() & {'2100','72'})==1:
            code=next(iter(anchors.keys() & {'2100','72'}))
            return response(code,'profile_activity',anchors[code])
        return use_exchange() if market else None
    # Equipment and chips are not the same activity. Keep the explicit activity ahead of the category.
    if '2829' in anchors and ('semiconductor' in primary or 'semiconductor' in secondary):
        return response('2829','profile_activity',anchors['2829'])
    direct = [(f,raw,*cross[key]) for f,raw,key in (
        ('industry',p['industry'],primary),('gics_subindustry',p['gics_subindustry'],secondary),
        ('gics_industry',p['gics_industry'],norm(p['gics_industry'])),('sector',p['sector'],sector)
        ) if key in cross and not (suspect_default and tax[cross[key][0]][0]=='B')]
    strong=[item for item in direct if not item[3]]
    strong_sections={section(item[2]) for item in strong if item[0] in {'industry','gics_subindustry'}}
    if len(strong_sections)>1:
        plausible={code:cue for code,cue in anchors.items() if section(code) in strong_sections}
        if len(plausible)==1:
            code,cue=next(iter(plausible.items()))
            return response(code,'profile_activity_resolves_label_disagreement',cue)
        return use_exchange() if market else None
    if strong:
        key,raw,code,_=strong[0]
        if key in {'industry','gics_subindustry'} or not anchors:
            return response(code,'vendor_label_crosswalk',raw,provider_field=key)
    if anchors:
        if len(anchors)==1:
            code,cue=next(iter(anchors.items()))
            return response(code,'profile_activity',cue)
        sections={section(code) for code in anchors}
        if len(sections)==1:
            return response(next(iter(sections)),'profile_activity_section',' / '.join(sorted(anchors.values())))
    if market:
        return use_exchange()
    if direct and not anchors:
        key,raw,code,_=direct[0]
        return response(code,'vendor_label_low_specificity',raw,provider_field=key)
    if not strong and not anchors:
        found=[(code,m.search(p['name']).group(0)) for code,m in NAME_ACTIVITY if m.search(p['name'])]
        if len(found)==1:
            code,cue=found[0]
            return response(code,'profile_name_activity_candidate',cue)
    return None

def archive_url(text):
    u=urlsplit(text or '')
    if u.scheme=='https' and u.hostname=='eodhd.com':return urlunsplit((u.scheme,u.netloc,u.path,'',''))
    return ''

def snapshot(a):
    """I/O on the controller. Verify the release and package its evidence for the worker."""
    import pyarrow.parquet as pq
    receipt=json.loads((a.run/'release.json').read_text())
    file=a.run/'company_profiles.parquet'
    meta=receipt['files']['company_profiles']
    if sha256(file.read_bytes()).hexdigest()!=meta['sha256']:raise ValueError('release parquet checksum mismatch')
    rows=pq.read_table(file).to_pylist()
    if len(rows)!=meta['rows']:raise ValueError('release parquet row count mismatch')
    extra=json.loads(a.extra.read_text()) if a.extra else {}
    by_symbol={r['provider_symbol']:r for r in rows}
    reviewed_extra={}
    for symbol,record in extra.items():
        reviewed_extra[symbol]={**record,'symbol':symbol,'source_evidence_json':dump([record['source_evidence']]),
                                'general_json':dump(record['general']),'raw_sha256':record['sha256']}
    updates_count=Counter()
    fields=lambda k:sum(bool(usable(k.get(x))) for x in ('Industry','GicSubIndustry','LEI','CIK','ISIN','PrimaryTicker'))
    for filename in ('enrichment.csv','live-api-evidence.csv'):
        updates=a.run/filename
        if not updates.is_file():continue
        with updates.open() as stream:
            for r in csv.DictReader(stream):
                old=reviewed_extra.get(r['sym']) or by_symbol.get(r['sym'])
                if not old or not r['source_evidence_json'] or not r['general_json']:continue
                try:evidence=json.loads(r['source_evidence_json']);g=json.loads(r['general_json'])
                except json.JSONDecodeError:continue
                if not evidence or not isinstance(g,dict):continue
                before=json.loads(old['general_json'])
                if any(l and n and l!=n for l,n in (
                    (lei(before.get('LEI')),lei(g.get('LEI'))),(cik(before.get('CIK')),cik(g.get('CIK'))))):
                    continue
                old_name=name_key(before.get('Name'));new_name=name_key(g.get('Name'))
                same_id=any(l and l==n for l,n in ((lei(before.get('LEI')),lei(g.get('LEI'))),
                              (cik(before.get('CIK')),cik(g.get('CIK'))),(isin(before.get('ISIN')),isin(g.get('ISIN')))))
                if not same_id and old_name and old_name!=new_name and old_name!=name_key(r['sym'].split('.')[0]):continue
                old_n=bool(original_desc(before.get('Description')));new_n=bool(original_desc(g.get('Description')))
                newer=r['ingested_at']>old['ingested_at']
                accepted_update=newer and (new_n,fields(g))>=(old_n,fields(before))
                if accepted_update:
                    reviewed_extra[r['sym']]={**r,'symbol':r['sym']};updates_count[filename]+=1
    for sym,r in reviewed_extra.items():
        g=json.loads(r['general_json'])
        row={dest:g.get(src) for dest,src in [
            ('name','Name'),('provider_exchange','Exchange'),('primary_ticker','PrimaryTicker'),
            ('isin','ISIN'),('lei','LEI'),('cik','CIK'),('country','CountryName'),('sector','Sector'),
            ('industry','Industry'),('gics_industry','GicIndustry'),('gics_subindustry','GicSubIndustry'),
            ('description','Description')]}
        row.update({k:r.get(k) for k in ('ingested_at','observation_id','source_url','source_evidence_json','general_json')})
        row.update(provider_symbol=sym,profile_status='available',raw_s3_uri=r.get('raw_s3_uri') or '')
        by_symbol[sym]=row
    market_source=a.run/'official-market-evidence.json'
    exchange_evidence=json.loads(market_source.read_text()) if market_source.exists() else {}
    with gzip.open(a.run/'snapshot.jsonl.gz','wt',encoding='utf-8',compresslevel=5) as f:
        for r in sorted(by_symbol.values(),key=lambda z:z['provider_symbol']):
            g=json.loads(r['general_json']);e=json.loads(r['source_evidence_json'])[0]
            key=e.get('key','')
            if key and not key.startswith('research-data/'):key='research-data/'+key
            uri=('s3://'+BUCKET+'/'+key) if key else (r.get('raw_s3_uri') or '')
            if not re.fullmatch(r'obs_[a-f0-9]{64}',r['observation_id']) or urlsplit(uri).netloc!=BUCKET or not re.fullmatch(r'[a-f0-9]{64}',e.get('sha256','')):
                raise ValueError('invalid committed provenance for '+r['provider_symbol'])
            address=g.get('AddressData') or {}
            if not isinstance(address,dict):address={}
            entry={k:r.get(k) for k in ('provider_symbol','name','provider_exchange','primary_ticker','isin','lei','cik','country','sector','industry','gics_industry','gics_subindustry','description','ingested_at','observation_id')}
            entry.update(gics_sector=g.get('GicSector'),gics_group=g.get('GicGroup'),security_type=g.get('Type'),domicile=address.get('Country'),isin_raw=r.get('isin'),lei_raw=r.get('lei'),cik_raw=r.get('cik'),source_url=archive_url(e.get('source_url') or r.get('source_url')),evidence_uri=uri,raw_sha256=e['sha256'],retrieved_at=e.get('retrieved_at') or r['ingested_at'],curated_release=receipt['release_id'])
            if r['provider_symbol'] in exchange_evidence:entry['official_exchange_evidence']=exchange_evidence[r['provider_symbol']]
            print(dump(entry),file=f)
    print(dump({'curated_profiles':len(rows),'input_profiles':len(by_symbol),'newer_evidence_profiles':dict(updates_count),'official_exchange_records':len(exchange_evidence),'review_file_additions':len(set(extra)-{r['provider_symbol'] for r in rows})}),flush=True)

DERIVATIVE = re.compile(r'\b(?:warrants?|rights?|units?|pfd|pref(?:erred)?|redeemable pref|subscription right)\b|\bWT$',re.I)
FUND = re.compile(r'(?:\b(?:ETF|UCITS|OEIC|exchange.traded fund)\b|\b(?:Index|Mutual) Fund\b)',re.I)
LEGAL_SUFFIX=re.compile(r'\b(?:ltd|limited|inc|incorporated|plc|corp|corporation|ag|se|nv|sa|ab|oyj|asa|sarl|spa|llc|group|holdings)\.?$',re.I)

def prep_row(row, cross, tax):
    for k in ('name','provider_symbol','provider_exchange','primary_ticker','country','domicile','sector','industry','gics_industry','gics_subindustry','gics_sector','gics_group'):
        row[k]=clean(row.get(k))
    row['lei']=lei(row['lei']);row['cik']=cik(row['cik']);row['isin']=isin(row['isin'])
    row['description']=original_desc(row['description'])
    nkey=name_key(row['name'])
    same_as_symbol=nkey==name_key(row['provider_symbol'].split('.')[0])
    independently_anchored=bool(row['lei'] or row['cik']) and bool(row['description'] or usable(row['industry']))
    row['name_is_symbol']=not nkey or (same_as_symbol and not independently_anchored)
    row['derivative']=bool(DERIVATIVE.search(row['name']) or re.search(r'(?:-WT|-W|-RT|-U)(?:[0-9]*)\.',row['provider_symbol']))
    row['non_company_fund']=bool(FUND.search(row['name']) or row['lei'] in NON_OPERATING_SECURITY_ISSUERS)
    row['classification']=classify(row,cross,tax)
    return row

def conflicts(left,right,profile_lists,rows):
    for field in ('lei','cik'):
        a={rows[i][field] for i in profile_lists[left] if rows[i][field]}
        b={rows[i][field] for i in profile_lists[right] if rows[i][field]}
        if a and b and a!=b:return True
    return False

def group_rows(rows, tax):
    symbol_map={r['provider_symbol']:i for i,r in enumerate(rows)}
    if len(symbol_map)!=len(rows):raise ValueError('duplicate exact tickers')
    parents=list(range(len(rows))); members={i:[i] for i in range(len(rows))}
    issues=[]
    def root(i):
        while i!=parents[i]:
            parents[i]=parents[parents[i]];i=parents[i]
        return i
    def merge(i,j,rule,value):
        x,y=root(i),root(j)
        if x==y:return
        if conflicts(x,y,members,rows):
            issues.append(dict(kind='identity_conflict',rule=rule,value=value,left=rows[i]['provider_symbol'],right=rows[j]['provider_symbol']))
            return
        # Pick deterministic group root. Store all evidence and never rewrite another group's keys.
        x,y=sorted((x,y));parents[y]=x;members[x].extend(members.pop(y))
    for field in ('lei','cik','isin'):
        index={}
        for i,row in enumerate(rows):
            k=row[field]
            if not k or row['non_company_fund']:continue
            if k in index:merge(i,index[k],field,k)
            else:index[k]=i
    for i,p in enumerate(rows):
        j=symbol_map.get(p['primary_ticker'])
        if j is None or i==j or p['non_company_fund'] or rows[j]['non_company_fund']:continue
        q=rows[j]; n1=name_key(p['name']);n2=name_key(q['name'])
        # A provider-declared primary ticker plus a corroborating issuer name.
        if min(len(n1),len(n2))>=6 and (n1==n2 or (n2 in n1 and not q['name_is_symbol'])):
            merge(i,j,'provider_primary_ticker_and_name',p['primary_ticker'])
    name_index={}
    for i,p in enumerate(rows):
        if p['name_is_symbol'] or p['derivative'] or p['non_company_fund']:continue
        country=norm(p['domicile'] or p['country']);nkey=name_key(p['name'])
        if not country or len(nkey)<9 or not LEGAL_SUFFIX.search(p['name']):continue
        key=(country,nkey)
        if key in name_index:merge(i,name_index[key],'exact_legal_name_and_country',' / '.join(key))
        else:name_index[key]=i
    order={'review_sample':9,'issuer_public_document':8,'profile_activity_resolves_label_disagreement':7,'profile_activity':6,
           'vendor_label_crosswalk':5,'exchange_industry_crosswalk':5,'profile_activity_section':4,'vendor_label_low_specificity':3,'profile_name_activity_candidate':2}
    for indices in members.values():
        rs=[rows[i] for i in indices]
        eligible=[p for p in rs if not p['non_company_fund'] and not p['name_is_symbol'] and not p['derivative']]
        if not eligible:
            for p in rs:
                reason=('non_company_fund' if p['non_company_fund'] else 'security_without_issuer_match' if p['derivative'] else 'no_distinct_issuer_name')
                issues.append(dict(kind=reason,symbol=p['provider_symbol'],name=p['name'],observation_id=p['observation_id']))
            continue
        rank=lambda p:(bool(p['lei'] or p['cik']),bool(p['description']),p['primary_ticker']==p['provider_symbol'],bool(p['isin']),p['ingested_at'],p['provider_symbol'])
        base=max(eligible,key=rank)
        anchors={f:sorted({p[f] for p in rs if p[f]}) for f in ('lei','cik','isin')}
        keys=[p['provider_symbol'] for p in rs]
        group_key=('LEI:'+anchors['lei'][0] if anchors['lei'] else 'CIK:'+anchors['cik'][0] if anchors['cik'] else 'EODHD:'+base['provider_symbol'])
        candidates=[p for p in eligible if p['classification']]
        chosen=None
        if candidates:
            score=lambda p:(order[p['classification']['method']],p['primary_ticker']==p['provider_symbol'],bool(p['description']),bool(p['lei'] or p['cik']))
            best=max(candidates,key=lambda p:(score(p),p['ingested_at'],p['provider_symbol']))
            important=[p for p in candidates if score(p)[0]==score(best)[0]]
            sections={tax[p['classification']['code']][0] for p in important}
            if len(sections)==1:
                c=best['classification'].copy()
                # Same-section peer disagreement supports the common ancestor rather than a false precise code.
                divisions={tax[p['classification']['code']][1] for p in important}
                codes={p['classification']['code'] for p in important}
                if len(codes)>1:
                    c['original_proposed_codes']=sorted(codes)
                    c['code']=tax[c['code']][0] if len(divisions)>1 or '' in divisions else next(iter(divisions))
                    c['method']='consistent_broad_activity'
                sec,div,title=tax[c['code']]
                chosen={**c,'section':sec,'division':div,'title':title,'observation_id':best['observation_id'],
                        'evidence_uri':best['evidence_uri'],'support_symbol':best['provider_symbol']}
                if c.get('support_url'):
                    source_doc={'source_url':c['support_url'],'issuer_profile_observation_id':best['observation_id'],
                                'code':c['code'],'interpretation':c['detail'],'raw_sha256':c.get('support_raw_sha256'),'locator':c.get('source_selector')}
                    chosen.update(evidence_uri=c.get('support_raw_s3_uri') or c['support_url'],observation_id='obs_'+digest(source_doc),
                                  provider_profile_observation_id=best['observation_id'],provider_profile_evidence_uri=best['evidence_uri'])
            else:
                issues.append(dict(kind='issuer_industry_disagreement',issuer=group_key,codes=sorted({p['classification']['code'] for p in important})))
        if not chosen:issues.append(dict(kind='no_supported_isic',issuer=group_key,name=base['name'],symbols=keys))
        yield {'key':group_key,'name':base['name'],'anchor_symbol':base['provider_symbol'],'anchors':anchors,'profiles':rs,'isic':chosen}
    yield issues

def plan(a):
    current=Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip()
    if current!=WORKER and not a.local_test:raise RuntimeError('not the approved semiotic worker')
    tax=taxonomy(a.taxonomy);cross=mappings(a.crosswalk,tax)
    with gzip.open(a.run/'snapshot.jsonl.gz','rt',encoding='utf-8') as f:
        inputs=[json.loads(line) for line in f]
    procs=min(cpu_count() or 1,4)
    with ProcessPoolExecutor(max_workers=procs) as pool:
        rows=list(pool.map(partial(prep_row,cross=cross,tax=tax),inputs,chunksize=128))
    generated=list(group_rows(rows,tax));issues=generated.pop()
    groups=generated
    keys=[g['key'] for g in groups]
    if len(keys)!=len(set(keys)):
        dup={k for k,n in Counter(keys).items() if n>1}
        issues.extend(dict(kind='conflicting_group_key',issuer=g['key'],symbols=[p['provider_symbol'] for p in g['profiles']]) for g in groups if g['key'] in dup)
        groups=[g for g in groups if g['key'] not in dup]
    with gzip.open(a.run/'issuer-plan.jsonl.gz','wt',encoding='utf-8',compresslevel=5) as f:
        for g in groups:
            for p in g['profiles']:p.pop('description')
            print(dump(g),file=f)
    (a.run/'worker-review.json').write_text(dump(issues)+'\n')
    stats=dict(worker=current,cpu_processes=procs,profile_inputs=len(rows),in_scope_issuers=len(groups),grouped_listings=sum(len(g['profiles']) for g in groups),
               classifications=sum(bool(g['isic']) for g in groups),review_reasons=Counter(x['kind'] for x in issues),
               grouping_level=Counter(len(g['isic']['code']) if g['isic'] else 0 for g in groups),
               mapping_method=Counter(g['isic']['method'] for g in groups if g['isic']))
    (a.run/'worker-summary.json').write_text(dump(stats)+'\n')
    print(dump(stats),flush=True)

def chunks(rows, n=200):
    for i in range(0,len(rows),n):
        yield rows[i:i+n]

def lookup(cur, anchors):
    by_identifier=defaultdict(list)
    for ns, values in sorted(anchors.items()):
        for batch in chunks(sorted(set(values))):
            marks=','.join(['%s']*len(batch))
            cur.execute(f"""SELECT DISTINCT i.namespace,i.identifier_value,i.entity_id,i.review_status,e.lifecycle_status
                 FROM entity_identifiers i JOIN entities e USING (entity_id)
                 WHERE i.namespace=%s AND i.identifier_value IN ({marks}) AND i.review_status<>'rejected'
                       AND e.entity_type='organization'""",(ns,*batch))
            for m in cur.fetchall():
                by_identifier[(m['namespace'],cik(m['identifier_value']) if ns=='CIK' else m['identifier_value'])].append(m)
    return by_identifier

def resolve_rds(cur, groups, tax, report):
    from metadata_engine.graph import stable_id
    inputs=defaultdict(list)
    for g in groups:
        inputs['LEI'].extend(g['anchors']['lei'])
        for x in g['anchors']['cik']:inputs['CIK'].extend((x,x.lstrip('0')))
        inputs[GROUP_NS].append(g['key'])
    by_id=lookup(cur,inputs)
    assigned={}
    for g in groups:
        identifiers=[('LEI',v) for v in g['anchors']['lei']]+[('CIK',v) for v in g['anchors']['cik']]+[(GROUP_NS,g['key'])]
        signals=[x for ident in identifiers for x in by_id[ident]]
        distinct={x['entity_id'] for x in signals}
        if len(distinct)>1 or any(x['lifecycle_status'] in {'retired','split','merged'} for x in signals):
            report.append(dict(kind='conflicting_or_inactive_rds_identity',issuer=g['key'],name=g['name'],uuids=sorted(str(UUID(bytes=x)) for x in distinct)))
            continue
        chosen=next(iter(distinct),None)
        if chosen is None:
            ns,value=identifiers[0]
            chosen=stable_id(['organization',ns,value]).bytes
        status='matched' if signals else 'new_or_deterministic'
        if chosen not in assigned:
            assigned[chosen]={**g,'uuid':chosen,'action':status,'keys':[g['key']]}
            continue
        # Different worker groups can independently hit the exact same existing UUID.
        base=assigned[chosen]
        old=base['isic'];new=g['isic']
        base['keys'].append(g['key'])
        base['profiles']+=g['profiles']
        for ns in ('lei','cik','isin'):base['anchors'][ns]=sorted(set(base['anchors'][ns]+g['anchors'][ns]))
        if not old:
            base['isic']=new
        elif new and old['code']!=new['code']:
            if old['section']!=new['section']:
                base['isic']=None
                base['industry_conflict']=True
                report.append(dict(kind='rds_merged_company_industry_conflict',issuer=base['key'],codes=[old['code'],new['code']]))
            else:
                code=old['division'] if old['division'] and old['division']==new['division'] else old['section']
                base['isic']={**old,'code':code,'title':tax[code][2],'division':tax[code][1],'method':'consistent_broad_activity',
                              'original_proposed_codes':sorted({old['code'],new['code']})}
        if base.get('industry_conflict'):base['isic']=None
    bad=[uid for uid,g in assigned.items() if len(g['anchors']['cik'])>1 or len(g['anchors']['lei'])>1]
    for uid in bad:
        g=assigned.pop(uid)
        report.append(dict(kind='conflicting_issuer_identifiers_after_registry_lookup',issuer=g['key'],uuid=str(UUID(bytes=uid))))
    return list(assigned.values())

INSERTS = {
 'entities':('entity_id',('entity_id','entity_type','lifecycle_status','created_at')),
 'entity_names':('name_id',('name_id','entity_id','name_original','name_normalized','name_kind','known_at','source_observation_id','evidence_uri','review_status')),
 'entity_identifiers':('identifier_id',('identifier_id','entity_id','namespace','identifier_value','known_at','source_observation_id','evidence_uri','review_status')),
 'engine_assertions':('assertion_id',('assertion_id','entity_id','kind','subject_key','source_observation_id','asserted_value','available_at','recorded_at','evidence_uri')),
 'entity_industry_assertions':('assertion_id',('assertion_id','entity_id','isic_revision','isic_code','basis','review_status','is_primary','source_observation_id','evidence_uri','known_at')),
}

def make_records(groups, now):
    from metadata_engine.graph import stable_id
    records={t:{} for t in INSERTS}
    def add(table, row):
        key=row[0]
        if key in records[table] and row!=records[table][key]:
            raise ValueError(f'conflicting duplicate key in {table}')
        records[table][key]=row
    for g in groups:
        uid=g['uuid']; uuid_s=str(UUID(bytes=uid))
        add('entities',(uid,'organization','provisional',now))
        base=next(p for p in g['profiles'] if p['provider_symbol']==g['anchor_symbol'])
        for p in g['profiles']:
            obs=p['observation_id']; uri=p['evidence_uri']; profile={'source':'eodhd','snapshot_release':p['curated_release'],
                **{k:p.get(k) for k in ('provider_symbol','provider_exchange','primary_ticker','name','country','domicile','security_type',
                   'isin_raw','lei_raw','cik_raw','sector','industry','gics_sector','gics_group','gics_industry','gics_subindustry',
                   'retrieved_at','ingested_at','source_url','raw_sha256')}}
            add('engine_assertions',(digest([KINDS[0],uuid_s,obs]),uid,KINDS[0],uuid_s,obs,dump(profile),p['retrieved_at'],now,uri))
            for ns,val in [('LEI',p['lei']),('CIK',p['cik'])]:
                if val:
                    add('entity_identifiers',(stable_id(['eodhd_registry_identifier',uuid_s,ns,val,obs]).bytes,uid,ns,val,now,obs,uri,'candidate'))
            if not (p['derivative'] or p['name_is_symbol'] or p['non_company_fund']) and p['name']:
                name=p['name'][:1024]
                add('entity_names',(stable_id(['eodhd_registry_name',uuid_s,name,obs]).bytes,uid,name,norm(name)[:1024],'source_label',now,obs,uri,'candidate'))
        for key in g['keys']:
            add('entity_identifiers',(stable_id(['eodhd_registry_group_key',uuid_s,key]).bytes,uid,GROUP_NS,key,now,base['observation_id'],base['evidence_uri'],'candidate'))
        c=g['isic']
        if c:
            obs=c['observation_id'];uri=c['evidence_uri']
            aid=digest([CROSSWALK_VERSION,uuid_s,obs,c['code']])
            add('entity_industry_assertions',(aid,uid,5,c['code'],'inferred','candidate',1,obs,uri,now))
            proof={**c,'industry_assertion_id':aid,'mapping_version':CROSSWALK_VERSION,'classification_scope':'operating_group',
                   'basis':'inferred','source':'eodhd','review_status':'candidate'}
            add('engine_assertions',(digest([KINDS[1],aid]),uid,KINDS[1],uuid_s,obs,dump(proof),now.isoformat(timespec='microseconds')+'Z',now,uri))
    return records

def verify(cur, rows, target_ids=None):
    actual={}
    for table,records in rows.items():
        key, fields=INSERTS[table]
        use=target_ids[table] if target_ids is not None else records
        found=0
        # Verify the critical joins and classification values, not just insert rowcounts.
        index={'entities':('entity_type',),'entity_names':('entity_id','source_observation_id'),
               'entity_identifiers':('entity_id','namespace','identifier_value'),
               'engine_assertions':('entity_id','kind','source_observation_id'),
               'entity_industry_assertions':('entity_id','isic_revision','isic_code','basis','source_observation_id')}[table]
        for subset in chunks(sorted(use),500):
            marks=','.join(['%s']*len(subset))
            cur.execute(f"""SELECT {key},{','.join(index)} FROM {table} WHERE {key} IN ({marks})""",subset)
            for r in cur.fetchall():
                expected=records[r[key]]
                if any(r[col]!=expected[fields.index(col)] for col in index):
                    raise RuntimeError('RDS row does not match staged '+table)
                found+=1
        if found!=len(use):raise RuntimeError(f'RDS verification incomplete {table}: {found}/{len(use)}')
        actual[table]=found
    return actual

def write_report(path, groups, issues):
    with (path/'issuer-review.csv').open('w',encoding='utf-8-sig',newline='') as f:
        table=csv.writer(f)
        table.writerow(['issuer_uuid','company','rds_identity_action','company_key','listing_count','symbols','lei','cik',
                        'isic_rev5','isic_section','isic_division','isic_class','isic_title','mapping_method','evidence_uri','mapping_observation_id'])
        for g in sorted(groups,key=lambda z:z['key']):
            c=g['isic'] or {};code=c.get('code','')
            table.writerow([str(UUID(bytes=g['uuid'])),g['name'],g['action'],g['key'],len(g['profiles']),
                            ' '.join(sorted(p['provider_symbol'] for p in g['profiles'])),' '.join(g['anchors']['lei']),
                            ' '.join(g['anchors']['cik']),code,c.get('section'),c.get('division'),code if len(code)==4 else '',
                            c.get('title'),c.get('method'),c.get('evidence_uri'),c.get('observation_id')])
    failures=defaultdict(list)
    for issue in issues:
        failures[issue.get('issuer')].append(issue['kind'])
    with (path/'issuer-industry-review-needed.csv').open('w',encoding='utf-8-sig',newline='') as f:
        table=csv.writer(f)
        table.writerow(['issuer_uuid','company','issuer_key','symbols','reasons'])
        for g in sorted(groups,key=lambda row:row['key']):
            if not g['isic']:
                table.writerow([str(UUID(bytes=g['uuid'])),g['name'],g['key'],
                       ' '.join(sorted(p['provider_symbol'] for p in g['profiles'])),
                       ', '.join(sorted(set(failures[g['key']]) or {'no_supported_isic'}))])
    with (path/'review-queue.jsonl').open('w',encoding='utf-8') as f:
        for issue in issues:print(dump(issue),file=f)

def database(a):
    from metadata_engine.runtime_db import Database
    config=json.loads((ROOT/'config/metadata-engine.json').read_text())
    manifest=json.loads((a.run/'worker-summary.json').read_text())
    if manifest['worker']!=WORKER:raise RuntimeError('refusing import prepared outside requested EC2 worker')
    with gzip.open(a.run/'issuer-plan.jsonl.gz','rt',encoding='utf-8') as f: groups=[json.loads(line) for line in f]
    if len(groups)!=manifest['in_scope_issuers'] or sum(len(g['profiles']) for g in groups)!=manifest['grouped_listings']:
        raise ValueError('worker issuer plan count mismatch')
    review=json.loads((a.run/'worker-review.json').read_text())
    tax=taxonomy(a.taxonomy)
    if any(g['isic'] and g['isic']['code'] not in tax for g in groups):raise ValueError('invalid staged ISIC code')
    db=Database(config)
    now=datetime.now(timezone.utc).replace(tzinfo=None)
    with db.tx() as c:
        if not a.apply:
            c.execute('SET TRANSACTION READ ONLY')
        else:
            c.execute("SELECT GET_LOCK('optima-eodhd-company-isic-import',10) AS held")
            if c.fetchone()['held']!=1:raise RuntimeError('another EODHD company import holds the lock')
        groups=resolve_rds(c,groups,tax,review)
        data=make_records(groups,now)
        requested={k:len(v) for k,v in data.items()}
        changed={}
        if a.apply:
            for table,(pk,fields) in INSERTS.items():
                batch=list(data[table].values())
                query=f"""INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join(['%s']*len(fields))})
                           ON DUPLICATE KEY UPDATE {pk}={pk}"""
                count=0
                for part in chunks(sorted(batch,key=lambda row:row[0]),300):
                    c.executemany(query,part);count+=c.rowcount
                changed[table]=count
            verify(c,data)
    if a.apply:
        # Fresh connection confirms commit visibility. The advisory lock is released
        # by process exit after the verification and report have been written.
        check=Database(config)
        with check.tx() as c:
            c.execute('SET TRANSACTION READ ONLY')
            verified=verify(c,data)
    else:
        verified={}
    counts=Counter('unclassified' if not g['isic'] else {1:'section',2:'division',4:'class'}[len(g['isic']['code'])] for g in groups)
    summary={'run_mode':'applied' if a.apply else 'dry_run','worker':WORKER,'profile_inputs':manifest['profile_inputs'],
             'issuer_count':len(groups),'grouped_listings':sum(len(g['profiles']) for g in groups),'id_match':Counter(g['action'] for g in groups),
             'classification_depths':counts, 'mapping_methods':Counter(g['isic']['method'] for g in groups if g['isic']),
             'writes_attempted':requested,'new_rds_rows':changed,'verified_rows':verified,'review_reasons':Counter(r['kind'] for r in review)}
    write_report(a.run,groups,review)
    (a.run/('rds-import-summary.json' if a.apply else 'dry-run-summary.json')).write_text(dump(summary)+'\n')
    print(dump(summary),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['snapshot','plan','rds'])
    p.add_argument('run',type=Path)
    p.add_argument('--extra',type=Path)
    p.add_argument('--taxonomy',type=Path,default=ROOT/'config/semiotic-isic-rev5.csv')
    p.add_argument('--crosswalk',type=Path,default=ROOT/'config/eodhd-isic-rev5-crosswalk-v1.txt')
    p.add_argument('--apply',action='store_true')
    p.add_argument('--local-test',action='store_true')
    a=p.parse_args()
    {'snapshot':snapshot,'plan':plan,'rds':database}[a.mode](a)

if __name__=='__main__':main()
