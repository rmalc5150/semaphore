"""Controller I/O relay. Identifiers, taxonomy decisions and model scoring run on the m7i."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError,URLError
from urllib.parse import quote,urlsplit,urlencode
from urllib.request import Request,urlopen
from eodhd_company_rds_import import BUCKET,ROOT,digest,dump
from eodhd_universe import EODHDClient,StorageSettings,load_json,valid_symbol
from regulatory_collection import EvidenceClient,SourceIssue

AGENT='Optima Holdings support@optima-holdings.com'

def now():return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')
def fetch(url,max_bytes=10_000_000,throttle=0.2):
    for i in range(3):
        time.sleep(throttle+0.3*i)
        try:
            with urlopen(Request(url,headers={'User-Agent':AGENT,'Accept':'application/json','Accept-Encoding':'identity'}),timeout=12) as response:
                raw=response.read(max_bytes+1)
                if len(raw)>max_bytes:return None,'source_size_limit'
                return raw,'received'
        except HTTPError as e:
            if e.code not in {429,500,502,503,504}:return None,'http_'+str(e.code)
        except (URLError,TimeoutError):pass
    return None,'no_response'

def out(p,filename,rows):
    tmp=p/(filename+'.tmp')
    with tmp.open('w',encoding='utf-8') as f:
        for r in rows:print(dump(r),file=f)
    tmp.replace(p/filename)

def public_job(path,source,ids,max_workers,url_for,adapter):
    raw_dir=path/'source-originals'/source;raw_dir.mkdir(parents=True,exist_ok=True)
    def lookup(k):
        url=url_for(k)
        cache=raw_dir/(k+'.json')
        raw,status=(cache.read_bytes(),'cached') if cache.exists() else fetch(url)
        if not raw:return {'lookup_id':k,'status':status}
        try:resp=json.loads(raw)
        except (ValueError,UnicodeError):return {'lookup_id':k,'status':'invalid_json'}
        if not cache.exists():cache.write_bytes(raw)
        meta={'source_url':url,'raw_sha256':sha256(raw).hexdigest(),'retrieved_at':now(),
              'source_observation_id':'obs_'+digest([source,k,sha256(raw).hexdigest()])}
        return adapter(k,resp,meta)
    with ThreadPoolExecutor(max_workers=max_workers) as th:
        values=list(th.map(lookup,ids))
    return values

def primary(path,symbols):
    if not symbols:return []
    config=load_json(ROOT/'config/eodhd-universe.json');client=EODHDClient.configured(config)
    dest=StorageSettings.load(ROOT/'config/collection-storage.s3.json').store()
    def lookup(s):
        if not valid_symbol(s):return {'symbol':s,'status':'invalid_symbol'}
        try:raw_obj,raw,url=client.get('fundamentals/'+quote(s,safe=''),{'filter':'General'})
        except SourceIssue as exc:return {'symbol':s,'status':exc.code}
        g=raw_obj.get('General',raw_obj) if isinstance(raw_obj,dict) else None
        if not g or g.get('Code')!=s.rsplit('.',1)[0] or not g.get('Name'):
            return {'symbol':s,'status':'provider_profile_identity_not_confirmed'}
        evidence=EvidenceClient(dest,'eodhd');evidence.save(raw,url)
        key=evidence.evidence[0]
        prov={'source_url':url,'raw_sha256':key['sha256'],'retrieved_at':key['retrieved_at'],
              'source_observation_id':'obs_'+digest(['eodhd_primary_profile',s,key['sha256']]),
              'evidence_uri':'s3://'+BUCKET+'/research-data/'+key['key']}
        return {'symbol':s,'status':'received','general':g,'security_type':g.get('Type'),'evidence_uri':prov['evidence_uri'],'evidence':prov}
    with ThreadPoolExecutor(max_workers=6) as th:
        data=list(th.map(lookup,symbols))
    return data

def gleif(path,requested):
    safe=re.compile(r'^[A-Z0-9]{20}$')
    requested=[x for x in requested if safe.fullmatch(x)]
    previous=path/'gleif-records.jsonl'
    prior={x['id']:x for x in (map(json.loads,previous.read_text().splitlines()) if previous.exists() else []) if x.get('id')}
    raw_dir=path/'source-originals'/'gleif-batches';raw_dir.mkdir(parents=True,exist_ok=True)
    missing=[x for x in requested if x not in prior]
    batches=[missing[i:i+25] for i in range(0,len(missing),25)]
    def shard(ids):
        u='https://api.gleif.org/api/v1/lei-records?'+urlencode({'filter[lei]':','.join(ids),'page[size]':len(ids)})
        raw,status=fetch(u)
        if not raw:return {}
        try:data=json.loads(raw).get('data',[])
        except (ValueError,TypeError):return {}
        h=sha256(raw).hexdigest();(raw_dir/(h+'.json')).write_bytes(raw)
        result={}
        for row in data:
            if row.get('id') not in ids:continue
            meta={'source_url':u,'raw_sha256':h,'retrieved_at':now(),
                  'source_observation_id':'obs_'+digest(['gleif',row['id'],h])}
            result[row['id']]={**row,'evidence':meta,'status':'received'}
        return result
    with ThreadPoolExecutor(max_workers=3) as ex:
        for batch in ex.map(shard,batches):prior.update(batch)
    rows=[prior.get(x,{'lookup_id':x,'status':'no_response'}) for x in requested]
    out(path,'gleif-records.jsonl',rows)
    print(dump({'gleif':Counter(x['status'] for x in rows),'batch_requests':len(batches)}),flush=True)


def sec(path,requested):
    def adapter(k,data,meta):
        if not isinstance(data,dict) or str(data.get('cik') or '').zfill(10)!=k:return {'lookup_id':k,'status':'identity_check_failed'}
        return {'cik':k,'status':'received','data':{field:data.get(field) for field in ('name','sic','sicDescription','tickers','exchanges','filings')},
                'evidence':meta}
    rows=public_job(path,'sec',requested,2,lambda k:f'https://data.sec.gov/submissions/CIK{k}.json',adapter)
    out(path,'sec-submissions.jsonl',rows);print(dump({'sec':Counter(x['status'] for x in rows)}),flush=True)

def uk(path,requested):
    def adapter(k,data,meta):
        topic=data.get('primaryTopic') if isinstance(data,dict) else None
        if not isinstance(topic,dict) or topic.get('CompanyNumber')!=k:return {'lookup_id':k,'status':'identity_check_failed'}
        company_state=topic.get('CompanyStatus')
        sic=(topic.get('SICCodes') or {}).get('SicText') or []
        if isinstance(sic,str):sic=[sic]
        codes=[x.split(' ',1)[0] for x in sic if re.match(r'^\d{5}\b',x)]
        return {'company_number':k,'status':'received','company_status':company_state,'name':topic.get('CompanyName'),
                'sic':codes,'native_labels':sic,'evidence':meta}
    rows=public_job(path,'uk-register',requested,4,lambda k:f'https://data.companieshouse.gov.uk/doc/company/{k}.json',adapter)
    out(path,'uk-company-register.jsonl',rows);print(dump({'companies_house':Counter(x['status'] for x in rows)}),flush=True)

def documents(path,requests,expanded=False):
    import base64,ipaddress,socket,ssl
    from urllib.parse import urlunsplit
    from urllib.request import HTTPRedirectHandler,build_opener
    def public(url,allowed):
        u=urlsplit(url)
        h=(u.hostname or '').lower()
        if u.scheme!='https' or u.port not in (None,443) or u.username or u.password or not h or not any(
                h==a or h.endswith('.'+a) for a in allowed):return False
        try:addrs={x[4][0] for x in socket.getaddrinfo(h,443,type=socket.SOCK_STREAM)}
        except (OSError,ValueError):return False
        return bool(addrs and all(ipaddress.ip_address(a).is_global for a in addrs))
    class SafeRedirects(HTTPRedirectHandler):
        def __init__(self,allowed):self.allowed=allowed
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            if not public(newurl,self.allowed):return None
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    raw_dir=path/'source-originals'/'issuer-documents'
    raw_dir.mkdir(parents=True,exist_ok=True)
    def capture(job):
        u=urlsplit(job['url'])
        try: host=u.hostname.lower()
        except AttributeError:return []
        root=host.removeprefix('www.')
        allowed={host,root}
        op=build_opener(SafeRedirects(allowed))
        is_sec=job['label']=='regulator_filing'
        site_count=1 if is_sec or u.path not in ('','/') else 3
        urls=[job['url']]
        if site_count>1:urls+=['https://'+host+'/about','https://'+host+'/about-us']
        results=[]; successes=0
        for url in urls:
            if successes>=2:break
            if is_sec:time.sleep(0.65)
            try:
                if not public(url, allowed):raise ValueError('invalid public host')
                with op.open(Request(url,headers={'User-Agent':AGENT,'Accept':'text/html','Accept-Encoding':'identity'}),timeout=10) as reply:
                    if 'html' not in reply.headers.get_content_type():
                        results.append({'issuer_uuid':job['issuer_uuid'],'status':'not_html','url':url});continue
                    limit=16*1024*1024 if is_sec else 2*1024*1024
                    body=reply.read(limit+1); final=reply.geturl()
                if not body or len(body)>limit:
                    results.append({'issuer_uuid':job['issuer_uuid'],'status':'not_complete_within_size_limit','url':url});continue
                h=sha256(body).hexdigest();(raw_dir/(h+'.html')).write_bytes(body)
                e={'source_url':final,'raw_sha256':h,'retrieved_at':now(),
                   'source_observation_id':'obs_'+digest(['issuer_document',job['issuer_uuid'],final,h])}
                results.append({'issuer_uuid':job['issuer_uuid'],'status':'received','body_base64':base64.b64encode(body).decode(),'evidence':e})
                successes+=1
            except HTTPError as e:results.append({'issuer_uuid':job['issuer_uuid'],'status':'http_'+str(e.code),'url':url})
            except (OSError,ValueError):results.append({'issuer_uuid':job['issuer_uuid'],'status':'public_document_unavailable','url':url})
        return results
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses=[item for response in pool.map(capture,requests) for item in response]
    out(path,'expanded-document-captures.jsonl' if expanded else 'official-document-captures.jsonl',responses)
    print(dump({'document_requests':len(requests),'capture_results':Counter(x['status'] for x in responses)}),flush=True)

def main():
    a=argparse.ArgumentParser()
    a.add_argument('run',type=Path)
    a.add_argument('mode',choices=['gleif','sec','primary','uk','documents','expanded-documents'])
    args=a.parse_args();p=args.run
    if args.mode=='documents':return documents(p,json.loads((p/'official-document-requests.json').read_text()))
    if args.mode=='expanded-documents':return documents(p,json.loads((p/'expanded-document-requests.json').read_text()),expanded=True)
    if args.mode=='uk':
        return uk(p,json.loads((p/'national-requests.json').read_text())['uk'])
    req=json.loads((p/'bulk-requests.json').read_text())
    if args.mode=='gleif':return gleif(p,req['lei'])
    if args.mode=='sec':return sec(p,req['cik'])
    rows=primary(p,req['primary_symbols'])
    out(p,'primary-profiles.jsonl',rows);print(dump({'eodhd_primary':Counter(x['status'] for x in rows)}),flush=True)
if __name__=='__main__':main()
