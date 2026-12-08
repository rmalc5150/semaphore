"""Evidence-bound native record adapters for the v1.1 sandbox."""
import csv
import gzip
from hashlib import sha1
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from metadata_profile_native import Blocked, MAX_BYTES, cell, detect, zip_members

VERSION = 'source-field-maps@1.1.0'
# Verified against the pinned public repository root tree; retained receipt
# records the two native subtree SHAs and this exact public URL.
MLPERF_ROOT_URL='https://api.github.com/repos/mlcommons/inference_results_v1.0/git/trees/f7759baf2fdb9e17d97f07326db6d461d6dc1ef2'
MLPERF_PREFIXES={'213bb771523f6226cdaab2aa2090667eed6e61d5':'closed',
                 '2fd7a2b2743144fac3882a2754371be667218976':'open'}
ARRAYS = {
 'crossref_proceedings': (('message','items'),'DOI',{'doi':'DOI','citation_id':'DOI','work_type':'type','title_original':('title',0)}),
 'openalex_scholarly_graph': (('results',),'id',{'citation_id':'id','doi':'doi','work_type':'type','title_original':'display_name'}),
 'cms_payments_catalog': ((),'identifier',{'catalogue_item_id':'identifier','native_item_title':'title','rights_statement':'rights'}),
 'nih_reporter': (('results',),'appl_id',{'record_key':'appl_id','provider_type':'activity_code'}),
 'zenodo_research_artifacts_and_usage': (('hits','hits'),'id',{'record_key':'id','provider_type':('metadata','resource_type','type')}),
 'usa_spending': (('results',),'generated_internal_id',{'award_id':'Award ID'}),
 'wto_eping_sps_tbt_notifications': (('items',),'id',{'registry_or_case_id':'id','subtype':'notificationType','status':'status'}),
 'wto_quantitative_restrictions_api': (('data',),'document_symbol',{'registry_or_case_id':'document_symbol','subtype':'type'}),
 'taiwan_twse_mops_issuer_and_revenue_archives': ((),'公司代號',{'registry_entity_id':'公司代號','legal_name':'公司名稱','reported_activity_text':'營業項目'}),
 'eodhd': ((),'Code',{'registry_entity_id':'Code','legal_name':'Name'}),
 'eodhd_market': ((),'date',{'observation_kind':'date'}),
 'usgs_earthquakes': (('features',),'id',{'feature_id':'id','geometry_type':('geometry','type')}),
}
MEASURE = {'usa_spending': [('award_amount','Award Amount',None)],
 'eodhd_market': [(v,v,None) for v in ('open','high','low','close','adjusted_close','volume')],
 'usgs_earthquakes':[('magnitude',('properties','mag'),('properties','magType'))],
 'imf_portwatch_shipping_activity':[('portcalls','portcalls',None)],
 'fred_alfred_series_and_vintages':[('series_value','value',None)]}


def at(node, path):
    try:
        for k in path:
            node=node[k]
    except (IndexError, KeyError, TypeError):
        return None
    return node


def pointer(path):
    return ''.join('/'+str(k).replace('~','~0').replace('/','~1') for k in path)


def as_path(p):
    return p if isinstance(p,tuple) else (p,)


def attach(fields, override, name, doc, anchor, path, coord=None):
    value=at(doc,path)
    if value is None or value=='':
        return
    key='@source:'+name
    fields[key]=cell(value,'json_pointer',path=pointer((*anchor,*path)),**(coord or {}))
    override[name]=key


def source_context(metadata,spec):
    return spec.get('record_context') or {}


def unwrap(raw, fmt, metadata, number):
    source=metadata['source_key']
    if fmt=='zip' and source in {'caiso_prices','hkex_news','south_korea_fss_opendart'}:
        allowed={'caiso_prices':{'delimited'},'hkex_news':{'html','pdf'},'south_korea_fss_opendart':{'xml','html','pdf'}}[source]
        members=[(name,body,detect(body)) for name,body,_ in zip_members(raw) if body is not None and detect(body) in allowed]
        if len(members)!=1:
            raise Blocked('original_package_member_not_unique')
        member,body,kind=members[0]
        return kind,body,{'archive_member_path':member}
    if source=='openalex_scholarly_graph' and fmt=='gzip':
        # This is an original snapshot of discovery records, not full-text evidence.
        return 'openalex_gzip',raw,{'compression':'gzip'}
    if source=='ilostat_labor_statistics' and number==24 and fmt=='gzip':
        return 'ilostat_rds_gzip',raw,{'compression':'gzip'}
    if source=='market_source_238' and number==24 and raw.startswith(b'HEADER RECORD*******LIBRARY HEADER RECORD!!!!!!!'):
        return 'sas_xpt',raw,{}
    if source=='uk_mhra' and fmt=='unsupported':
        first=raw.lstrip(b'\xef\xbb\xbf')[:12000]
        if b'Product name' in first and b'Designation number' in first:
            return 'mhra_delimited',raw,{}
    return fmt,raw,{}


def openalex_record(raw,key):
    matches=[]
    used=0
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        for i in range(1,200001):
            line=stream.readline(MAX_BYTES+1)
            if not line:
                break
            used+=len(line)
            if len(line)>MAX_BYTES or used>64*1024*1024:
                raise Blocked('expanded_openalex_budget_exceeded')
            if i==1 or key.encode() in line:
                r=json.loads(line)
                if i==1 and isinstance(r,dict) and isinstance(r.get('results'),list):
                    if stream.read(1).strip():
                        raise Blocked('unexpected_extra_openalex_api_records')
                    matches.extend((o,('results',j),{'compression':'gzip'})
                                   for j,o in enumerate(r['results']) if o.get('id')==key)
                    break
                if r.get('id')==key:
                    matches.append((r,(),{'ndjson_line':i,'compression':'gzip'}))
        else:
            raise Blocked('expanded_openalex_line_budget_exceeded')
    if len(matches)!=1:
        raise Blocked('missing_or_ambiguous_native_record')
    return matches[0]


def json_adapter(raw,fmt,metadata,spec):
    k=metadata['source_key']; identity=metadata['provider_record_id']
    if fmt not in {'json','openalex_gzip'} or k not in set(ARRAYS)|{
        'fred_alfred_series_and_vintages','imf_portwatch_shipping_activity','sec_companyfacts','google_patents_bigquery',
        'trade_screening','mlperf_results','market_source_169'}:
        return None
    context=source_context(metadata,spec)
    cc={}
    if fmt=='openalex_gzip':
        record,anchor,cc=openalex_record(raw,identity)
        mapping=ARRAYS[k][2]
    else:
        data=json.loads(raw)
        if k=='market_source_169':
            src=spec.get('raw_source_url')
            r=urlsplit(src or '')
            allowed=re.fullmatch(r'/v0/item/([0-9]+)\.json',r.path)
            declared=context.get('id') or (allowed[1] if allowed and r.hostname=='hacker-news.firebaseio.com'
                                          and context.get('resource_url')==src else None)
            if not isinstance(data,dict) or declared is None or str(data.get('id'))!=str(declared):
                raise Blocked('native_public_post_identity_missing')
            if not data.get('text') or data.get('deleted') or data.get('dead'):
                raise Blocked('original_post_text_unavailable')
            from lxml import html
            item=cell(' '.join(html.fromstring('<div>'+data['text']+'</div>').text_content().split()),'json_pointer',path='/text')
            f,m={},{}
            for name,key in {'platform_post_id':'id','post_kind':'type','parent_post_id':'parent','author_platform_id':'by'}.items():
                attach(f,m,name,data,(),(key,))
            return f,[item],m,[]
        if k in {'trade_screening','mlperf_results'}:
            if k=='trade_screening':
                path,key,match=('results',),'id',context.get('id')
                mapping={'record_key':'id','provider_type':'source'}
            else:
                path,key,match=('tree',),'path',context.get('path')
                mapping={'catalogue_item_id':'path','item_type':'type'}
                prefix=MLPERF_PREFIXES.get(data.get('sha'))
                src=spec.get('raw_source_url')
                if (prefix and context.get('repository')=='mlcommons/inference_results_v1.0'
                    and context.get('commit')==MLPERF_ROOT_URL.rsplit('/',1)[-1]
                    and src=='https://api.github.com/repos/mlcommons/inference_results_v1.0/git/trees/'+data['sha']+'?recursive=1'
                    and isinstance(match,str) and match.startswith(prefix+'/')):
                    match=match.split('/',1)[1]
                    cc={'repository_root_reference':MLPERF_ROOT_URL,'subtree_prefix':prefix,'subtree_sha':data['sha']}
            rows=at(data,path)
            if not match or not isinstance(rows,list):
                raise Blocked('committed_native_record_identity_missing')
            hits=[i for i,r in enumerate(rows) if str(r.get(key))==str(match) and
                  (k!='trade_screening' or r.get('source')==context.get('source')) and
                  (k!='mlperf_results' or r.get('sha')==context.get('blob_sha'))]
            if len(hits)!=1:
                raise Blocked('missing_or_ambiguous_native_record')
            f,m={},{}
            for name,v in mapping.items():
                attach(f,m,name,data,(),(*path,hits[0],v),cc)
            return f,[],m,[]
        if k=='sec_companyfacts':
            ns,concept,unit=context.get('namespace'),context.get('concept'),context.get('unit')
            fact=context.get('fact')
            if not(ns and concept and unit and isinstance(fact,dict) and fact):
                raise Blocked('committed_xbrl_fact_identity_missing')
            stem=('facts',ns,concept,'units',unit)
            rows=at(data,stem) or []
            matches=[i for i,r in enumerate(rows) if r==fact]
            received, expected = (str(x) for x in (data.get('cik'),context.get('cik')))
            if (len(matches)!=1 or not re.fullmatch(r'[0-9]{1,10}',received)
                or not re.fullmatch(r'[0-9]{1,10}',expected) or int(received)!=int(expected)):
                raise Blocked('missing_or_ambiguous_native_record')
            anchor=(*stem,matches[0])
            f, overrides={},{ }
            for name,path in {'issuer_identifier':('cik',),'concept_qname':('facts',ns,concept,'label'),
                              'filing_form':(*anchor,'form'),'fiscal_year':(*anchor,'fy'),
                              'fiscal_period':(*anchor,'fp'),'accession_number':(*anchor,'accn')}.items():
                if name=='concept_qname':
                    # Namespace and local name are themselves native object keys.
                    f['@source:concept_qname']=cell(f'{ns}:{concept}','json_pointer',path=pointer(('facts',ns,concept)))
                    overrides[name]='@source:concept_qname'
                else:
                    attach(f,overrides,name,data,(),path)
            f['@source:xbrl_unit']=cell(unit,'json_pointer',path=pointer(stem))
            f['@source:xbrl_namespace']=cell(ns,'json_pointer',path=pointer(('facts',ns)))
            overrides.update(unit_ref='@source:xbrl_unit',taxonomy_namespace='@source:xbrl_namespace')
            attach(f,overrides,'xbrl_value',data,(),(*anchor,'val'))
            for dim in ('start','end'):
                attach(f,overrides,'xbrl_'+dim,data,(),(*anchor,dim))
            return f,[],overrides,[dict(metric_key=f'{ns}:{concept}',value_pointer='@source:xbrl_value',
                        unit_pointer='@source:xbrl_unit',period_start_pointer='@source:xbrl_start',period_end_pointer='@source:xbrl_end')]
        if k=='google_patents_bigquery':
            cols=at(data,('schema','fields')) or []
            names=[c['name'] for c in cols]
            if 'publication_number' not in names:
                return None
            idx=names.index('publication_number')
            rows=data.get('rows',[])
            matches=[i for i,r in enumerate(rows) if at(r,('f',idx,'v'))==identity]
            if len(matches)!=1:
                raise Blocked('missing_or_ambiguous_native_record')
            f,overrides={},{}
            for target,key in dict(publication_id='publication_number',application_id='application_number',
                        family_id='family_id',jurisdiction='country_code',kind_code='kind_code').items():
                if key in names:
                    attach(f,overrides,target,data,(),('rows',matches[0],'f',names.index(key),'v'))
            return f,[],overrides,[]
        if k=='fred_alfred_series_and_vintages':
            bits=identity.split(':')
            if len(bits)!=4:
                raise Blocked('committed_series_identity_missing')
            collection=('observations',)
            matches=[i for i,r in enumerate(at(data,collection) or []) if
                [r.get(j) for j in ('date','realtime_start','realtime_end')]==bits[1:]]
            mapping={'vintage_id':'realtime_start','native_observation_date':'date'}
        elif k=='imf_portwatch_shipping_activity':
            collection=('features',)
            want=context.get('ObjectId')
            matches=[i for i,r in enumerate(at(data,collection) or [])
                     if want is not None and str(at(r,('attributes','ObjectId')))==str(want)]
            mapping={'series_key':'portid'}
        else:
            collection,key,mapping=ARRAYS[k]
            native_key=identity
            if k=='taiwan_twse_mops_issuer_and_revenue_archives' and metadata['dataset_key']=='twse_monthly_revenue':
                bits=identity.split(':')
                if len(bits)!=2:
                    raise Blocked('committed_revenue_identity_missing')
                native_key=bits[0]
                mapping={'series_key':'公司代號','vintage_id':'出表日期'}
            if k=='wto_quantitative_restrictions_api':
                if not identity.startswith('notifications:'):
                    return None
                native_key=identity.split(':',1)[1]
            if k=='eodhd':
                native_key,sep,exchange=identity.rpartition('.')
                req=urlsplit(spec.get('raw_source_url') or '')
                if not sep or req.path.rstrip('/').split('/')[-1]!=exchange:
                    raise Blocked('native_listing_exchange_not_verified')
            if k=='eodhd_market':
                bits=identity.split(':')
                if len(bits)!=3 or bits[1]!='prices':
                    return None
                native_key=bits[2]
                mapping={}
            dataset=at(data,collection)
            if not isinstance(dataset,list):
                return None
            matches=[i for i,r in enumerate(dataset) if str(at(r,(key,)))==str(native_key)
                and (k!='eodhd' or str(at(r,('Code',)))+'.'+str(exchange)==identity)
                and (k!='taiwan_twse_mops_issuer_and_revenue_archives'
                     or metadata['dataset_key']!='twse_monthly_revenue' or str(at(r,('資料年月',)))==bits[1])]
        if len(matches)!=1:
            raise Blocked('missing_or_ambiguous_native_record')
        anchor=(*collection,matches[0])
        if k=='imf_portwatch_shipping_activity':
            anchor=(*anchor,'attributes')
        record=at(data,anchor)
    f, overrides, measurements={}, {}, []
    for target,path in mapping.items():
        attach(f,overrides,target,record,anchor,as_path(path),cc)
    if k in {'fred_alfred_series_and_vintages','eodhd_market'}:
        # The original request identifies the series/symbol; the matched body
        # identifies the observation date and vintage.
        source_url=(spec.get('raw_source_url') or '').strip()
        request=urlsplit(source_url)
        target,value=('series_key',identity.split(':')[0]) if k.startswith('fred') else ('symbol_as_reported',identity.split(':')[0])
        request_match=(parse_qs(request.query).get('series_id')==[value] if k.startswith('fred') else
                       request.path.rstrip('/').split('/')[-1]==value)
        if not request_match:
            raise Blocked('native_series_request_identity_not_verified')
        f['@source:'+target]=cell(value,'native_request_uri',uri=source_url)
        overrides[target]='@source:'+target
        attach(f,overrides,'native_observation_date',record,anchor,('date',),cc)
    if k=='usgs_earthquakes':
        geometry_path=pointer((*anchor,'geometry'))
        f['@source:geometry_ref']=cell(geometry_path,'json_pointer',path=geometry_path)
        overrides['geometry_ref']='@source:geometry_ref'
    native_measurements = list(MEASURE.get(k,[]))
    if k=='taiwan_twse_mops_issuer_and_revenue_archives' and metadata['dataset_key']=='twse_monthly_revenue':
        native_measurements.append(('monthly_revenue','營業收入-當月營收',None))
    for name,p,u in native_measurements:
        attach(f,overrides,'measure_'+name,record,anchor,as_path(p),cc)
        if u:
            attach(f,overrides,'unit_'+name,record,anchor,as_path(u),cc)
        metrics=dict(metric_key=name,value_pointer='@source:measure_'+name,unit_pointer='@source:unit_'+name)
        if k in {'fred_alfred_series_and_vintages','eodhd_market'}:
            metrics.update(period_start_pointer='@source:native_observation_date',period_end_pointer='@source:native_observation_date')
        if k=='fred_alfred_series_and_vintages':
            metrics['metric_key']=identity.split(':',1)[0]
        measurements.append(metrics)
    return f,[],overrides,measurements


def csv_adapter(raw,fmt,metadata,spec):
    source=metadata['source_key']; context=source_context(metadata,spec)
    if not ((source in {'caiso_prices','taiwan_customs_trade_statistics'} and fmt=='delimited') or fmt=='mhra_delimited'):
        return None
    txt=raw.decode('cp1252' if fmt=='mhra_delimited' else 'utf-8-sig')
    rows=csv.reader(io.StringIO(txt,newline=''),strict=True)
    if fmt=='mhra_delimited':
        for i,header in enumerate(rows,1):
            header=[x.strip() for x in header]
            if {'Product name','Designation number'}<=set(header):
                break
            if i>10:
                raise Blocked('mhra_register_header_not_found')
        else:
            raise Blocked('mhra_register_header_not_found')
        rec=context.get('record') or {}
        want={x:rec.get(x) for x in ('Product name','Designation number') if rec.get(x)}
        if not want:
            for col in ('Product name','Designation number'):
                norm=re.sub(r'[^a-z]','',col.lower())
                item=next((v for key,v in rec.items() if re.sub(r'[^a-z]','',key.lower())==norm and v),None)
                if item:
                    want[col]=item
        mapping={'row_key':'Designation number','product_name':'Product name','active_substance':'Active substance',
                 'orphan_condition':'Orphan Condition'}
    else:
        i=1
        header=next(rows)
        if source=='caiso_prices':
            keys=('NODE','INTERVALSTARTTIME_GMT','INTERVALENDTIME_GMT','MARKET_RUN_ID','LMP_TYPE','XML_DATA_ITEM','MW')
            want={x:context[x] for x in keys if x in context}
            if len(want)!=len(keys):
                raise Blocked('committed_market_interval_identity_missing')
            mapping={'symbol_as_reported':'NODE','observation_kind':'XML_DATA_ITEM','price_basis':'LMP_TYPE'}
        else:
            bits=metadata['provider_record_id'].split(':')
            if len(bits)!=2:
                raise Blocked('committed_table_row_identity_missing')
            want={'年度':bits[0],'月份':bits[1]}
            mapping={}
    if not want or not set(want)<=set(header):
        raise Blocked('committed_table_row_identity_missing')
    matches=[]
    for line,values in enumerate(rows,i+1):
        def matches_value(key,wanted):
            actual = str(values[header.index(key)]).strip()
            wanted = str(wanted).strip()
            if source=='taiwan_customs_trade_statistics' and key in ('年度','月份'):
                return (re.fullmatch(r'[0-9]{1,4}',actual) and re.fullmatch(r'[0-9]{1,4}',wanted)
                        and int(actual)==int(wanted))
            return actual==wanted
        if len(values)==len(header) and all(matches_value(k,v) for k,v in want.items()):
            matches.append((line,values))
    if len(matches)!=1:
        raise Blocked('missing_or_ambiguous_native_record')
    line,values=matches[0]
    f={k:cell(v,'delimited_cell',row=line,column=pos) for pos,(k,v) in enumerate(zip(header,values),1)}
    f.update({f'@{k}':cell(v,'delimited_record',row=line) for k,v in
              dict(delimiter=',',column_names=header,header_row=i,logical_row_number=line).items()})
    metrics=[]
    if source=='caiso_prices':
        metrics=[dict(metric_key=context['XML_DATA_ITEM'],value_pointer='MW',
                      period_start_pointer='INTERVALSTARTTIME_GMT',period_end_pointer='INTERVALENDTIME_GMT')]
    elif source=='taiwan_customs_trade_statistics':
        f['@source:row_key']=cell(metadata['provider_record_id'],'delimited_record',row=line,
                                  columns=[header.index(k)+1 for k in ('年度','月份')])
        mapping['row_key']='@source:row_key'
        metrics=[dict(metric_key=key,value_pointer=key) for key in header if key.startswith(('出口總值','進口總值'))]
    return f,[],mapping,metrics


def survey_header(raw):
    # Dataset-level native transport header, not a person, survey row, or value.
    if len(raw)<240 or not raw.startswith(b'HEADER RECORD*******LIBRARY HEADER RECORD!!!!!!!'):
        raise Blocked('invalid_sas_xpt_library_header')
    return {'@source:data_format':cell('SAS XPORT','byte_range',start=0,end=80)},[],{
        'data_format':'@source:data_format'},[]


_RDS_INSPECT = '''
import json, resource, sys
resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
try:
    import numpy as np
    import pandas as pd
    import rdata
except ImportError:
    sys.exit(3)
# Some ILOSTAT factors have a declared NA level. Preserve it as missing,
# since pandas Categorical does not allow NA as a category label.
def factor_labels(codes, attrs):
    levels = attrs["levels"]
    def label(code):
        if np.ma.is_masked(code) or code == -2147483648:
            return None
        if not 1 <= code <= len(levels):
            raise ValueError("invalid R factor code")
        return levels[code - 1]
    return np.fromiter((label(code) for code in codes), dtype=object, count=len(codes))
constructors = {**rdata.conversion.DEFAULT_CLASS_MAP, "factor": factor_labels, "ordered": factor_labels}
frame = rdata.read_rds(sys.argv[1], constructor_dict=constructors)
if not isinstance(frame, pd.DataFrame):
    sys.exit(4)
columns = [str(c) for c in frame.columns]
if not {"ref_area", "indicator", "time", "obs_value"}.issubset(columns) or frame.empty:
    sys.exit(4)
print(json.dumps({"rows": len(frame), "columns": columns}))
'''


def ilostat_rds(raw):
    # The committed provider ID identifies the full release, not one row.
    limit=16*1024*1024
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        expanded=stream.read(limit+1)
    if len(expanded)>limit:
        raise Blocked('expanded_ilostat_rds_budget_exceeded')
    if not expanded.startswith((b'X\n\x00\x00\x00\x02', b'X\n\x00\x00\x00\x03')):
        raise Blocked('expected_ilostat_rds_serialization')
    with TemporaryDirectory(prefix='optima-ilostat-') as directory:
        path=Path(directory)/'dataset.rds'
        path.write_bytes(expanded)
        try:
            result=subprocess.run([sys.executable,'-c',_RDS_INSPECT,str(path)],
                                  env={**os.environ,'OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1'},
                                  capture_output=True,timeout=25,check=False)
        except subprocess.TimeoutExpired as exc:
            raise Blocked('ilostat_rds_reader_timeout') from exc
    if result.returncode==3:
        raise Blocked('ilostat_rds_reader_dependency_missing')
    if result.returncode:
        raise Blocked('unreadable_or_unexpected_ilostat_rds_table')
    schema=json.loads(result.stdout)
    return {'@source:data_format':cell('gzip-compressed RDS','dataset_member',table=1,
                row_count=schema['rows'],columns=schema['columns'])},[],{'data_format':'@source:data_format'},[]


def add_native_fields(source, number, fields, spec, metadata):
    updates={}
    url=(spec.get('raw_source_url') or '')
    uri=urlsplit(url)
    provid=metadata['provider_record_id']
    def native_uri(name,parsed):
        if parsed:
            fields['@source:'+name]=cell(parsed,'native_request_uri',uri=url)
            updates[name]='@source:'+name
    if source=='edinet_filings' and number==7 and re.search(r'/documents/'+re.escape(provid)+r'$',uri.path):
        native_uri('filing_id',provid)
    if source=='south_korea_fss_opendart' and any(
            query.get(name)==[provid] for query in [parse_qs(uri.query)] for name in ('rcept_no','rcp_no')):
        native_uri('filing_id',provid)
    if source=='cninfo_mainland_china_company_disclosures' and uri.path.rsplit('/',1)[-1].split('.')[0]==provid:
        native_uri('filing_id',provid)
    if source=='europe_pmc_fulltext':
        for path,item in fields.items():
            if not path.endswith('/text()') or '/article-id' not in path:
                continue
            kind=fields.get(path.removesuffix('/text()')+'/@pub-id-type')
            if kind and kind[0] in ('pmc','pmcid','doi'):
                updates.setdefault('doi' if kind[0]=='doi' else 'pmcid',path)
        updates.update({k:v for k,v in {'title_original':'front/article-meta/title-group/article-title/text()',
                         'journal_id':'front/journal-meta/journal-id[1]/text()'}.items() if v in fields})
    if source=='ted_notices' and number==11:
        for k,field in (('procedure_id','ContractFolderID'),('notice_id','ID')):
            paths=[p for p in fields if re.search(r'(?:^|/)\{[^}]+\}'+field+r'/text\(\)$',p)]
            shallow=[p for p in paths if re.fullmatch(r'\{[^}]+\}'+field+r'/text\(\)',p)]
            if len(shallow)==1: updates[k]=shallow[0]
    return updates

def bis_csv_header(raw,spec):
    source=urlsplit(spec.get('raw_source_url') or '')
    m=re.fullmatch(r'/api/v2/data/dataflow/([^/]+)/([^/]+)/([^/]+)/[^/]+',source.path)
    header=next(csv.reader([raw.split(b'\n',1)[0].decode('utf-8-sig')]))
    if not m or source.hostname!='stats.bis.org' or not {'TIME_PERIOD','OBS_VALUE'}<=set(header):
        raise Blocked('native_sdmx_schema_not_verified')
    fields,selectors={},{}
    for name,value in zip(('agency_id','dataflow_id','dataflow_version'),m.groups()):
        pointer='@bis:'+name
        fields[pointer]=cell(value,'native_request_uri',uri=spec['raw_source_url'])
        selectors[name]=pointer
    return fields,[],selectors,[]

def mlperf_blob(raw,spec):
    context=spec.get('record_context') or {}
    path,commit,blob=(context.get(k) for k in ('path','commit','blob_sha'))
    src=spec.get('raw_source_url') or ''
    if not path or not re.fullmatch('[a-f0-9]{40}',commit or '') or (
            src!='https://raw.githubusercontent.com/mlcommons/inference_results_v1.0/'+commit+'/'+path
            or context.get('repository')!='mlcommons/inference_results_v1.0'):
        raise Blocked('native_repository_blob_identity_missing')
    # Git-object SHA is used only for repository identity, not transport integrity.
    # The raw evidence is independently verified by SHA-256 before reaching this code.
    h=sha1(b'blob '+str(len(raw)).encode()+b'\x00'+raw).hexdigest()
    if h!=blob:
        raise Blocked('native_repository_blob_hash_mismatch')
    return {'@native_item':cell(path,'native_request_uri',uri=src,blob_sha=blob),
            '@native_type':cell('original_benchmark_blob','byte_range',start=0,end=len(raw))},[],{
            'catalogue_item_id':'@native_item','item_type':'@native_type'},[]
