"""Small resumable CDS reanalysis downloads; credentials never enter evidence."""
import hashlib,json,re,os
from urllib.parse import urlsplit
import requests
from additional_source_apis import credentials,row
from regulatory_collection import require,SourceIssue
from research_contract import canonical_json,digest

API='https://cds.climate.copernicus.eu/api/retrieve/v1'

def call(client,method,url,body=None):
    u=urlsplit(url);require(u.scheme=='https' and u.hostname=='cds.climate.copernicus.eu' and u.path.startswith('/api/retrieve/v1/'),'copernicus_unreviewed_url')
    token=credentials().get('copernicus','').strip();require(bool(token),'additional_key_missing')
    from constellation.shared_limits import admit
    admit(url)
    try:
        r=requests.request(method,url,headers={'PRIVATE-TOKEN':token},json=body,timeout=(10,30),allow_redirects=False)
        require(len(r.content)<=2*1024**2,'copernicus_metadata_too_large')
        safe=r.content.replace(token.encode(),b'[REDACTED]')
        if '/results' in url and r.status_code==200:
            document=json.loads(safe)
            asset=document.get('asset',{}).get('value',{})
            if asset.get('href'):asset['href']=urlsplit(asset['href'])._replace(query='',fragment='').geturl()
            safe=json.dumps(document).encode()
        client.save(safe,url,'application/json')
        if r.status_code in (404,410) and re.fullmatch(r'/api/retrieve/v1/jobs/[A-Za-z0-9-]+(?:/results)?',u.path):
            raise SourceIssue('copernicus_expired_job',True)
        require(r.status_code in (200,201,202),'source_http_'+str(r.status_code))
        return r.json()
    except SourceIssue:raise
    except Exception:raise SourceIssue('copernicus_request_failed',True) from None

def request_spec(job):
    from datetime import date,timedelta
    p=job['parameters'];start=p.get('data_start',job['start']);end=p.get('data_end',job['end'])
    days=[];day=date.fromisoformat(start);stop=date.fromisoformat(end)
    require(day<stop and (day.year,day.month)==((stop-timedelta(days=1)).year,(stop-timedelta(days=1)).month),
            'copernicus_request_crosses_month')
    while day<stop:days.append(day.strftime('%d'));day+=timedelta(days=1)
    request={'variable':['2m_temperature','total_precipitation'],'year':[start[:4]],'month':[start[5:7]],'day':days,'time':[f'{h:02d}:00' for h in range(24)],'area':p['area'],'data_format':'netcdf','download_format':'unarchived'}
    if p['dataset']=='reanalysis-era5-single-levels':request['product_type']=['reanalysis']
    return p,start,end,request


def fetch(client,job,cursor,item):
    from collection_storage import Stored,now,write_json
    p,start,end,request=request_spec(job)
    must_validate=job.get('mode')=='historical' or os.environ.get('CONSTELLATION_CDS_VERIFY_NETCDF')=='1'
    state=json.loads(cursor) if cursor else {}
    # Persist submitted job identity independently of page commits for crash recovery.
    key='constellation-backfill/copernicus/submissions/'+digest({'dataset':p['dataset'],'request':request})+'.json'
    saved=client.store.get(key)
    if saved:state=json.loads(saved.body)
    if not state.get('job_id'):
        if os.environ.get('CONSTELLATION_CDS_RETRIEVE_ONLY')=='1':
            raise SourceIssue('copernicus_queue_wait',True)
        # Single source invocation per mode; shared lock bounds concurrent submissions.
        from constellation.control import Control
        control=Control()
        with control.db() as db:
            db.execute("SELECT GET_LOCK('constellation:copernicus-submit',0) AS acquired");held=db.fetchone()['acquired']
            if not held:raise SourceIssue('copernicus_queue_wait',True)
            try:
                # A concurrent lane can register the exact request between the
                # optimistic read and lock acquisition. Reuse it under the lock.
                saved=client.store.get(key)
                if saved:state=json.loads(saved.body)
                if not state.get('job_id'):
                    active=call(client,'GET',API+'/jobs?limit=100')['jobs']
                    require(sum(r.get('status') in ('accepted','running') for r in active)<2,'copernicus_queue_wait')
                    d=call(client,'POST',API+'/processes/'+p['dataset']+'/execution',{'inputs':request});identity=d.get('jobID')
                    if not identity:
                        link=next((r['href'] for r in d.get('links',[]) if r.get('rel')=='monitor'),'');identity=link.rsplit('/',1)[-1]
                    require(bool(re.fullmatch(r'[A-Za-z0-9-]+',identity or '')),'copernicus_job_id_missing')
                    state={'job_id':identity}
                    token=write_json(client.store,key,state,saved.token if saved else None)
                    saved=Stored(canonical_json(state)+b'\n',token)
            finally:db.execute("SELECT RELEASE_LOCK('constellation:copernicus-submit')")
    identity=state['job_id'];require(bool(re.fullmatch(r'[A-Za-z0-9-]+',identity)),'copernicus_invalid_job_id')
    source_url='https://cds.climate.copernicus.eu/datasets/'+p['dataset']
    if state.get('verified_result'):
        from disclosure_collection import get_bytes
        retained=state['verified_result']; payload=retained['payload']; ref=retained['artifact']
        require(payload['request_id']==identity and payload['dataset']==p['dataset'] and
                payload['reference_location']==p['location'] and payload['request']==request and
                payload['data_start']==start and payload['data_end_exclusive']==end and
                payload['artifact_sha256']==ref['sha256'] and payload.get('verified_netcdf_scope'),
                'copernicus_retained_result_scope_mismatch')
        raw=get_bytes(client.store,ref['key'],ref['sha256'])
        require(len(raw)==payload['artifact_bytes'],'copernicus_retained_result_size_mismatch')
        client.evidence.extend(retained['source_evidence'])
        return [row(item,digest(payload),payload,source_url,None)],None
    def expired(reason):
        # CDS can retain a successful job after its downloadable asset expires.
        # Preserve that identity, then conditionally clear only this submission.
        # The next bounded pass resubmits under the normal two-job admission lock.
        receipt={'previous_submission':state,'reason':reason,'request_sha256':digest(request),'expired_at':now()}
        write_json(client.store,'constellation-backfill/copernicus/expired/'+digest(receipt)+'.json',receipt)
        write_json(client.store,key,{'expired_job_id':identity,'reason':reason},saved.token if saved else None)
        previous=json.loads(cursor)if cursor else{}
        return [],json.dumps({'expired_job_id':identity,'poll':previous.get('poll',0)+1})
    try:status=call(client,'GET',API+'/jobs/'+identity).get('status')
    except SourceIssue as exc:
        if exc.code=='copernicus_expired_job':return expired(exc.code)
        raise
    if status in ('accepted','running'):
        # A changing poll counter is an operational cursor, never a data row.
        return [],json.dumps({'job_id':identity,'poll':(json.loads(cursor).get('poll',0) if cursor else 0)+1})
    require(status=='successful','copernicus_job_'+str(status))
    try:result=call(client,'GET',API+'/jobs/'+identity+'/results')
    except SourceIssue as exc:
        if exc.code=='copernicus_expired_job':return expired(exc.code)
        raise
    asset=result.get('asset',{}).get('value',{});url=asset.get('href','');u=urlsplit(url)
    require(u.scheme=='https' and u.hostname and (u.hostname.endswith('.ecmwf.int') or u.hostname.endswith('.climate.copernicus.eu')) and not u.username and not u.password,'copernicus_unreviewed_download')
    expected=int(asset['file:size']);require(0<expected<=16*1024**2,'copernicus_download_too_large_split_scope')
    try:
        # Signed provider URLs are used only in memory; saved provenance omits query.
        with requests.get(url,stream=True,timeout=(10,60),allow_redirects=False) as r:
            if r.status_code in (404,410):return expired('copernicus_successful_job_asset_expired')
            require(r.status_code==200,'source_http_'+str(r.status_code));chunks=[];size=0
            for chunk in r.iter_content(65536):size+=len(chunk);require(size<=expected,'copernicus_download_size_mismatch');chunks.append(chunk)
        body=b''.join(chunks);require(len(body)==expected,'copernicus_download_truncated')
        require(body.startswith((b'CDF',b'\x89HDF',b'PK\x03\x04')),'copernicus_not_netcdf')
        validation=None
        if must_validate:
            from copernicus_netcdf import verify
            validation=verify(body,start,end,request)
        public_url=u._replace(query='',fragment='').geturl();client.save(body,public_url,asset.get('type','application/octet-stream'))
    except SourceIssue:raise
    except Exception:raise SourceIssue('copernicus_download_failed',True) from None
    payload={'dataset':p['dataset'],'reference_location':p['location'],'request':request,'request_id':identity,'artifact_sha256':hashlib.sha256(body).hexdigest(),'artifact_bytes':len(body),'data_start':start,'data_end_exclusive':end,'structured_weather_extraction':'pending; raw NetCDF captured','vintage_basis':'current reanalysis; not original historical forecasts'}
    if validation is not None:
        payload['verified_netcdf_scope']=validation
        # Save the validated result independently of the page CAS. A worker
        # interrupted after download can resume locally even if the URL expires.
        retained={'payload':payload,'artifact':client.evidence[-1],'source_evidence':list(client.evidence)}
        write_json(client.store,key,{**state,'verified_result':retained},saved.token if saved else None)
    return [row(item,digest(payload),payload,source_url,None)],None
