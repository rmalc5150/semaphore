"""Fetch only public original bytes and relay them to the isolated m7i."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import ipaddress
import json,re,socket,tarfile
from pathlib import Path
from urllib.error import HTTPError,URLError
from urllib.parse import urlencode,urljoin,urlsplit,urlunsplit,unquote,quote
from urllib.request import Request,HTTPRedirectHandler,build_opener
from lxml import html

from eodhd_recovery_relay_sources import fetch,out,now
from eodhd_company_rds_import import dump,digest

AGENT='Optima Holdings support@optima-holdings.com'
PAGES=re.compile(r'\b(?:annual reports?|investors?|financial(?:s| reports?)?|results|integrated reports?|business review|reporting centre|publications)\b',re.I)

def common_site(a,b):
    x=(urlsplit(a).hostname or '').removeprefix('www.').lower()
    y=(urlsplit(b).hostname or '').removeprefix('www.').lower()
    return x and y and (x==y or x.endswith('.'+y) or y.endswith('.'+x))

def allowed(url,anchor):
    u=urlsplit(url);h=u.hostname
    if u.scheme!='https' or not h or u.port not in (443,None) or u.username or u.password or not common_site(url,anchor):return False
    try: ips={x[4][0] for x in socket.getaddrinfo(h,443,type=socket.SOCK_STREAM)}
    except OSError:return False
    return bool(ips and all(ipaddress.ip_address(a).is_global for a in ips))

class PublicRedirects(HTTPRedirectHandler):
    def __init__(self,anchor):self.anchor=anchor
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not allowed(newurl,self.anchor):return None
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def public(url,anchor,limit):
    z=urlsplit(url)
    url=urlunsplit((z.scheme,z.netloc,quote(z.path,safe="/%:@,+;()!~'*-._"),z.query,z.fragment))
    try:
        if not allowed(url,anchor):return None,'source_host_not_verified',None
        with build_opener(PublicRedirects(anchor)).open(Request(url,headers={'User-Agent':AGENT,'Accept-Encoding':'identity'}),timeout=13) as r:
            b=r.read(limit+1);final=r.geturl()
        if not b or len(b)>limit:return None,'full_original_size_limit',None
        return b,'received',final
    except HTTPError as e:return None,'http_'+str(e.code),None
    except (OSError,ValueError):return None,'unavailable',None

def pack(d,file,directory,hashes):
    with tarfile.open(d/file,'w:gz',compresslevel=3) as tar:
        for h in sorted(set(hashes)):
            tar.add(directory/h,arcname=h,recursive=False)

def discover(d):
    q=json.loads((d/'mauritius-discovery-requests.json').read_text())
    folder=d/'pages';folder.mkdir(exist_ok=True)
    def grab(j):
        u=j['url']
        if urlsplit(u).path.lower().endswith('.pdf'):return []
        found=[];urls=[u];visited=set()
        for cur in urls:
            if cur in visited:continue
            visited.add(cur)
            b,status,final=public(cur,u,6*1024*1024)
            if not b:
                found.append({**j,'status':status,'requested_url':cur});continue
            if b.startswith(b'%PDF-'):
                # The worker will inspect actual report URLs as documents in the next pass.
                found.append({**j,'status':'direct_pdf_pointer','source_url':final})
                continue
            try:tree=html.fromstring(b)
            except Exception:continue
            h=sha256(b).hexdigest();(folder/h).write_bytes(b)
            found.append({**j,'status':'html_captured','source_url':final,'sha256':h,
                          'reviewed_official_origin':j['source_kind']=='public_official_issuer_discovery'})
            if len(visited)==1:
                other=[]
                for a in tree.xpath('//a[@href]'):
                    p=urljoin(final,a.get('href'))
                    x=urlsplit(p)
                    if not same_clean(p,final) or p==final or not PAGES.search(' '.join(a.text_content().split())+' '+unquote(x.path).replace('-',' ')):
                        continue
                    label=clean_label(a.text_content()+x.path)
                    score=(4 if 'annual' in label else 0)+(2 if 'investor' in label else 0)+(1 if 'financial' in label else 0)
                    other.append((score,p))
                chosen=[p for p in dict.fromkeys(p for _,p in sorted(other,reverse=True)) if p not in visited][:3]
                urls.extend(chosen)
        return found
    def same_clean(p,base):
        x=urlsplit(p)
        return common_site(p,base) and x.scheme=='https' and not x.fragment and not x.path.lower().endswith(('.pdf','.xlsx','.csv','.zip','.jpg','.svg'))
    def clean_label(s):return ' '.join(re.findall(r'[a-z]+',s.lower()))
    with ThreadPoolExecutor(max_workers=7) as pool:r=[item for batch in pool.map(grab,q) for item in batch]
    out(d,'mauritius-page-captures.jsonl',r)
    pack(d,'mauritius-pages.tar.gz',folder,[x['sha256'] for x in r if x['status']=='html_captured'])
    print(dump({'website_capture':Counter(x['status'] for x in r)}),flush=True)

def leis(d):
    q=json.loads((d/'new-lei-requests.json').read_text())
    results=[]
    for i in range(0,len(q),25):
        ids=q[i:i+25]
        u='https://api.gleif.org/api/v1/lei-records?'+urlencode({'filter[lei]':','.join(ids),'page[size]':len(ids)})
        b,why=fetch(u)
        if b:
            for x in json.loads(b).get('data',[]):
                if x.get('id') in ids:results.append({**x,'evidence_uri':'https://api.gleif.org/api/v1/lei-records/'+x['id'],'receipt_sha256':sha256(b).hexdigest()})
    out(d,'r2-lei-records.jsonl',results)
    print(dump({'lei_requests':len(q),'lei_responses':len(results)}),flush=True)

def sec(d):
    q=json.loads((d/'r2-sec-requests.json').read_text())
    results=[]
    for r in q:
        u='https://data.sec.gov/submissions/CIK'+r['cik']+'.json'
        b,why=fetch(u,throttle=.4)
        results.append({**r,'source_uri':u,'status':why,'submission_json':json.loads(b) if b else None})
    out(d,'r2-sec-submissions.jsonl',results)
    print(dump({'sec_submissions':Counter(x['status'] for x in results)}),flush=True)
def originals(d):
    jobs=[]
    for n in ('mauritius-report-requests.json','german-new-filing-requests.json'):
        p=d/n
        if p.exists():jobs.extend(json.loads(p.read_text()))
    tmp=Path('/tmp/issuer-market-evidence-r2-2026-12-10');tmp.mkdir(exist_ok=True)
    folder=tmp/'originals';folder.mkdir(exist_ok=True)
    def capture(r):
        u=r['url'];b,status,final=public(u,u,90*1024*1024)
        if not b:return {**r,'status':status}
        ct=r['content_type']
        if ct=='pdf' and (not b.startswith(b'%PDF-') or b'%%EOF' not in b[-4096:]):
            return {**r,'status':'not_complete_native_pdf'}
        if ct=='html' and not re.search(rb'<(?:html|!doctype html)\b',b[:65536],re.I):
            return {**r,'status':'not_native_html'}
        h=sha256(b).hexdigest();(folder/h).write_bytes(b)
        return {**r,'status':'original_captured','source_url':final,'raw_sha256':h,'byte_size':len(b),'retrieved_at':now(),
                'observation_id':'obs_'+digest([r['issuer_uuid'],final,h]),'source_access':'official_publisher'}
    with ThreadPoolExecutor(max_workers=6) as ex:rows=list(ex.map(capture,jobs))
    out(d,'r2-captures-manifest.jsonl',rows)
    pack(tmp,'r2-originals.tar.gz',folder,[r['raw_sha256'] for r in rows if r['status']=='original_captured'])
    print(dump({'new_original_capture':Counter(r['status'] for r in rows),'requested':len(jobs)}),flush=True)
def main():
    p=argparse.ArgumentParser()
    p.add_argument('directory',type=Path);p.add_argument('mode',choices=['discover','lei','sec','originals'])
    a=p.parse_args();{'discover':discover,'lei':leis,'sec':sec,'originals':originals}[a.mode](a.directory)
if __name__=='__main__':main()
