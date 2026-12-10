"""Raw authoritative data relay to the isolated m7i, no industry decisions here."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import re
import tarfile
import time
from urllib.error import HTTPError,URLError
from urllib.parse import urlencode,urlsplit
from urllib.request import Request,urlopen
from datetime import datetime,timezone
from eodhd_recovery_relay_sources import fetch,out,now
from eodhd_company_rds_import import digest,dump

AGENT='Optima Holdings support@optima-holdings.com'
SAFE_SEM={'www.stockexchangeofmauritius.com','stockexchangeofmauritius.com'}
SAFE_SEC={'www.sec.gov','sec.gov','data.sec.gov'}
SAFE_HKEX={'www1.hkexnews.hk','www.hkexnews.hk'}
def raw_document(directory,job,hosts,archived=None):
    u=job['url']
    net=urlsplit(u)
    if net.scheme!='https' or net.hostname not in hosts or net.username or net.password:return {**job,'status':'not_official_source_url'}
    limit=42*1024*1024
    try:
        if archived and u in archived:raw,target=archived[u],u
        else:
            with urlopen(Request(u,headers={'User-Agent':AGENT,'Accept':'*/*','Accept-Encoding':'identity'}),timeout=15) as r:
                if urlsplit(r.geturl()).hostname not in hosts:
                    return {**job,'status':'redirect_outside_official_host'}
                raw=r.read(limit+1);target=r.geturl()
        if not raw or len(raw)>limit:return {**job,'status':'full_original_size_limit'}
        if job.get('content_type')=='pdf' and not(raw.startswith(b'%PDF-') and b'%%EOF' in raw[-4096:]):
            return {**job,'status':'original_pdf_not_readable_or_incomplete'}
        if job.get('content_type')=='sec_sgml':
            from metadata_engine.sec_documents import validate_submission,DocumentError
            try:validate_submission(raw,job['accession'],[job['cik']],job['form'])
            except DocumentError:return {**job,'status':'complete_sec_submission_failed_identity_or_size_check'}
        if job.get('content_type')=='html' and not re.search(rb'<(?:html|!doctype html)\b',raw[:65536],flags=re.I):
            return {**job,'status':'not_original_html'}
        h=sha256(raw).hexdigest();p=directory/h
        if not p.exists():p.write_bytes(raw)
        return {**job,'source_url':target,'status':'original_captured','raw_sha256':h,'bytes':len(raw),
                'source_access':'checksummed_archive' if archived and u in archived else 'official_publisher',
                'retrieved_at':now(),'observation_id':'obs_'+digest([job['issuer_uuid'],target,h])}
    except HTTPError as e:return {**job,'status':'http_'+str(e.code)}
    except (URLError,OSError):return {**job,'status':'publisher_unavailable'}

def lei_records(d,ids):
    records=[]
    raw_dir=d/'gleif-captures';raw_dir.mkdir(exist_ok=True)
    for i in range(0,len(ids),25):
        keys=ids[i:i+25]
        u='https://api.gleif.org/api/v1/lei-records?'+urlencode({'filter[lei]':','.join(keys),'page[size]':len(keys)})
        b,status=fetch(u)
        if not b:continue
        h=sha256(b).hexdigest();(raw_dir/(h+'.json')).write_bytes(b)
        for row in json.loads(b).get('data',[]):
            if row.get('id') in keys:records.append({**row,'evidence_uri':u,'sha256':h})
    out(d,'pilot-gleif-records.jsonl',records)
    print(dump({'gleif_requested':len(ids),'gleif_captured':len(records)}),flush=True)

def sec_requests(d,requested):
    cache=d/'sec-captures';cache.mkdir(exist_ok=True)
    def resolve(p):
        c=p['cik']
        if not re.fullmatch(r'\d{10}',c):return {**p,'status':'invalid_cik'}
        metadata=f'https://data.sec.gov/submissions/CIK{c}.json'
        b,status=fetch(metadata,throttle=0.3)
        if not b:return {**p,'status':status}
        (cache/(c+'.json')).write_bytes(b)
        return {**p,'submission_raw_uri':metadata,'submission_sha256':sha256(b).hexdigest(),'submission_json':json.loads(b),'status':'submissions_received'}
    with ThreadPoolExecutor(max_workers=3) as t:
        rows=list(t.map(resolve,requested))
    out(d,'sec-issuer-submissions.jsonl',rows)
    print(dump({'sec_submissions':Counter(r['status'] for r in rows)}),flush=True)

def fetch_many(d,jobs,name,hosts,archived=None):
    store=d/'raw-originals';store.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=9) as pool:
        results=list(pool.map(lambda x:raw_document(store,x,hosts,archived),jobs))
    if name=='legal-filing-captures.jsonl':
        fallbacks=[{**x,'url':x['primary_url'],'content_type':'html','route':'sec_complete_primary_filing'}
                   for x in results if x.get('primary_url') and x['status']!='original_captured']
        with ThreadPoolExecutor(max_workers=4) as pool:
            results+=list(pool.map(lambda x:raw_document(store,x,hosts,archived),fallbacks))
    out(d,name,results)
    print(dump({'requested':len(jobs),'results':Counter(x['status'] for x in results),
                'archive_reused':sum(x.get('source_access')=='checksummed_archive' for x in results)}),flush=True)

def cached_originals(jobs):
    """Read existing checksum-pinned originals first, using an exact publisher URL."""
    import sqlite3
    from collection_storage import StorageSettings
    from eodhd_universe import ROOT,load_json
    from disclosure_collection import get_bytes
    from metadata_engine.runtime_db import Database
    from urllib.parse import urlsplit
    import boto3
    wanted=sorted({j['url'] for j in jobs}|{j['primary_url'] for j in jobs if j.get('primary_url')})
    found={}
    file=ROOT/'disclosure-document-cache.sqlite3'
    if file.is_file():
        from disclosure_document_cache import digest as fingerprint
        settings=StorageSettings.load(ROOT/'config/collection-storage.s3.json')
        store=settings.store()
        ns=fingerprint({'root':str(getattr(store,'root',None)),'bucket':getattr(store,'bucket',None),'prefix':getattr(store,'prefix',None)})
        with sqlite3.connect('file:'+str(file)+'?mode=ro',uri=True) as db:
            for url in wanted:
                hit=db.execute('SELECT reference FROM originals WHERE namespace=? AND url=?',(ns,url)).fetchone()
                if not hit:continue
                ref=json.loads(hit[0])
                try:found[url]=get_bytes(store,ref['key'],ref['sha256'])
                except Exception:continue
    miss=[url for url in wanted if url not in found]
    db=Database(load_json(ROOT/'config/metadata-engine.json'))
    try:
        with db.tx() as c:
            placeholders=','.join(['%s']*len(miss))
            if not miss:return found
            c.execute('SET TRANSACTION READ ONLY')
            c.execute(f"SELECT source_url,s3_uri,sha256 FROM raw_objects WHERE source_url IN ({placeholders}) AND artifact_kind='primary_document' LIMIT 100",miss)
            references=list(c.fetchall())
    except Exception as e:
        print(dump({'archive_table_lookup':'unavailable','error_type':type(e).__name__}),flush=True)
        return found
    s3=boto3.client('s3')
    for row in references:
        s=urlsplit(row['s3_uri'])
        if s.scheme!='s3' or s.netloc!='data-collection-059416028963-us-east-1-an':continue
        try:
            body=s3.get_object(Bucket=s.netloc,Key=s.path.lstrip('/'))['Body'].read(43*1024*1024)
            if sha256(body).hexdigest()==str(row['sha256']):found[row['source_url']]=body
        except Exception:continue
    return found

def bundle(d):
    rows=[]
    for n in ('sem-captures.jsonl','legal-filing-captures.jsonl'):
        f=d/n
        if f.exists():rows.extend(map(json.loads,f.read_text().splitlines()))
    out(d,'captures-manifest.jsonl',rows)
    with tarfile.open(d/'captured-originals.tar.gz','w:gz',compresslevel=2) as t:
        for h in sorted({x['raw_sha256'] for x in rows if x['status']=='original_captured'}):
            t.add(d/'raw-originals'/h,arcname=h,recursive=False)

def main():
    a=argparse.ArgumentParser()
    a.add_argument('run',type=Path)
    a.add_argument('mode',choices=['gleif','sem','sec-submissions','filings','bundle'])
    args=a.parse_args();d=args.run
    if args.mode in {'gleif','sem'}:
        r=json.loads((d/'identity-requests.json').read_text())
        if args.mode=='gleif':return lei_records(d,r['lei'])
        return fetch_many(d,r['sem'],'sem-captures.jsonl',SAFE_SEM)
    if args.mode=='sec-submissions':
        return sec_requests(d,json.loads((d/'document-requests.json').read_text())['sec'])
    if args.mode=='filings':
        jobs=json.loads((d/'validated-filing-requests.json').read_text())
        existing=cached_originals(jobs)
        print(dump({'exact_archived_originals_found':len(existing),'filing_jobs':len(jobs)}),flush=True)
        return fetch_many(d,jobs,'legal-filing-captures.jsonl',SAFE_SEC|SAFE_HKEX,existing)
    return bundle(d)
if __name__=='__main__':main()
