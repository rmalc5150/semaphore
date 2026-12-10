"""Stage review-only issuer ISIC candidates from bounded, already-archived originals."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import argparse
import base64
import csv
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zipfile import ZipFile

from issuer_annual_archive_lookup import BR,CN,DOC,HK,JP,KR,SEC,UK,ROUTES,csvrows,load,write,q
from eodhd_company_rds_import import ACTIVITY,clean,taxonomy
from eodhd_recovery_worker import issuer_norm, same_name

WORKER='i-0bc32e0dd5683f801'
BOARD=Path('/sys/devices/virtual/dmi/id/board_asset_tag')
VERSION='archive-annual-evidence-v1.4'
BUCKET='data-collection-059416028963-us-east-1-an'
ANNUAL_FORMS={'10-K','10-K405','10-KSB','20-F','40-F'}
SHA=re.compile(r'[a-f0-9]{64}\Z')
ACCESSION=re.compile(r'\d{10}-\d{2}-\d{6}\Z')
DATE=re.compile(r'\d{4}-\d{2}-\d{2}\Z')
BYTES=128*1024*1024

def obj(v,default=None):
    try:
        value=json.loads(v) if isinstance(v,str) and v else default if not v else v
        return default if value is None else value
    except (TypeError,ValueError):return default

def event(value):
    value=str(value or '')[:10]
    try:
        if DATE.fullmatch(value):return dt.date.fromisoformat(value).isoformat()
    except ValueError:pass

def ref(x):
    if not isinstance(x,dict):return
    raw=x.get('s3_uri') or x.get('uri') or x.get('key')
    h=str(x.get('sha256') or x.get('raw_sha256') or '')
    if not raw or not SHA.fullmatch(h):return
    if not raw.startswith('s3://'):
        raw=f's3://{BUCKET}/'+(raw if raw.startswith('research-data/') else 'research-data/'+raw)
    u=urlsplit(raw)
    if u.netloc==BUCKET and u.scheme=='s3' and u.path.startswith('/research-data/') and '..' not in u.path.split('/'):
        return {'uri':raw,'sha256':h,'source_url':x.get('source_url'),'bytes':x.get('bytes') or x.get('byte_size')}

def origin_url(p):
    u=urlsplit(str(p or ''))
    return (u.hostname or '').lower(),u.path.rstrip('/').lower()

def same_doc(a,b):
    aa,ap=origin_url(a);ba,bp=origin_url(b)
    return bool(aa and aa==ba and ap and ap==bp)

def native_refs(src,row):
    ans=[]
    if src in (CN,KR):
        r=ref(obj(row.get('primary_document')))
        if r:ans.append(r)
    if src==JP:
        for d in obj(row.get('documents'),[]):
            if str(d.get('type')) in {'1','2'}:
                ans.extend(r for x in d.get('source_evidence',[]) if (r:=ref(x)))
    for x in obj(row.get('refs'),[]):
        r=ref(x)
        if r and same_doc(r.get('source_url'),row.get('source_url')):ans.append(r)
    return unique_refs(ans)

def unique_refs(rows):
    return list({(x['uri'],x['sha256']):x for x in rows}.values())

def acc_url(url):
    host,path=origin_url(url)
    if host not in {'sec.gov','www.sec.gov'}:return None
    m=re.search(r'/data/(\d{1,10})/(\d{10}-?\d{2}-?\d{6})(?:/|[.]txt$)',path)
    if m:
        n=m[2].replace('-','')
        return (m[1].zfill(10),n[:10]+'-'+n[10:12]+'-'+n[12:])
    return None

def load_rows(out,source):
    path=out/(source+'.csv')
    return csvrows(path) if path.exists() else []

def read_sec_registry(recovery,r2):
    rows=load(recovery/'sec-submissions.jsonl')
    p=r2/'r2-sec-submissions.jsonl'
    if p.exists():rows+=load(p)
    by={}
    for r in rows:
        d=r.get('data') or {}
        for f,a,fi,day,period in zip(*[(d.get('filings',{}).get('recent',{}).get(k,[])) for k in ('form','accessionNumber','primaryDocument','filingDate','reportDate')]):
            if f in ANNUAL_FORMS and ACCESSION.fullmatch(a):
                by[(r['cik'],a)]=(f,event(day),event(period),d.get('name'),fi)
    return by

def frozen_rows(out,src):
    """Reuse bounded, checksum-pinned metadata handoffs without publisher reads."""
    local={SEC:'005',HK:'007',JP:'008',CN:'092',KR:'098',UK:'174'}.get(src)
    if not local:return []
    path=out/f'frozen-{local}.json'
    if not path.exists():return []
    payload=obj(path.read_text(),{}).get('frozen',{})
    rows=[]
    for batch in payload.get('batches',[]):
        for r in batch.get('observations',[]):
            pp=r.get('payload',{});d=pp.get('data') or {}; f=d.get('filing') or d
            k=r.get('source_record_id'); at=r.get('event_at') or {}
            b={'filing_id':k,'source_url':r.get('original_url'),'filing_date':at.get('value'),
               'observation_id':r.get('source_observation_id') or r.get('observation_id')}
            arts=[a for a in r.get('raw_artifacts',[]) if a.get('origin')=='first_party_source' and a.get('artifact_kind') in {'primary_document','document','full_text'}]
            if not k:continue
            if src==SEC and pp.get('form') in ANNUAL_FORMS and ACCESSION.fullmatch(k):
                for ir in pp.get('issuer_rows',[]):
                    rows.append({**b,'issuer_key':str(ir.get('cik')).zfill(10),'title':pp['form'],'issuer_name':ir.get('company_name'),
                        'accession':k,'verified_frozen_originals':arts})
            elif src==HK and re.search(ROUTES[HK][2],pp.get('title') or ''):
                stock=str(d.get('STOCK_CODE') or '').strip()
                if stock.isdigit():rows.append({**b,'issuer_key':stock.zfill(5),'title':pp['title'],
                    'issuer_name':d.get('STOCK_NAME'),'verified_frozen_originals':arts})
            elif src==JP and d.get('docTypeCode')=='120':
                rows.append({**b,'issuer_key':(d.get('secCode') or '')[:4],'native_id':d.get('edinetCode'),'title':d.get('docDescription'),
                     'period_end':d.get('periodEnd'),'issuer_name':d.get('filerName'),'verified_frozen_originals':arts})
            elif src in (CN,KR):
                title=f.get('announcementTitle' if src==CN else 'report_nm') or ''
                if re.search(ROUTES[src][2],title):
                    rows.append({**b,'issuer_key':str(f.get('secCode' if src==CN else 'stock_code') or ''),
                         'native_id':f.get('orgId' if src==CN else 'corp_code'),'issuer_name':f.get('secName' if src==CN else 'corp_name'),
                         'title':title,'verified_frozen_originals':arts})
    return rows

def filing_order(f):
    available_period=f.get('period_end') or f.get('filing_date') or (str(f['report_year'])+'-01-01' if f.get('report_year') else '')
    return available_period,f.get('filing_date') or '',f['filing_id']

def gather(out,recovery,r2):
    targets=obj((out/'targets.json').read_text())
    inv=defaultdict(list)
    for uid,t in targets.items():
        for src,options in t['routes'].items():
            for key,b in options.items():inv[(src,key)].append((uid,b))
    sec_reg=read_sec_registry(recovery,r2)
    rows=defaultdict(dict)
    def attach(uid,src,row,basis,raws,match):
        if not row.get('filing_id'):return
        key=(src,row['filing_id'])
        x=rows[uid].get(key)
        if x:
            x['refs']=unique_refs(x['refs']+raws)
            x['observations']=sorted(set(x['observations']+[row.get('observation_id') or ''])-{''})
            if match and not x['identity_verified']:
                x['identity_verified']=True;x['identity_basis']=basis
            return
        rows[uid][key]={'source':src,'filing_id':row['filing_id'],'title':row.get('title') or '',
           'source_url':row.get('source_url'),'filing_date':event(row.get('filing_date')),
           'period_end':event(row.get('period_end')),'issuer_key':row['issuer_key'],'native_issuer_id':None if src=='archived_issuer_annual_report' else row.get('native_id') or row['issuer_key'],
           'source_filer_name':row.get('issuer_name'),'identity_verified':match,'identity_basis':basis,
           'observations':[row['observation_id']] if row.get('observation_id') else [],'refs':raws,
           'archive_index_observed':bool(row.get('observation_id')),'document_error':obj(row.get('document_error'))}
    for source in ROUTES:
        src=SEC if source==DOC else source
        targeted=load_rows(out,'opendart-exact-archive') if source==KR else []
        for row in load_rows(out,source)+frozen_rows(out,source)+targeted:
            key=row['issuer_key']; accession=row.get('accession') or row['filing_id'].rsplit(':',1)[-1]
            if src==SEC:
                if not ACCESSION.fullmatch(accession):continue
                row['filing_id']=accession
                official=sec_reg.get((key,accession))
                if official:
                    row['issuer_name']=row.get('issuer_name') or official[3];row['period_end']=official[2]
                if not row.get('issuer_name'):
                    ns=obj(row.get('issuer_names'),[])
                    if isinstance(ns,list) and len(ns)==1:row['issuer_name']=ns[0]
            identity=row.get('issuer_name') or ''
            refs=native_refs(source,row)+[rr for a in row.get('verified_frozen_originals',[]) if (rr:=ref(a))]
            for uid,basis in inv.get((src,key),()):
                t=targets[uid]
                verified=(basis in ('sec_cik_with_issuer_name','companies_house_number_with_issuer_name') or
                    any(same_name(identity,x) for x in t['aliases']))
                if len(inv[(src,key)])>1 and basis not in {'sec_cik_with_issuer_name','companies_house_number_with_issuer_name'}:
                    verified=False
                if src in (CN,KR) and not refs and re.fullmatch(r'\d{10,20}',row['filing_id']):
                    row['lookup_registry']=True
                attach(uid,src,row,basis if basis.startswith(('sec_cik_with','companies_house')) else
                       row['native_identity_basis'] if verified and row.get('native_identity_basis') else
                       'issuer_name_and_archive_identifier' if verified else basis,refs,verified)
    # The frozen official submissions payload is an independent regulator
    # index snapshot. It supplies accession/date keys, not original documents.
    for (c,a),(form,date,period,name,_) in sec_reg.items():
        if not date or date<'2020-01-01':continue
        for uid,basis in inv.get((SEC,c),()):
            if not any(same_name(name,n) for n in targets[uid]['aliases']):continue
            if (SEC,a) in rows[uid]:continue
            attach(uid,SEC,{'issuer_key':c,'filing_id':a,'filing_date':date,'period_end':period,
                 'source_url':f'https://www.sec.gov/Archives/edgar/data/{int(c)}/{a}.txt','title':form,
                 'issuer_name':name,'observation_id':None},'frozen_sec_submissions_identity',[],True)
    # The original may already exist in a prior worker capture without Athena
    # publication. Reuse the exact form, accession, CIK, date and bytes.
    local=out/'local-originals';local.mkdir(exist_ok=True)
    for file in ('official-document-captures.jsonl','expanded-document-captures.jsonl'):
        path=recovery/file
        if not path.exists():continue
        with path.open() as f:
            for line in f:
                x=json.loads(line);uid=x.get('issuer_uuid')
                e=x.get('evidence') or {};url=e.get('source_url');k=acc_url(url)
                if not k or uid not in targets or k not in sec_reg or not x.get('body_base64'):continue
                c,a=k; form,date,period,name,primary=sec_reg[k]
                if c not in targets[uid]['routes'].get(SEC,{}) or not date or not primary or not origin_url(url)[1].endswith('/'+primary.lower()):continue
                h=e.get('raw_sha256','')
                if not SHA.fullmatch(h):continue
                body=base64.b64decode(x['body_base64'],validate=True)
                if hashlib.sha256(body).hexdigest()!=h:continue
                (local/h).write_bytes(body)
                identity=any(same_name(n,name) for n in targets[uid]['aliases'])
                attach(uid,SEC,{'issuer_key':c,'filing_id':a,'filing_date':date,'period_end':period,
                  'source_url':url,'title':form,'issuer_name':name,'observation_id':None},'archived_primary_and_sec_registrant',
                  [{'uri':f'worker-archive:{file}#sha256={h}','sha256':h,'source_url':url,'bytes':len(body),'prior_capture_observation':e.get('source_observation_id')}],identity)
    path=r2/'r2-captures-manifest.jsonl'
    for x in load(path) if path.exists() else []:
        uid=x.get('issuer_uuid');h=x.get('raw_sha256','');route=x.get('route') or ''
        if uid not in targets or not SHA.fullmatch(h) or x.get('status')!='original_captured':continue
        k=acc_url(x.get('source_url'))
        if k and route.startswith('sec_') and x.get('form') in ANNUAL_FORMS and event(x.get('date')):
            c,a=k
            if x.get('cik')!=c or x.get('accession')!=a or not any(same_name(x.get('registrant_name'),n) for n in targets[uid]['aliases']):continue
            refx={'uri':f'worker-archive:r2-captures-manifest.jsonl#sha256={h}','sha256':h,'source_url':x['source_url'],'bytes':x.get('byte_size'),'prior_capture_observation':x.get('observation_id')}
            if not (r2/'originals'/h).is_file():continue
            (local/h).hardlink_to(r2/'originals'/h) if not (local/h).exists() else None
            attach(uid,SEC,{'issuer_key':c,'filing_id':a,'filing_date':x['date'],'source_url':x['source_url'],
                 'title':x['form'],'issuer_name':x['registrant_name'],'observation_id':None},'archived_primary_and_sec_registrant',[refx],True)
    # Earlier official annual-report captures can also be reused, but only
    # where the previous inspection validated the full report and exact issuer.
    inspection=r2/'r2-document-inspection.jsonl'
    for x in load(inspection) if inspection.exists() else []:
        uid=x.get('issuer_uuid');h=x.get('raw_sha256','')
        if (uid not in targets or not SHA.fullmatch(h) or not x.get('verified_full_report') or
                not x.get('matched_original') or not (r2/'originals'/h).is_file()):continue
        src='archived_issuer_annual_report'
        (local/h).hardlink_to(r2/'originals'/h) if not (local/h).exists() else None
        refx={'uri':f'worker-archive:r2-captures-manifest.jsonl#sha256={h}','sha256':h,'source_url':x['source_url'],
              'bytes':x.get('byte_size'),'prior_capture_observation':x.get('observation_id')}
        attach(uid,src,{'issuer_key':uid,'filing_id':h,'filing_date':x.get('filing_date') or x.get('date'),
              'source_url':x['source_url'],'title':'Verified full issuer annual report',
              'issuer_name':x.get('issuer_name'),'observation_id':None},
               'verified_prior_issuer_report_identity',[refx],True)
        rows[uid][(src,h)]['report_year']=x.get('report_year')
        if x.get('supplemental_validation')=='manual_spot_check_reproduced_against_original' and x.get('excerpt'):
            rows[uid][(src,h)]['reviewed_quote']=x['excerpt']
    # Supplement exact accessions/receipts from the committed metadata engine.
    extra=defaultdict(list)
    for x in load_rows(out,'archived_metadata'):
        refs=obj(x.get('raw_artifacts'),[]) or []
        for a in refs:
            if a.get('artifact_kind') not in ('primary_document','full_text','document') or a.get('origin')!='first_party_source':continue
            if rr:=ref(a):
                extra[(x['source_key'],x['filing_id'])].append(rr)
    for uid,by in rows.items():
        for k,x in by.items():
            x['refs']=unique_refs(x['refs']+extra[k])
    write(out/'filings-plan.json',dict((uid,list(by.values())) for uid,by in rows.items()))
    request={}
    for by in rows.values():
        grouped=defaultdict(list)
        for f in by.values():
            if f['refs']:grouped[f['source']].append(f)
        for fs in grouped.values():
            filing=max(fs,key=filing_order)
            for a in filing['refs'][:3]:
                if a['uri'].startswith('s3://'):request[a['uri']]=a
    write(out/'original-requests.json',request)
    fields=[]
    for src in (SEC,HK,JP,KR,CN,UK):
        keys={f['filing_id'] for by in rows.values() for f in by.values() if f['source']==src and not f['refs']}
        if keys:
            fields.append(f"(source_key={q(src)} AND source_record_id IN ({','.join(map(q,sorted(keys)))}))")
    if fields:
        (out/'archived_metadata.sql').write_text("""SELECT source_key,source_record_id AS filing_id,
 json_format(json_extract(labelled_json,'$.raw_artifacts')) AS raw_artifacts
 FROM optima_metadata_engine.source_observations
 WHERE raw_completeness_status='complete' AND ("""+' OR '.join(fields)+')\n')
    print(json.dumps({'filings':sum(map(len,rows.values())),'issuers':len(rows),'unique_s3_originals':len(request)},ensure_ascii=False),flush=True)

BOOK=Path('/home/ec2-user/semiotic-run/eodhd-industry-recovery-2026-12-10/semiotic-isic-rev5.csv')
NOT_BUSINESS=re.compile(r'risk factors|forward.look(ing)? statements|table of contents|does not constitute|could adversely|we cannot assure|audit evidence|we do not provide a separate opinion|we have obtained is sufficient|with those charged with governance|risk-return profile|accounting policies|legal proceedings|intellectual property (?:claims|rights)|share-based compensation|^part\s+[ivx]+\b|^[※*#]|注册资本|风险提示|주요 위험',re.I)
HEADING=re.compile(r'^(?:(?:item\s+1[ .:—–-]+business|(?:[bＢ][ .：:]\s*)?business overview|overview of (?:our |the )?business|our business|principal activit(?:y|ies)|business review|review of business|who we are|group at a glance|group overview|annual overview|business activities|business description|nature of (?:the |our )?business|事業の内容|事業の概要|事业的内容|主要业务|公司主要业务|报告期内公司从事的主要业务|사업의 내용|사업의 개요)(?:\s+\d+)?)[. :：]*$',re.I)
END=re.compile(r'^item\s+(?:1[abcs]|[2-9]|1[0-9])[. :—–-]|^(?:risk factors|properties|legal proceedings|key information|operating and financial review and prospects|management.s discussion and analysis)[. ]*$',re.I)
CONTEXT=re.compile(r'\b(?:we|the (?:company|group)|our (?:business|principal|main|core|operations)|principal activit(?:y|ies)|main business|core business|[a-z][a-z0-9&.-]{1,20} group)\b|本集團|本集团|本公司|公司主要|主[營营]業務|当社|当グループ|主な事業|당사|회사는|주요 사업',re.I)
ACTION=re.compile(r'\b(?:manufactur\w*|engag\w*|sell\w*|hold(?:s|ing)?|invest\w*|leas\w*|rent\w*|bank\w*|operat\w*|provid\w*|produc\w*|develop\w*|distribut\w*|offer\w*|suppl\w*|design\w*|specializ\w*|focu[ss]\w*|derive\w*)\b|主要业务|主营业务|从事|生[産产]|製造|销售|販売|提供|주요 사업|영위|제조|공급|판매',re.I)
EXPLICIT=re.compile(r'principal activit|principally engaged|primary business|main business|core business|principal business|(?:is|are) a (?:global |leading |major |diversified )?(?:provider|manufacturer|producer|retailer|wholesaler|distributor|supplier|operator|bank)\b|our (?:products|services) (?:are|include)|generate(?:s)? revenue.*primarily|主营业务|主營業務|主要从事|主要な事業|主な事業|주요 사업|주된 사업',re.I)
GROUP=re.compile(r'we.*(?:subsidiar|consolidat)|the group|company and its subsidiaries|consolidated (?:group|financial|operations)|group is (?:a|the)\b|本集團|本集团|连结|連結|当社グループ|연결|지배기업과',re.I)
LEGAL=re.compile(r'principal activit(?:y|ies) of the company\b(?! and (?:its|the))|principal activit(?:y|ies) of [^.]{1,65}\([^)]*company[^)]*\)\s+is|parent company only|company.only|non.consolidated|separate financial statements|母公司|單體|単体|별도재무제표',re.I)
SEGMENT=re.compile(r'operating segments?|segment (?:information|reporting|revenue|sales|results)|revenue (?:by|from) (?:business|reportable|operating)?\s*segment|分部报告|分部報告|分部资料|分部資料|セグメント情報|부문정보|부문 정보|영업부문',re.I)
REVENUE=re.compile(r'net sales|revenues?|turnover|external customers|operating income|营业收入|營業收入|对外交易收入|收益|売上高|外部顧客|매출액|매출',re.I)
GEOG=re.compile(r'geographic(?:al)? (?:information|area)|geography|by country|地区分部|地區分部|地域別',re.I)
ADD_ACT=[
 ('47',r'\b(?:retail (?:sale|sales|dealer) of (?:new and used )?(?:motor vehicles|automobiles)|vehicle dealership|retail grocery)\b'),
 ('28',r'\b(?:manufactur\w*|design\w*)[^.]{0,95}\b(?:HVAC|heating, ventilation|commercial refrigeration equipment)\b'),
 ('64',r'\b(?:banking and financial services provider|unsecured consumer loans|payments?, banking, and credit|financial products and services[^.]{0,80}\bmerchants|issues credit cards|payments and premium lifestyle brand|consumer lending|commercial lending|mortgage lending|mortgage banking)\b'),
 ('80',r'\b(?:provision of security services|private security services)\b'),
 ('73',r'\b(?:online advertising business|advertising agency services)\b'),
 ('10',r'\b(?:refined sugar production|refines raw sugar|manufactur\w* animal feed|animal feeds manufacturing|production of poultry and dairy products)\b'),
 ('55',r'\b(?:hospitality services|hospitality, property|hotel and hospitality operations)\b'),
 ('66',r'\b(?:payment processing services|card processing services|stockbrokerage|securities brokerage|brokerage services)\b'),
 ('49',r'\b(?:freight trucking|rail freight|railway transportation|operates bus services)\b'),
 ('52',r'\b(?:port operations|operation of port terminals|container terminal operations|operates?[^.]{0,50}container terminals?)\b'),
 ('50',r'\b(?:ocean freight transportation|ocean shipping services|operat\w*[^.]{0,45}container ships)\b'),
 ('61',r'电信服务|移动通信服务|移動通信服務|電気通信事業|通信サービス|이동통신 서비스'),
 ('35',r'发电业务|電力供應|火力发电|風力発電事業|태양광 발전사업'),
 ('86',r'医院经营|运营医院|醫療服務|病院を運営|병원을 운영'),
 ('65',r'人寿保险业务|人壽保險業務|損害保険事業|生命保険事業|생명보험업|손해보험업'),
 ('51',r'航空客运|航空客運|航空運送事業|항공운송사업'),
 ('29',r'整车制造|汽車製造|自動車の製造|자동차 제조'),
 ('10',r'食品加工|食品の製造|식품 가공'),
 ('68',r'hold(?:s|ing)? investment properties [^.]{0,110}(?:rental income|lease income)|leases? (?:out )?commercial propert(?:y|ies)|房地产开发|房地產開發|不動産賃貸事業|부동산 임대업'),
 ('07',r'铁矿石开采|鐵礦石開採|铜矿采选|銅鉱山の開発'),
 ('19',r'原油加工及石油制品制造|石油精製事業|석유 정제'),
 ('24',r'钢铁冶炼|鋼鐵製造|鉄鋼の製造|철강 제조'),
 ('26',r'半导体芯片的设计和制造|集成电路制造|半導體製造|半導体の製造|반도체 제조'),
 ('21',r'药品生产|藥品生產|医薬品の製造|의약품 제조'),
]
CUES=[(x[:2],p) for x,p in ACTIVITY]+[(x,re.compile(p,re.I)) for x,p in ADD_ACT if x!='45']

def scope(text):
    # Never infer the consolidated scope from an issuer's market or holding name.
    g=bool(GROUP.search(text));l=bool(LEGAL.search(text))
    return 'mixed_legal_entity_and_consolidated_group' if g and l else 'consolidated_group' if g else 'legal_entity' if l else 'scope_unconfirmed'

def canonical_name_matches(name,text):
    n=issuer_norm(name)
    # The SEC cover is checked separately from the activity passage.
    return len(n)>=6 and n in issuer_norm(text)

def svg_free(node):
    return clean(' '.join(node.itertext()))

def html_units(raw,member=None):
    from lxml import html, etree
    enc=None
    declaration=re.match(rb"""\s*<\?xml[^>]*?encoding=["']([A-Za-z0-9._-]+)["'][^>]*?\?>""",raw[:600],re.I)
    if declaration:
        candidates=[declaration[1].decode('ascii'),'utf-8','cp949']
        for check in dict.fromkeys(candidates):
            try:
                raw=raw[declaration.end():].decode(check).encode('utf-8');enc='utf-8';break
            except (LookupError,UnicodeError):continue
    root=html.fromstring(raw,parser=html.HTMLParser(recover=True,no_network=True,encoding=enc))
    for bad in root.xpath('//script|//style|//noscript|//*[local-name()="ix:hidden" or local-name()="ix:header"]'):
        if bad.getparent() is not None:bad.drop_tree()
    tree=root.getroottree()
    units=[];tables=[];near=''
    for n in root.xpath('//h1|//h2|//h3|//h4|//p|//title|//div[not(descendant::p or descendant::div or descendant::table)]|//table[not(ancestor::table)]|//*[local-name()="title"]'):
        tag=str(n.tag).lower()
        if tag=='table':
            trs=n.xpath('.//tr[not(ancestor::table[ancestor::table])]')
            title=svg_free(n)[:1600]
            if SEGMENT.search(near+' '+title) and not GEOG.search(near[-450:]):
                h=[];cells=[]
                for i,tr in enumerate(trs[:125],1):
                    vals=[svg_free(x)[:280] for x in tr.xpath('./td|./th')]
                    if not vals or not any(vals):continue
                    if len(h)<5 and (tr.xpath('./th') or re.search(r'\b20\d{2}\b|in (?:millions|thousands)|百万円|千元|万元', ' '.join(vals),re.I)):
                        h.append(vals)
                        if tr.xpath('./th') and not tr.xpath('./td'):continue
                    if any(re.search(r'\d',v) for v in vals[1:]):cells.append({'row':i,'cells':vals})
                if cells and REVENUE.search(title+' '+near):
                    tables.append({'locator':{'type':'html_table','xpath':tree.getpath(n),'archive_member':member},
                      'context':near[-760:],'header_rows':h,'rows':cells[:20],'scope':'segment_note','rows_truncated':len(cells)>20})
            continue
        if n.xpath('ancestor::table'):continue
        value=svg_free(n)
        if value:
            if not units or units[-1]['text']!=value:
                units.append({'text':value,'locator':{'type':'html_block','xpath':tree.getpath(n),'archive_member':member}})
            near=(near+' '+value)[-1100:]
    if not units:
        txt=svg_free(root)
        if txt:units=[{'text':txt,'locator':{'type':'html_block','xpath':'/','archive_member':member}}]
    return units,tables

def sec_primary(raw,filing):
    source=filing.get('source_url') or ''
    if b'<SEC-HEADER>' in raw[:200000] or b'<IMS-HEADER>' in raw[:200000]:
        from re import finditer,search
        # Old SEC copies may use IMS headers and variable case.
        mt=re.search(rb'</(?:SEC|IMS)-HEADER>',raw[:300000],re.I)
        if not mt:raise ValueError('missing_submission_header_end')
        header=raw[:mt.end()].decode('ascii','replace')
        found=set(x.zfill(10) for x in re.findall(r'(?:CENTRAL INDEX KEY:|<CIK>)\s*([0-9]+)',header,re.I))
        if filing['filing_id'] not in header or filing['issuer_key'] not in found:raise ValueError('submission_accession_or_cik_mismatch')
        if not re.search(rb'</(?:SEC|IMS)-DOCUMENT>\s*$',raw,re.I):raise ValueError('truncated_submission')
        choices=[]; exhibits=[]
        for m in finditer(rb'<DOCUMENT>(.*?)</DOCUMENT>',raw,re.S|re.I):
            types=search(rb'<TYPE>\s*([^\s<]+)',m[1],re.I)
            filename=search(rb'<FILENAME>\s*([^\s<]+)',m[1],re.I)
            body=search(rb'<TEXT>(.*?)</TEXT>',m[1],re.S|re.I)
            if not types or not body:continue
            t=types[1].decode('ascii','replace').upper(); n=filename[1].decode('ascii','replace') if filename else t
            if t==filing['title']:choices.append((n,body[1]))
            elif filing['title']=='40-F' and t.startswith('EX-99') and n.lower().endswith(('.htm','.html')):exhibits.append((n,body[1]))
        if not choices:raise ValueError('annual_primary_member_missing')
        return choices+exhibits[:6]
    if acc_url(source)!=(filing['issuer_key'],filing['filing_id']):raise ValueError('primary_url_does_not_bind_issuer_accession')
    if not re.search(rb'<(?:html|head|body|document)[\s>]',raw[:50000],re.I):raise ValueError('not_original_annual_html')
    if not re.search(rb'</(?:html|document|body)>\s*$',raw[-16000:],re.I):raise ValueError('truncated_primary_html')
    return [(urlsplit(source).path.rsplit('/',1)[-1],raw)]

def pdf_units(raw):
    import logging
    logging.getLogger('pypdf').setLevel(logging.ERROR)
    from pypdf import PdfReader
    if b'%%EOF' not in raw[-4096:]:raise ValueError('truncated_pdf')
    def pages_via_pdfium():
        import pypdfium2 as pdfium
        with pdfium.PdfDocument(raw) as pdf:
            if len(pdf)>430:raise ValueError('pdf_page_limit')
            for i in range(len(pdf)):
                page=pdf[i]
                try:
                    text=page.get_textpage()
                    try: yield text.get_text_range()
                    finally: text.close()
                finally: page.close()
    def pages_via_python():
        reader=PdfReader(io.BytesIO(raw),strict=False)
        if reader.is_encrypted and not reader.decrypt(''):raise ValueError('encrypted_pdf')
        if len(reader.pages)>430:raise ValueError('pdf_page_limit')
        for p in reader.pages:yield p.extract_text() or ''
    try:
        texts=list(pages_via_pdfium());parser='pdfium'
    except (ImportError,RuntimeError,OSError,AttributeError,TypeError):
        texts=list(pages_via_python());parser='pypdf'
    units=[];work=[]
    for i,t in enumerate(texts,1):
        if not t.strip():continue
        ps=[]
        for j,l in enumerate(t.splitlines(),1):
            value=clean(l)
            if not value:continue
            loc={'type':'pdf_page_lines','page':i,'start_line':j,'end_line':j,'parser':parser}
            ps.append({'text':value,'locator':loc})
        # Combine wrapped sentences only within an original page while
        # retaining precise start/end line coordinates.
        pending=[]
        for p in ps:
            val=p['text']
            if pending and (HEADING.fullmatch(val) or len(' '.join(x['text'] for x in pending))>580):
                units.append(join_lines(pending));pending=[]
            if HEADING.fullmatch(val):
                units.append(p);continue
            pending.append(p)
            if re.search(r'[。.!?]\s*$',val) or len(pending)>=6:
                units.append(join_lines(pending));pending=[]
        if pending:units.append(join_lines(pending))
        if SEGMENT.search(t) and REVENUE.search(t) and not (GEOG.search(t) and not re.search(r'operating segment|reportable segment|分部报告|セグメント情報|영업부문',t,re.I)):
            work.append(i)
    if sum(len(a['text']) for a in units)<500:raise ValueError('pdf_no_extractable_text_or_ocr_needed')
    tables=[]
    if work:
        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(raw)) as pdf:
                for page_no in work[:8]:
                    for j,table in enumerate(pdf.pages[page_no-1].extract_tables(),1):
                        if not table:continue
                        vals=[[clean(c)[:240] for c in row] for row in table]
                        if not re.search(r'\d', ' '.join(' '.join(z) for z in vals)):continue
                        if not REVENUE.search(' '.join(' '.join(z) for z in vals)):continue
                        tables.append({'locator':{'type':'pdf_table','page':page_no,'table':j},
                            'header_rows':vals[:3],'rows':[{'row':k,'cells':row} for k,row in enumerate(vals[:22],1)],
                            'rows_truncated':len(vals)>22,'scope':'segment_note'})
        except (ValueError,ImportError,RuntimeError):pass
    # Some native PDFs have borderless tables. Preserve the exact text rows,
    # locator and nearby labels instead of fabricating cell boundaries.
    table_pages={r['locator']['page'] for r in tables}
    for page_no in work:
        if page_no in table_pages:continue
        lines=[(i,clean(s)) for i,s in enumerate(texts[page_no-1].splitlines(),1)]
        rx=re.compile(r'^\W*(?:(?:external|inter.?segment|total|internal|segment) (?:sales|revenue)|revenue from external customers|(?:operating )?segment (?:result|operating profit)|营业收入|營業收入|外部顧客|매출액)',re.I)
        rows=[{'row':i,'text':line} for i,line in lines if rx.search(line) and len(re.findall(r'\d[,.\d]*',line))>=2]
        if not rows:continue
        first=rows[0]['row']
        headers=[{'row':i,'text':line} for i,line in lines if max(1,first-18)<=i<first and line]
        tables.append({'locator':{'type':'pdf_segment_text_rows','page':page_no,'parser':parser},
                        'header_rows':headers,'rows':rows[:20],'scope':'segment_note','cell_alignment':'not_asserted','rows_truncated':len(rows)>20})
    return units,tables

def join_lines(ps):
    loc=dict(ps[0]['locator']);loc['end_line']=ps[-1]['locator']['end_line']
    return {'text':' '.join(p['text'] for p in ps), 'locator':loc}

def parse(raw,f):
    if raw.startswith(b'%PDF-'):return pdf_units(raw)
    if raw.startswith(b'PK\x03\x04') and f['source'] in (JP,KR):
        results=[];tables=[]
        with ZipFile(io.BytesIO(raw)) as z:
            files=[p for p in z.infolist() if not p.is_dir()]
            if any(p.flag_bits&1 or p.filename.startswith(('/',chr(92))) or '..' in p.filename.replace(chr(92),'/').split('/') for p in files):
                raise ValueError('zip_member_path_or_encryption_invalid')
            if len(files)>5000 or sum(p.file_size for p in files)>250*1024*1024:raise ValueError('zip_expansion_limit')
            if f['source']==JP:
                subset=[p for p in files if '/PublicDoc/' in p.filename and p.filename.lower().endswith(('.htm','.html','.xhtml'))]
            else:
                subset=sorted((p for p in files if p.filename.lower().endswith('.xml')),key=lambda p:-p.file_size)
                if not subset or any(not re.match(re.escape(f['filing_id'])+r'(?!\d)',Path(p.filename).stem) for p in subset):
                    raise ValueError('dart_zip_receipt_xml_member_mismatch')
            for p in subset[:45]:
                data=z.read(p)
                if f['source']==KR and b'<!ENTITY' in data.replace(bytes([0]),b'').upper():
                    raise ValueError('dart_zip_xml_entities_rejected')
                u,t=html_units(data,p.filename);results.extend(u);tables.extend(t)
        if not results:raise ValueError('annual_archive_contains_no_supported_narrative')
        return results,tables
    if f['source']==SEC:
        data=sec_primary(raw,f)
        u=[];t=[]
        for n,block in data:
            if not re.search(rb'<(?:html|body|div|p)[\s>]',block[:300000],re.I):
                txt=clean(block.decode('cp1252','replace'))
                if len(txt)>500:u.extend({'text':clean(l),'locator':{'type':'sec_plaintext_line','line':i,'archive_member':n}} for i,l in enumerate(block.decode('cp1252','replace').splitlines(),1) if clean(l))
                continue
            a,b=html_units(block,n);u+=a;t+=b
        if not u:raise ValueError('annual_primary_text_not_readable')
        return u,t
    if re.search(rb'<(?:html|body)[\s>]',raw[:60000],re.I):return html_units(raw)
    raise ValueError('original_format_not_supported')

def evidence_pass(units):
    section=None;last=-1000;parts=[]
    for i,u in enumerate(units):
        val=u['text']
        if END.search(val) and len(val)<130:section=None
        if HEADING.fullmatch(val):
            last=i;section=val;continue
        if NOT_BUSINESS.search(val) and (len(val)<220 or not EXPLICIT.search(val)):continue
        minimum=24 if re.search(r'[\u3000-\u9fff\uac00-\ud7af]',val) else 38
        if len(val)<minimum or len(val)>12000 or not CONTEXT.search(val) or not ACTION.search(val):continue
        explicit=bool(EXPLICIT.search(val))
        within=section and i-last<=125
        actor=CONTEXT.search(val);action=ACTION.search(val)
        if not (explicit or within or (i<180 and actor.start()<75 and action.start()<190)):continue
        clauses=re.split(r'(?<=[.!?。])\s+(?=[A-Z\u3000-\u9fff])',val)
        good=[x for x in clauses if CONTEXT.search(x) and ACTION.search(x) and not NOT_BUSINESS.search(x)]
        phrase=' '.join(good[:3]) if good else val
        if not phrase or len(phrase)<minimum:continue
        part={'passage_no':i+1,'locator':u['locator'],'text':phrase[:1250],'section_heading':section if within else None,
          'scope':scope(phrase),'explicit_principal_activity':explicit,'sequence':i}
        matched=[]
        for code,pat in CUES:
            if m:=pat.search(part['text']):matched.append({'division':code,'exact_cue':m.group(0)})
        part['isic_cues']=matched
        score=3*explicit+2*bool(within)+bool(actor.start()<40)+bool(action.start()<120)+bool(matched)
        parts.append((score,i,part))
    return [p for _,_,p in sorted(parts,key=lambda z:(-z[0],z[1]))[:12]]

def reviewed_segment(root,raw,h):
    rules_path=root/'segment-review-rules.json'
    if not rules_path.exists() or not raw.startswith(b'%PDF-'):return None
    rules=obj(rules_path.read_text(),{}); review=rules.get(h)
    if not review:return None
    import pypdfium2 as pdfium
    page_no=review['page']; quotes=[]
    with pdfium.PdfDocument(raw) as pdf:
        page=pdf[page_no-1]
        try:
            text=page.get_textpage()
            try: ls=text.get_text_range().splitlines()
            finally: text.close()
        finally: page.close()
    for lineno,signal in review['lines']:
        if lineno>len(ls) or clean(signal) not in clean(ls[lineno-1]):return None
        quotes.append({'passage_no':None,'locator':{'type':'pdf_page_lines','page':page_no,'start_line':lineno,'end_line':lineno,'parser':'pdfium'},
          'text':clean(ls[lineno-1]),'section_heading':'Operating segment note','cue':signal})
    return {k:v for k,v in review.items() if k!='lines'}|{'evidence':quotes}

def assess(task):
    uid,f,t,root=task
    refx=f['reference']; h=refx['sha256']; p=root/('archive-by-sha' if refx['uri'].startswith('s3://') else 'local-originals')/h
    try:
        if not p.is_file():return (uid,f,{'status':'original_unreadable','reason':'verified_bytes_not_staged'})
        if not 0<p.stat().st_size<=BYTES:raise ValueError('original_size_limit')
        raw=p.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=h:raise ValueError('original_checksum_mismatch')
        units,tables=parse(raw,{**f,'source_url':refx.get('source_url') or f['source_url']})
        if sum(len(q['text']) for q in units)<500:raise ValueError('original_contains_insufficient_text')
        verified=f['identity_verified']
        cover=' '.join(u['text'] for u in units[:35])[:15000]
        if not verified and f['source'] in (SEC,HK,CN,JP,KR):
            verified=any(canonical_name_matches(name,cover) for name in t['aliases'])
        if f['source']==SEC and f['title'] not in ANNUAL_FORMS:raise ValueError('not_an_annual_form')
        if f['source'] in (HK,CN) and not re.search(r'annual report|年度报告|年度報告|年報|annual results and report',' '.join(u['text'] for u in units[:140]),re.I):
            return (uid,f,{'status':'activity_still_unclear','reason':'original_does_not_attest_full_annual_report','identity_verified':verified})
        parts=evidence_pass(units)
        review=reviewed_segment(root,raw,h)
        if f.get('reviewed_quote'):
            quote=clean(f['reviewed_quote'])
            for i,u in enumerate(units):
                if quote.casefold() not in u['text'].casefold():continue
                cues=[{'division':code,'exact_cue':m.group(0)} for code,pat in CUES if (m:=pat.search(quote))]
                parts.insert(0,{'passage_no':i+1,'text':quote,'locator':u['locator'],'scope':scope(quote),
                  'explicit_principal_activity':bool(EXPLICIT.search(quote)),'section_heading':None,
                  'sequence':i,'isic_cues':cues,'previously_reviewed':True})
                break
        return (uid,f,{'status':'usable_business_passage' if parts else 'activity_still_unclear',
            'reason':None if parts else 'no_issuer_operating_activity_passage',
            'identity_verified':verified,'business_passages':parts,'segment_tables':tables[:12],
            'scope':scope(' '.join(x['text'] for x in parts[:3])),'text_units':len(units),'segment_review':review})
    except (Exception,) as e:
        # Keep audit reasons bounded and avoid echoing filenames, raw bytes or credentials.
        reason=str(e) if isinstance(e,ValueError) and re.fullmatch('[a-z0-9_]+',str(e)) else type(e).__name__
        return (uid,f,{'status':'original_unreadable','reason':reason})

def choose(p,x,tax):
    """Conservative transparent division shortlist from affirmative operating evidence."""
    review=x.get('segment_review') or {}
    if review.get('hold'):return None,review['hold']
    if review.get('code') in tax:
        code=review['code'];section,division,title=tax[code]
        return {'isic_revision':5,'isic_code':code,'isic_section':section,'isic_division':division or None,
                'isic_title':title,'method':'reviewed_original_operating_segment_evidence','method_version':VERSION,
                'review_status':'candidate','scope':review['scope'],'filing_date_status':'reported' if p.get('filing_date') else 'not_recorded',
                'evidence':review['evidence'],'decision_basis':review['basis']},None
    good=[]
    for a in x.get('business_passages',[]):
        text=a['text']
        if not a.get('explicit_principal_activity') and not a.get('section_heading'):continue
        if re.search(r'\b(?:competitors?|competit(?:ion|ive)|business partners?|suppliers?|customers? (?:are|include)|termination|formerly|historically|before the (?:acquisition|merger)|ceased|discontinued|may engage|we intend|we plan to enter)\b', text,re.I) and not a.get('explicit_principal_activity'):continue
        if NOT_BUSINESS.search(text):continue
        if re.search(r'\b(?:ceased|formerly|we started|historically|at that time|will be|expects? to|plans? to|intends? to)\b',text,re.I):continue
        for cue in a['isic_cues']:
            if cue['division'] in tax:
                good.append((2 if a['explicit_principal_activity'] else 1,a,cue))
    if not good:return None,'no_unambiguous_principal_activity_to_isic_mapping'
    strong=[r for r in good if r[0]==2] or good
    divisions={r[2]['division'] for r in strong}
    if len(divisions)>1:
        sections={tax[c][0] for c in divisions}
        if len(sections)>1:return None,'multiple_competing_activity_sections'
        code=next(iter(sections))
        supporting=strong[:3]
    else:
        code=next(iter(divisions));supporting=strong[:2]
    if not any(r[0]==2 for r in supporting):
        locs={json.dumps(r[1]['locator'],sort_keys=True) for r in strong}
        if len(locs)<2:return None,'single_non_principal_activity_mention'
    scope_all={r[1]['scope'] for r in supporting}-{'scope_unconfirmed'}
    if len(scope_all)>1 or 'mixed_legal_entity_and_consolidated_group' in scope_all:return None,'conflicting_group_and_legal_entity_scope'
    actual=next(iter(scope_all),x.get('scope','scope_unconfirmed'))
    if actual=='mixed_legal_entity_and_consolidated_group':actual='scope_unconfirmed'
    reported_year=p.get('report_year') or int((p.get('period_end') or p.get('filing_date') or '0000')[:4])
    if reported_year and reported_year<2023:return None,'historical_activity_only'
    if not reported_year:return None,'filing_period_not_established'
    section,division,title=tax[code]
    return {'isic_revision':5,'isic_code':code,'isic_section':section,'isic_division':division or None,
       'isic_title':title,'method':'filing_activity_cue_conservative','method_version':VERSION,
       'review_status':'candidate','scope':actual,'filing_date_status':'reported' if p.get('filing_date') else 'not_recorded',
       'supported_divisions':sorted(divisions),'evidence':[{'passage_no':r[1]['passage_no'],'locator':r[1]['locator'],
             'text':r[1]['text'],'section_heading':r[1]['section_heading'],'cue':r[2]['exact_cue']} for r in supporting]},None

def write_csv(path,rows,header):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=header,extrasaction='ignore');writer.writeheader()
        for row in rows:writer.writerow(row)

def write_jsonl(path,rows):
    with path.open('w',encoding='utf-8') as f:
        for r in rows:print(json.dumps(r,ensure_ascii=False),file=f)

def evaluate(out):
    targets=obj((out/'targets.json').read_text()); plan=obj((out/'filings-plan.json').read_text())
    audit={x['uri']:x for x in obj((out/'original-read-audit.json').read_text(),[])} if (out/'original-read-audit.json').exists() else {}
    decisions=obj((out/'query-audit.json').read_text(),[]) if (out/'query-audit.json').exists() else []
    dart_audit=obj((out/'opendart-archive-audit.json').read_text(),[]) if (out/'opendart-archive-audit.json').exists() else []
    dart_searched={d.get('issuer_uuid') for d in dart_audit if d.get('status') in ('000','013') and d.get('full_index_enumerated') and
        (not d.get('corporate_name_confirmation_required') or any(same_name(d.get('english_corporate_name'),n) for n in targets.get(d.get('issuer_uuid'),{}).get('aliases',[])))}
    completed={x['route'] for x in decisions if x['state']=='SUCCEEDED'}
    tax=taxonomy(BOOK)
    outcomes=defaultdict(list);tasks=[]
    def insert(uid,f,r):
        outcomes[uid].append({**f,**r})
    for uid,fs in plan.items():
        # Pick the latest archived original per source, plus newer index-only
        # observations (recorded as gaps). Do not quietly backdate a usable result.
        groups=defaultdict(list)
        for f in fs:groups[f['source']].append(f)
        for group in groups.values():
            group.sort(key=filing_order,reverse=True)
            attempted=0
            missing_kept=0
            for f in group:
                if not f['refs']:
                    if missing_kept<3:
                        insert(uid,f,{'status':'original_missing','reason':'annual_index_match_no_exact_archived_original'})
                        missing_kept+=1
                    continue
                if attempted>=1:continue
                attempted+=1
                for r in f['refs'][:3]:
                    entry={**f,'reference':r}
                    status=audit.get(r['uri'],{}).get('status')
                    if r['uri'].startswith('s3://') and status!='read':
                        insert(uid,entry,{'status':'original_missing' if status in {'s3_NoSuchKey','s3_404','s3_NotFound'} else 'original_unreadable',
                              'reason':status or 'archive_read_not_verified'})
                    else:tasks.append((uid,entry,targets[uid],out))
    cache_path=out/'assessment-cache.json'
    cache=obj(cache_path.read_text(),{}) if cache_path.exists() else {}
    def cache_key(uid,f):
        return json.dumps([VERSION,uid,f['source'],f['filing_id'],f['reference']['sha256'],
          f.get('identity_verified'),f.get('title'),f.get('source_url'),f.get('reviewed_quote')])
    # Import assessment data from this run's earlier interim extraction.
    prev=out/'annual-filing-evidence.jsonl'
    if prev.exists():
        for p in load(prev):
            if p.get('reference') and p['status'] in ('usable_business_passage','activity_still_unclear'):
                base=next((x for x in plan.get(p['issuer_uuid'],[]) if x['filing_id']==p['filing_id'] and x['source']==p['source']),None)
                if not base or p.get('identity_basis')!=base.get('identity_basis') or p.get('assessment_version')!=VERSION:continue
                entry={**base,'reference':p['reference']}
                cache.setdefault(cache_key(p['issuer_uuid'],entry),{k:p[k] for k in ('status','reason','identity_verified','business_passages','segment_tables','scope','text_units','segment_review') if k in p})
    remaining=[]
    for uid,f,t,root in tasks:
        k=cache_key(uid,f)
        if k in cache:insert(uid,f,cache[k])
        else:remaining.append((uid,f,t,root))
    print(json.dumps({'worker':WORKER,'originals_to_parse':len(remaining),'assessments_reused':len(tasks)-len(remaining)},ensure_ascii=False),flush=True)
    with ProcessPoolExecutor(max_workers=4) as pool:
        for uid,f,r in pool.map(assess,remaining,chunksize=1):
            insert(uid,f,r)
            if r['status']!='original_unreadable':cache[cache_key(uid,f)]=r
    write(cache_path,cache)
    cvm_path=out/'cvm-issuer-matches.jsonl'
    cvm_matches={r['issuer_uuid']:r for r in load(cvm_path)} if cvm_path.exists() else {}
    companies=[];staged=[];archive=[];source=defaultdict(Counter)
    for uid,t in targets.items():
        fs=outcomes[uid]; base={'issuer_uuid':uid,'name':t['name']}
        for f in fs:
            archive.append({**base,**f,'assessment_version':VERSION})
            source[f['source']][f['status']]+=1
        usable=[f for f in fs if f['status']=='usable_business_passage' and f['identity_verified']]
        usable.sort(key=lambda f:(f.get('period_end') or f.get('filing_date') or (str(f['report_year'])+'-01-01' if f.get('report_year') else ''),bool(f.get('filing_date')),f['filing_id']),reverse=True)
        reason='no_route_identifier'
        state='issuer_id_unresolved'
        selected=(usable or sorted(fs,key=lambda f:(f.get('filing_date') or '',f.get('filing_id','')),reverse=True) or [{}])[0]
        if usable:
            f=selected
            c,reason=choose(f,f,tax)
            state='isic_candidate_staged' if c else 'activity_still_unclear'
            if c:
                r=f['reference']; provenance={'source':f['source'],'native_issuer_id':f['native_issuer_id'],
                    'identity_basis':f['identity_basis'],'original_uri':r['uri'],'original_sha256':r['sha256'],
                    'source_url':r.get('source_url') or f['source_url'],'source_observation_ids':f['observations'],
                    'prior_capture_observation':r.get('prior_capture_observation'),'filing_id':f['filing_id'],
                    'filing_date':f['filing_date'],'period_end':f['period_end'],'report_year':f.get('report_year')}
                staged.append({**base,**c,**provenance,'segment_tables':f['segment_tables']})
        elif fs:
            readable=[f for f in fs if f['status'] in ('usable_business_passage','activity_still_unclear')]
            verified=[f for f in fs if f.get('identity_verified')]
            if readable and not any(f.get('identity_verified') for f in readable):state,reason='issuer_identity_needs_review','native_security_code_or_cik_lacks_filer_corroboration'
            elif readable:state,reason='activity_still_unclear','no_issuer_operating_activity_passage'
            elif any(f['status']=='original_unreadable' for f in fs):state,reason='original_unreadable','archived_original_not_successfully_parsed_or_read'
            else:state,reason='original_missing','annual_index_found_only_no_readable_authoritative_original_archived'
        elif uid in cvm_matches:
            state,reason='activity_still_unclear','cvm_annual_statement_index_only_no_business_narrative'
            rr=cvm_matches[uid];selected={'source':BR,'filing_id':rr['archived_filing_id'],'filing_date':rr['filing_date'],'reference':{'uri':rr['original_uri']}}
        elif (set(t['routes']) & completed) or uid in dart_searched:
            state,reason='annual_filing_not_found','no_annual_filing_match_in_queried_committed_archive'
        elif t['routes'] and not (set(t['routes'])-{BR}):
            state,reason='issuer_id_unresolved','no_verified_cvm_identifier_or_annual_narrative_route'
        elif t['routes']:state,reason='archive_route_not_checked','query_did_not_finish_or_route_missing'
        if t['cik_conflict'] and not fs and state=='issuer_id_unresolved':reason='conflicting_ciks'
        companies.append({**base,'status':state,'reason':reason,'routes':json.dumps(t['routes'],ensure_ascii=False),
           'filing_id':selected.get('filing_id'),'filing_date':selected.get('filing_date'),
           'source':selected.get('source'),'original_uri':(selected.get('reference') or {}).get('uri'),
           'segment_tables':len(selected.get('segment_tables',[])),
           'activity_passages':len(selected.get('business_passages',[])),
           'newer_index_only':any(f['status']=='original_missing' and bool(f.get('filing_date')) and f.get('filing_date','')>(selected.get('filing_date') or '9999') for f in fs)})
    crosswalk=[]; matched=defaultdict(list)
    for a in archive:
        matched[(a['issuer_uuid'],a['source'],a['native_issuer_id'])].append(a)
    for (uid,src,key),rows in matched.items():
        a=max(rows,key=lambda r:(bool(r.get('identity_verified')),filing_order(r)))
        crosswalk.append({'issuer_uuid':uid,'name':a['name'],'source':src,'native_issuer_id':key,'archive_lookup_key':a['issuer_key'],
          'filer_name':a.get('source_filer_name'),'identity_status':'corroborated' if a.get('identity_verified') else 'held',
          'identity_basis':a['identity_basis'],'filing_id':a['filing_id'],'filing_date':a.get('filing_date'),'source_url':a.get('source_url')})
    for uid,r in cvm_matches.items():
        crosswalk.append({'issuer_uuid':uid,'name':targets[uid]['name'],'source':BR,'native_issuer_id':r['native_issuer_id'],
           'archive_lookup_key':r['cnpj'],'filer_name':r['issuer_legal_name'],'identity_status':'corroborated',
           'identity_basis':r['method'],'filing_id':r['archived_filing_id'],'filing_date':r['filing_date'],'source_url':r['source_url']})
    write_csv(out/'issuer-identifier-matches.csv',crosswalk,'issuer_uuid name source native_issuer_id archive_lookup_key filer_name identity_status identity_basis filing_id filing_date source_url'.split())
    write_jsonl(out/'annual-filing-evidence.jsonl',archive)
    write_jsonl(out/'staged-isic-candidates.jsonl',staged)
    summary_fields='issuer_uuid name status reason routes source filing_id filing_date original_uri segment_tables activity_passages newer_index_only'.split()
    write_csv(out/'issuer-summary.csv',companies,summary_fields)
    candidates=[{**r,'passage':r['evidence'][0]['text'],'locator':json.dumps(r['evidence'][0]['locator'],ensure_ascii=False),'segment_table_count':len(r['segment_tables'])} for r in staged]
    write_csv(out/'staged-isic-candidates.csv',candidates,
      'issuer_uuid name isic_code isic_section isic_division isic_title scope filing_date filing_date_status period_end report_year source native_issuer_id identity_basis filing_id source_url original_uri original_sha256 passage locator segment_table_count'.split())
    source_rows=[]
    for src in sorted(set(ROUTES)|set(source)|{BR}):
        cc=source[src];source_rows.append({'source':src,'committed_query_state':next((d['state'] for d in decisions if d['route']==src),'not_queried'),
           'routed_issuers':sum(src in t['routes'] for t in targets.values()),**cc,'staged_candidates':sum(s['source']==src for s in staged)})
    write_csv(out/'source-archive-coverage.csv',source_rows,'source committed_query_state routed_issuers usable_business_passage activity_still_unclear original_missing original_unreadable staged_candidates'.split())
    summary={'run_version':VERSION,'worker_instance':WORKER,'issuer_count':len(companies),'statuses':dict(Counter(c['status'] for c in companies)),
       'filing_outcomes':dict(Counter(c['status'] for c in archive)),
       'verified_business_passage_issuers':sum(any(x.get('identity_verified') and x['status']=='usable_business_passage' for x in a) for a in outcomes.values()),
       'issuers_with_segment_rows':sum(any(x.get('segment_tables') and x.get('identity_verified') for x in a) for a in outcomes.values()),
       'issuers_with_corroborated_archive_identity':len({r['issuer_uuid'] for r in crosswalk if r['identity_status']=='corroborated'}),
       'staged_candidates':len(staged),'candidates_with_segment_rows':sum(bool(a['segment_tables']) for a in staged),
       'original_requests':len(audit),'cvm_issuer_identity_matches':len(cvm_matches),'dart_exact_issuer_discovery_checks':len(dart_searched),'rds_rows_written':0,'new_publisher_original_downloads':0}
    write(out/'run-summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=('plan','evaluate'))
    for name in ('output','recovery','prior_r2'):p.add_argument(name,type=Path)
    a=p.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('worker identity check failed')
    if a.stage=='plan':gather(a.output,a.recovery,a.prior_r2)
    else:evaluate(a.output)
if __name__=='__main__':main()
