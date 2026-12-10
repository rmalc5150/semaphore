"""Targeted official OpenDART identity/discovery to preexisting archive originals."""
import csv
from datetime import datetime,timezone
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode
from zipfile import ZipFile

BASE='https://opendart.fss.or.kr'
CORPS='https://engopendart.fss.or.kr/engapi/corpCode.xml'
SOURCE='south_korea_fss_opendart'

def requests_for(root):
    from lxml import etree
    from eodhd_recovery_worker import same_name
    from issuer_annual_archive_worker import BOARD,WORKER
    if BOARD.read_text().strip()!=WORKER:raise ValueError('wrong classification worker')
    t=json.loads((root/'targets.json').read_text())
    by={}
    for uid,r in t.items():
        for k in r['routes'].get(SOURCE,{}):by.setdefault(k,[]).append((uid,r['aliases']))
    rows={}
    blob=(root/'dart-corp-registry.zip').read_bytes()
    with ZipFile(io.BytesIO(blob)) as z:
        n=z.infolist()
        if len(n)!=1 or n[0].file_size>120*1024*1024:raise ValueError('native registry archive shape')
        with z.open(n[0]) as data:
            for _,el in etree.iterparse(data,events=('end',),tag='list',resolve_entities=False,no_network=True):
                stock=(el.findtext('stock_code') or '').strip()
                if stock in by:
                    v={x:(el.findtext(x) or '').strip() for x in ('corp_code','corp_name','corp_eng_name','modify_date')}
                    if re.fullmatch('[0-9]{8}',v['corp_code']):
                        rows.setdefault(stock,[]).append(v)
                el.clear()
                while el.getprevious() is not None:del el.getparent()[0]
    req=[]
    for stock, candidates in by.items():
        for uid,names in candidates:
            mr=[x for x in rows.get(stock,[]) if any(same_name(n,x['corp_eng_name'] or x['corp_name']) for n in names)]
            if len(mr)==1:
                req.append({'issuer_uuid':uid,'stock_code':stock,**mr[0]})
            elif len(rows.get(stock,()))==1 and not rows[stock][0]['corp_eng_name']:
                req.append({'issuer_uuid':uid,'stock_code':stock,'requires_english_name_lookup':True,**rows[stock][0]})
    (root/'dart-lookup-requests.json').write_text(json.dumps(req,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'target_stock_codes':len(by),'verified_corporate_ids':len(req),'registry_sha256':hashlib.sha256(blob).hexdigest()}),flush=True)

def api_tools():
    import requests
    from additional_source_apis import credentials
    from constellation.shared_limits import admit
    key=credentials().get('dart','').strip()
    if not key:raise SystemExit('OpenDART discovery credential unavailable')
    def get(url,p,limit):
        admit(url)
        deadline=time.monotonic()+40
        try:
            with requests.get(url,params={**p,'crtfc_key':key},timeout=(6,20),allow_redirects=False,stream=True) as r:
                if r.status_code!=200:raise ValueError('dart_discovery_http_'+str(r.status_code))
                b=bytearray()
                for block in r.iter_content(65536):
                    if time.monotonic()>deadline:raise ValueError('dart_discovery_total_time_budget')
                    b.extend(block)
                    if len(b)>limit:raise ValueError('dart_discovery_byte_budget')
                return bytes(b)
        except requests.RequestException as e:raise ValueError('dart_discovery_'+type(e).__name__) from None
    return get

def capture_registry(out):
    get=api_tools()
    print('OpenDART credential available for index-only discovery',flush=True)
    try:
        blob=get(CORPS,{},16*1024*1024)
    except ValueError as exc:
        print(str(exc),flush=True)
        blob=get(BASE+'/api/corpCode.xml',{},16*1024*1024)
    if not blob.startswith(b'PK\x03\x04'):
        r=re.search(rb'<status>(\d+)</status>',blob)
        raise SystemExit('OpenDART corporate code index unavailable, status '+(r[1].decode() if r else 'unknown'))
    (out/'dart-corp-registry.zip').write_bytes(blob)
    return hashlib.sha256(blob).hexdigest()

def bridge(out,registry_sha):
    from botocore.exceptions import ClientError
    from concurrent.futures import ThreadPoolExecutor
    import boto3
    from issuer_annual_archive_controller import REGION,BUCKET
    get=api_tools(); s=boto3.client('s3',region_name=REGION)
    now=datetime.now(timezone.utc)
    inputs=json.loads((out/'dart-lookup-requests.json').read_text())
    meta=[]; docs=[]; errors=[]
    def job(v):
        if v.get('requires_english_name_lookup'):
            try:
                d=json.loads(get(BASE+'/api/company.json',{'corp_code':v['corp_code']},128*1024))
                if d.get('status')!='000' or str(d.get('corp_code',''))!=v['corp_code']:
                    return [],{'corp_code':v['corp_code'],'state':'dart_corporate_identity_not_verified'}
                v={**v,'corp_eng_name':d.get('corp_name_eng') or ''}
            except (ValueError,TypeError):return [],{'corp_code':v['corp_code'],'state':'dart_corporate_identity_lookup_failed'}
        p={'corp_code':v['corp_code'],'bgn_de':'20160101','end_de':now.strftime('%Y%m%d'),
           'pblntf_detail_ty':'A001','sort':'date','sort_mth':'desc','page_count':'100'}
        try:
            b=get(BASE+'/api/list.json',p,1024*1024); data=json.loads(b)
        except (ValueError,TypeError) as e:return [],{'corp_code':v['corp_code'],'state':str(e)}
        status=data.get('status')
        proof={'corp_code':v['corp_code'],'status':status,'index_sha256':hashlib.sha256(b).hexdigest(),
               'index_url':BASE+'/api/list.json?'+urlencode(p),'lookup_time':now.isoformat(),
               'issuer_uuid':v['issuer_uuid'],'identity_registry_sha256':registry_sha,'full_index_enumerated':int(data.get('total_page') or 0)<=1,'english_corporate_name':v.get('corp_eng_name'),'corporate_name_confirmation_required':bool(v.get('requires_english_name_lookup'))}
        if status not in {'000','013'}:return [],proof
        idx=[]
        for r in data.get('list',[]):
            rid=str(r.get('rcept_no') or '')
            native=str(r.get('report_nm') or '')
            if (r.get('corp_code')!=v['corp_code'] or not re.fullmatch('[0-9]{14}',rid) or
                not re.search(r'사업보고서\s*\(',native)):continue
            idx.append((r,rid))
        def lookup(rtuple):
            r,rid=rtuple
            key=f'research-data/operations/specialists/filing-documents/{SOURCE}/{rid}.json'
            u=BASE+'/api/document.xml?rcept_no='+rid
            ref=None; err=None
            try:
                z=s.get_object(Bucket=BUCKET,Key=key)['Body'].read(131073)
                if len(z)>131072:raise ValueError('archive_receipt_size')
                a=json.loads(z)
                if str(a.get('source_record_id'))!=rid or a.get('source_url')!=u or not isinstance(a.get('artifact'),dict):
                    raise ValueError('archive_receipt_identity_mismatch')
                ref=a['artifact']
            except ClientError as exc:
                code=str(exc.response['Error']['Code'])
                if code not in {'NoSuchKey','404','NotFound'}:err='archive_receipt_'+code
            except (ValueError,TypeError):err='archive_receipt_invalid'
            date=str(r.get('rcept_dt') or '')
            if not re.fullmatch('[0-9]{8}',date):return None
            date=date[:4]+'-'+date[4:6]+'-'+date[6:]
            return {'issuer_key':v['stock_code'],'title':r['report_nm'],'filing_id':rid,'source_url':u,'filing_date':date,
              'issuer_name':v.get('corp_eng_name') or v['corp_name'],'native_id':v['corp_code'],
              'primary_document':json.dumps(ref,ensure_ascii=False) if ref else None,
              'document_error':json.dumps(err) if err else None,'observation_id':None,
              'native_identity_basis':'official_opendart_stock_code_and_corporate_name','index_proof':json.dumps(proof,ensure_ascii=False)}
        with ThreadPoolExecutor(max_workers=5) as ex: rows=[x for x in ex.map(lookup,idx) if x]
        return rows,proof
    with ThreadPoolExecutor(max_workers=3) as ex:
        for rs,proof in ex.map(job,inputs):
            docs+=rs;meta.append(proof)
    cols='issuer_key title filing_id source_url filing_date issuer_name native_id primary_document document_error observation_id native_identity_basis index_proof'.split()
    with (out/'opendart-exact-archive.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=cols);w.writeheader();w.writerows(docs)
    (out/'opendart-archive-audit.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'verified_corporate_ids':len(inputs),'annual_index_matches':len(docs),
        'archive_refs':sum(bool(x['primary_document']) for x in docs),'source_statuses':{n:sum(r.get('status')==n for r in meta) for n in {'000','013','020','800'}},
        'publisher_originals_fetched':0}),flush=True)

if __name__=='__main__':requests_for(Path(sys.argv[1]))

def lookup_repaired_originals(out):
    from concurrent.futures import ThreadPoolExecutor
    import boto3
    from botocore.exceptions import ClientError
    from issuer_annual_archive_controller import REGION,BUCKET
    prefix='research-data/constellation-backfill/metadata-engine/runtime-v2/dart-original-repair'
    p=out/'opendart-exact-archive.csv'
    with p.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f); fields=reader.fieldnames; rows=list(reader)
    s=boto3.client('s3',region_name=REGION)
    def find(row):
        if row['primary_document']:return row
        rid=row['filing_id']
        if not re.fullmatch('[0-9]{14}',rid):return row
        for kind in ('xml-receipts','receipts'):
            try:
                tail=prefix+'/'+kind+'/'+rid+'/'
                objects=s.list_objects_v2(Bucket=BUCKET,Prefix=tail,MaxKeys=20).get('Contents',[])
                for o in sorted(objects,key=lambda x:x['LastModified'],reverse=True):
                    if o['Size']>128*1024 or not o['Key'].endswith('.json'):continue
                    j=json.loads(s.get_object(Bucket=BUCKET,Key=o['Key'])['Body'].read(131073))
                    if j.get('receipt')!=rid:continue
                    first=(j.get('documents') or [None])[0]
                    if kind=='xml-receipts':
                        art=j
                        suffix='.zip';base='xml-originals'
                    else:
                        if not isinstance(first,dict):continue
                        art=first.get('pdf') or {};suffix='.pdf';base='originals'
                    h=str(art.get('sha256') or '');k=art.get('key')
                    if not re.fullmatch('[a-f0-9]{64}',h) or k!=f'{prefix}/{base}/{h}{suffix}':continue
                    a={'key':k,'sha256':h,'archive_receipt':o['Key'],'source_url':row['source_url']}
                    row['primary_document']=json.dumps(a)
                    return row
            except (ClientError,ValueError,TypeError,KeyError):
                continue
        return row
    with ThreadPoolExecutor(max_workers=12) as ex:rows=list(ex.map(find,rows))
    temp=p.with_suffix('.csv.tmp')
    with temp.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(rows)
    temp.replace(p)
    print(json.dumps({'exact_report_ids_checked':len(rows),'verified_archive_receipt_refs':sum(bool(r['primary_document']) for r in rows)}),flush=True)
