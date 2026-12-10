"""Bounded CNINFO/OpenDART index rows paired with archived original documents."""
import hashlib,io,json,re,zipfile
from datetime import date,timedelta,datetime
from pathlib import PurePosixPath
from urllib.parse import parse_qs,urlencode,urlsplit,urljoin
from xml.etree.ElementTree import ParseError, fromstring
import requests
from zoneinfo import ZoneInfo
from regulatory_collection import require,SourceIssue
from research_contract import digest
from collection_storage import write_json

LIMIT=16*1024*1024
DART_XML_VALIDATION='verified_receipt_xml_v1'


def validate_dart_archive(raw, receipt):
 """Validate provider ZIPs without changing their bytes or extracting paths."""
 count=0
 try:
  with zipfile.ZipFile(io.BytesIO(raw)) as archive:
   entries=[m for m in archive.infolist() if not m.is_dir()]
   require(len(entries)<=1000 and sum(m.file_size for m in entries)<=128*1024**2,'dart_original_zip_size_limit')
   for m in entries:
    name=PurePosixPath(m.filename.replace('\\','/'))
    require(not name.is_absolute() and '..' not in name.parts and not m.flag_bits&1,'dart_original_zip_unsafe')
    if name.suffix.lower()!='.xml':continue
    require(re.match(re.escape(receipt)+r'(?!\d)',name.stem) is not None,'dart_xml_receipt_mismatch')
    require(m.file_size<=64*1024**2,'dart_original_xml_size_limit')
    body=archive.read(m)
    require(b'<!ENTITY' not in body.replace(b'\x00',b''),'dart_original_xml_unsafe')
    try:
     root=fromstring(body)
    except (ParseError,ValueError,LookupError):
     try:body.decode('utf-8')
     except UnicodeDecodeError:
      for encoding in ('euc-kr','cp949'):
       try: root=fromstring(body.decode(encoding));break
       except (UnicodeDecodeError,ParseError,ValueError,LookupError):continue
      else:raise SourceIssue('dart_original_xml_invalid') from None
     else:raise SourceIssue('dart_original_xml_invalid') from None
    require(len(''.join(root.itertext()).strip())>=100,'dart_original_xml_empty')
    count+=1
 except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as error:
  if isinstance(error, SourceIssue):raise
  raise SourceIssue('dart_original_zip_invalid') from None
 require(count>0,'dart_original_xml_missing')


def dart_repair(client, receipt, ref, reason):
 key='operations/specialists/filing-original-repair/south_korea_fss_opendart/'+receipt+'/'+ref['sha256']+'.json'
 value={'source_record_id':receipt,'status':'repair_required','reason':reason,'response_evidence':ref}
 previous=client.store.get(key)
 if previous is None:write_json(client.store,key,value)
 else:
  saved=json.loads(previous.body)
  require(saved['source_record_id']==receipt and saved['response_evidence']['sha256']==ref['sha256'],
          'dart_repair_receipt_identity_mismatch')
 return None,{**value,'repair_receipt':key}

def request(client,url,params,*,post=False,key=None):
 allowed={('www.cninfo.com.cn','/new/hisAnnouncement/query'),('opendart.fss.or.kr','/api/list.json'),('opendart.fss.or.kr','/api/document.xml')}
 u=urlsplit(url);require(u.scheme=='https'and(u.hostname,u.path)in allowed,'filing_unapproved_request')
 public=url+('?'+urlencode(params)if params else'');query={**params,**({'crtfc_key':key}if key else{})}
 from constellation.shared_limits import admit
 admit(url)
 try:
  with requests.request('POST'if post else'GET',url,**({'data':query}if post else{'params':query}),headers={'User-Agent':'ConstellationResearch/1.0 (support@optima-holdings.com)','Referer':'https://www.cninfo.com.cn/','X-Requested-With':'XMLHttpRequest'},timeout=(10,40),stream=True,allow_redirects=False)as response:
   chunks=[];size=0
   for chunk in response.iter_content(65536):
    size+=len(chunk);require(size<=LIMIT,'filing_response_too_large');chunks.append(chunk)
   raw=b''.join(chunks)
   if key and not raw.startswith(b'PK'):raw=raw.replace(key.encode(),b'[REDACTED]')
   client.save(raw,public,response.headers.get('Content-Type','application/octet-stream'));require(response.status_code==200,'filing_provider_http_'+str(response.status_code))
   return raw,dict(client.evidence[-1])
 except SourceIssue:raise
 except Exception as exc:raise SourceIssue('filing_transport_'+type(exc).__name__,True)from None

def original(client,source,filing,key=None):
 dart=source=='south_korea_fss_opendart';rid=str(filing['rcept_no'if dart else'announcementId']);require(bool(re.fullmatch(r'\d{10,20}',rid)),'filing_invalid_receipt_identity')
 url='https://opendart.fss.or.kr/api/document.xml?rcept_no='+rid if dart else urljoin('https://static.cninfo.com.cn/',filing['adjunctUrl'])
 if not dart:
  from regional_source_review import in_scope
  require(in_scope(url,source)and urlsplit(url).path.rsplit('/',1)[-1].lower()==rid+'.pdf','cninfo_document_identity_mismatch')
 registry='operations/specialists/filing-documents/'+source+'/'+rid+'.json';stored=client.store.get(registry)
 if stored:
  cached=json.loads(stored.body);require(cached['source_record_id']==rid and cached['source_url']==url,'filing_document_registry_mismatch');ref=cached['artifact'];client.evidence.append(ref)
  if dart and cached.get('validation')!=DART_XML_VALIDATION:
   from disclosure_collection import get_bytes
   try:validate_dart_archive(get_bytes(client.store,ref['key'],ref['sha256']),rid)
   except SourceIssue as exc:
    return dart_repair(client,rid,ref,exc.code)
   write_json(client.store,registry,{**cached,'validation':DART_XML_VALIDATION},stored.token)
  return ref,None
 try:
  if dart:raw,ref=request(client,'https://opendart.fss.or.kr/api/document.xml',{'rcept_no':rid},key=key)
  else:
   # Existing GET transport retains provider bytes, TLS checks, size limits and evidence.
   raw=client.get(url);ref=dict(client.evidence[-1])
  valid=raw.startswith(b'PK\x03\x04')if dart else raw.startswith(b'%PDF-')and b'%%EOF'in raw[-4096:]
  if dart and not valid:
   code=None
   try:code=json.loads(raw).get('status')
   except(ValueError,AttributeError):pass
   if code in ('020','800'):raise SourceIssue('dart_provider_status_'+code,True)
  if not valid:return None,{'reason':'provider_original_not_available','response_evidence':ref}
  value={'source_record_id':rid,'source_url':url,'artifact':ref}
  if dart:
   try:validate_dart_archive(raw,rid)
   except SourceIssue as exc:return dart_repair(client,rid,ref,exc.code)
   value['validation']=DART_XML_VALIDATION
  write_json(client.store,registry,value);return ref,None
 except SourceIssue as exc:
  if dart and exc.code in ('dart_provider_status_020','dart_provider_status_800','filing_provider_http_429'):
   raise
  return None,{'reason':exc.code}

CNINFO_HISTORY_PAGE_SIZE=30


def cninfo_position(state, ordered):
 """Interpret a retained cursor without silently changing the page stride."""
 page,offset=state.get('page',1),state.get('offset',0)
 require(type(page) is int and page>=1 and type(offset) is int and offset>=0,
         'cninfo_cursor_identity_mismatch')
 size=state.get('page_size')
 ref=state.get('index_evidence') or {}
 query=parse_qs(urlsplit(ref.get('source_url','')).query)
 sizes=query.get('pageSize',[])
 requested=None
 if sizes:
  require(len(sizes)==1 and sizes[0] in {'30','100'} and query.get('pageNum')==[str(page)],
          'cninfo_cursor_identity_mismatch')
  requested=int(sizes[0])
 if size is None and page>1:
  implied,remainder=divmod(len(ordered)-offset,page-1)
  require(remainder==0,'cninfo_cursor_identity_mismatch')
  size=implied
 if size is None:size=requested or CNINFO_HISTORY_PAGE_SIZE
 require(size in {30,100} and offset<size and (page-1)*size+offset==len(ordered),
         'cninfo_cursor_identity_mismatch')
 n=CNINFO_HISTORY_PAGE_SIZE
 new_page,new_offset=divmod(len(ordered),n)
 return new_page+1,new_offset,size!=n or (requested is not None and requested!=n)


def cninfo_ids(entries):
 ids=[str(row.get('announcementId','')) for row in entries]
 require(all(re.fullmatch(r'\d{10,20}',i) for i in ids),'filing_invalid_receipt_identity')
 require(len(ids)==len(set(ids)),'cninfo_repeated_filing_id')
 return ids


def fetch(client,job,cursor,item):
 dart=job['source']=='south_korea_fss_opendart';source=job['source'];p=job['parameters'];start=p.get('data_start',job['start']);end=p.get('data_end',job['end']);last=(date.fromisoformat(end)-timedelta(days=1)).isoformat();state=json.loads(cursor)if cursor else{};page=int(state.get('page',1));offset=int(state.get('offset',0));key=None
 cninfo_history=not dart and job.get('mode')=='historical'
 ordered=getattr(client,'provider_order',[]) if cninfo_history else []
 converted=False
 if cninfo_history:
  page,offset,converted=cninfo_position(state,ordered)
 if dart:
  from additional_source_apis import credentials
  key=credentials().get('dart');require(bool(key),'additional_key_missing');endpoint='https://opendart.fss.or.kr/api/list.json';params={'bgn_de':start.replace('-',''),'end_de':last.replace('-',''),'page_no':page,'page_count':100,'sort':'date','sort_mth':'asc'}
 else:endpoint='https://www.cninfo.com.cn/new/hisAnnouncement/query';params={'pageNum':page,'pageSize':CNINFO_HISTORY_PAGE_SIZE if cninfo_history else 100,'column':'szse','tabName':'fulltext','seDate':start+'~'+last}
 if cninfo_history and converted:
  # A cached response belongs to the old query, not this page. For a
  # page-aligned cursor use the immediately preceding page as the anchor.
  state={k:v for k,v in state.items() if k!='index_evidence'}
  if offset==0 and ordered:
   raw_anchor,_=request(client,endpoint,{**params,'pageNum':page-1},post=True)
   try:anchor=json.loads(raw_anchor)
   except (ValueError,UnicodeDecodeError):raise SourceIssue('filing_invalid_index_json') from None
   require(anchor.get('totalRecordNum')==state.get('total') and
           isinstance(anchor.get('announcements'),list) and
           cninfo_ids(anchor['announcements'])==ordered[-CNINFO_HISTORY_PAGE_SIZE:],
           'cninfo_cursor_identity_mismatch')
 index_identity=(endpoint,tuple(sorted(params.items())),(state.get('index_evidence')or{}).get('sha256'))
 cached=getattr(client,'_dart_index_cache',None) if dart else None
 if cached and cached[0]==index_identity:
  _, data, ref=cached
 else:
  if state.get('index_evidence'):
   ref=state['index_evidence'];saved=client.store.get(ref['key']);require(saved is not None and hashlib.sha256(saved.body).hexdigest()==ref['sha256'],'filing_cached_index_mismatch');raw=saved.body
  else:raw,ref=request(client,endpoint,params,post=not dart,key=key)
  try:data=json.loads(raw)
  except(ValueError,UnicodeDecodeError):raise SourceIssue('filing_invalid_index_json')from None
  if dart:client._dart_index_cache=((endpoint,tuple(sorted(params.items())),ref['sha256']),data,ref)
 if not any(x.get('sha256')==ref['sha256'] for x in client.evidence):client.evidence.append(ref)
 if dart:
  if data.get('status')=='013':client.expected_records=0;return [],None
  require(data.get('status')=='000','dart_provider_status_'+str(data.get('status')));entries=data['list'];total=int(data['total_count']);pages=int(data['total_page'])
 else:entries=data.get('announcements');total=int(data.get('totalRecordNum',0));pages=int(data.get('totalpages',0))
 require(isinstance(entries,list)and all(isinstance(v,dict)for v in entries),'filing_index_shape')
 if state:require(state['total']==total,'source_changed_refresh_required')
 client.expected_records=total
 if not total:require(not entries,'filing_zero_count_with_rows');return [],None
 require(0<=offset<len(entries),'filing_page_truncated')
 if cninfo_history:
  n=CNINFO_HISTORY_PAGE_SIZE; ids=cninfo_ids(entries)
  expected_pages=(total+n-1)//n
  # Retained native responses sometimes report the floor instead of the
  # ceiling. Fetch the remainder and validate the full row total either way.
  require(pages in {expected_pages,total//n} and pages>0 and 1<=page<=expected_pages
          and len(ids)==min(n,total-(page-1)*n),
          'cninfo_page_count_mismatch')
  pages=expected_pages
  require(ids[:offset]==ordered[len(ordered)-offset:],'cninfo_cursor_identity_mismatch')
  committed=getattr(client,'provider_ids',set())
  require(len(committed)==len(ordered) and not committed.intersection(ids[offset:]),
          'cninfo_repeated_filing_id')
 batch=min(8,max(1,getattr(client,'dart_batch_size',1))) if dart else 1
 stop=min(offset+batch,len(entries));rows=[]
 for filing in entries[offset:stop]:
  rid=str(filing['rcept_no'if dart else'announcementId'])
  day=datetime.strptime(filing['rcept_dt'],'%Y%m%d').date().isoformat()if dart else datetime.fromtimestamp(filing['announcementTime']/1000,ZoneInfo('Asia/Shanghai')).date().isoformat()
  require(start<=day<end,'filing_outside_requested_period')
  client.evidence[:]=[ref]
  doc,error=original(client,source,filing,key)
  value={'filing':filing,'primary_document':doc,'document_error':error,'index_request':{'method':'GET'if dart else'POST','endpoint':endpoint,'parameters':params},'index_evidence':ref}
  row=item(rid,value,doc['source_url']if doc else endpoint,day,basis='provider')
  if batch>1:row['filing_evidence']=list(client.evidence)
  rows.append(row)
 if stop<len(entries):following={'page':page,'offset':stop,'total':total,'index_evidence':ref}
 elif page<pages:following={'page':page+1,'offset':0,'total':total}
 else:following=None
 if following and cninfo_history:following['page_size']=CNINFO_HISTORY_PAGE_SIZE
 return rows,json.dumps(following)if following else None
