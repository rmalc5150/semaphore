"""Generate scoped committed-archive lookups on m7i from the issuer review snapshot."""
import argparse
import csv
from collections import defaultdict
import gzip
import json
from pathlib import Path
import re

from eodhd_recovery_worker import issuer_norm, same_name
from eodhd_company_rds_import import cik

SEC='sec_edgar'
DOC='disclosure_documents'
HK='hkex_news'
JP='edinet_filings'
CN='cninfo_mainland_china_company_disclosures'
KR='south_korea_fss_opendart'
UK='market_source_174'
BR='market_source_178'
ROUTES={
    SEC:('filings',None,None),
    DOC:('documents',None,None),
    HK:('filings','$.payload.data.STOCK_CODE',r'(?i)^\s*(annual report(?: and accounts)?(?:\s*20\d\d)?|20\d\d\s*annual report|年報|20\d\d年年報)\s*$'),
    JP:('specialist_inputs','$.payload.data.secCode',None),
    CN:('specialist_inputs','$.payload.data.filing.secCode',r'^(?:.*?[:：])?\s*(19|20)\d\d\s*年?\s*年度报告(?:[（(][^）)]*(?:修订|更新|更正)[^）)]*[）)])?\s*$'),
    KR:('specialist_inputs','$.payload.data.filing.stock_code',r'^\s*(?:\[[^\]]+\]\s*)?사업보고서\s*\('),
    UK:('filing_documents','$.payload.data.company_number',None),
}
def load(path):
    op=gzip.open if path.suffix=='.gz' else open
    with op(path,'rt',encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]
def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def csvrows(path):
    with path.open(encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))
def prepare(out,recovery,initial):
    pending=csvrows(recovery/'industry-recovery-unresolved.csv')
    ids={x['issuer_uuid']:x for x in load(recovery/'identity-index.jsonl')}
    submissions={x['cik']:x.get('data') or {} for x in load(recovery/'sec-submissions.jsonl')}
    plans={x['key']:x for x in load(initial/'issuer-plan.jsonl.gz')}
    companies=load(recovery/'uk-company-register.jsonl')
    uk=defaultdict(set)
    for x in companies:
        if x.get('status')=='received' and x.get('company_number') and issuer_norm(x.get('name')):
            uk[issuer_norm(x['name'])].add(x['company_number'])
    sec_tickers=defaultdict(set)
    for code,name,ticker,exchange in json.loads((recovery/'sec-tickers.json').read_text())['data']:
        if issuer_norm(name) and cik(code):sec_tickers[issuer_norm(name)].add((cik(code),ticker,exchange))
    targets={}
    for row in pending:
        uid=row['issuer_uuid']; ident=ids[uid]; plan=plans[ident['key']]
        alias=sorted({n for n in [row['name'],plan['name'],*[p['name'] for p in plan['profiles']]] if issuer_norm(n)})
        keys=defaultdict(dict)
        anchors=set(ident['candidate_ciks'])
        verified={code for code in anchors if any(same_name(submissions.get(code,{}).get('name'),n) for n in alias)}
        for p in plan['profiles']:
            t,x=p['provider_symbol'].rsplit('.',1)
            if x in {'US','NASDAQ','NYSE'}:
                for n in alias:
                    verified.update(c for c,ticker,_ in sec_tickers[issuer_norm(n)] if t.upper().replace('.','-')==ticker.upper().replace('.','-'))
        for code in verified or anchors:
            if len(verified or anchors)==1:keys[SEC][code]='sec_cik_with_issuer_name' if verified else 'cik_confirmation_required'
        for n in alias:
            if len(uk[issuer_norm(n)])==1 and any(p['provider_exchange'] in {'LSE','IL'} or p.get('domicile') in {'UK','United Kingdom'} for p in plan['profiles']):
                keys[UK][next(iter(uk[issuer_norm(n)]))]='companies_house_number_with_issuer_name'
        if len(keys[UK])!=1:keys.pop(UK,None)
        for p in plan['profiles']:
            t,x=p['provider_symbol'].rsplit('.',1)
            rule={'HK':(HK,1,5),'TSE':(JP,4,4),'TO':(None,0,0),'KO':(KR,6,6),'KQ':(KR,6,6),'SHG':(CN,6,6),'SHE':(CN,6,6),'BJ':(CN,6,6)}.get(x)
            if rule and rule[0] and t.isdigit() and rule[1]<=len(t)<=rule[2]:
                src=rule[0]; t=t.zfill(5) if src==HK else t
                keys[src][t]='venue_qualified_security_code_needs_filer_name'
        if any(p['provider_exchange']=='SA' or p.get('domicile')=='Brazil' for p in plan['profiles']):
            keys[BR]={}
        targets[uid]={'name':row['name'],'aliases':alias,'routes':dict(keys),'cik_conflict':len(verified or anchors)>1,
          'previous_status':row['status'],'isins':plan['anchors']['isin'],'provider_symbols':[p['provider_symbol'] for p in plan['profiles']]}
    if len(targets)!=len(pending):raise ValueError('duplicate issuer UUID')
    write(out/'targets.json',targets)
    return targets

def q(s):
    return "'"+s.replace("'","''")+"'"
def j(path):
    return f'json_extract_scalar(record_json,{q(path)})'
def J(path):
    return f'json_format(json_extract(record_json,{q(path)}))'
def projection(id_,title,fields):
    return ',\n'.join([f'{id_} AS issuer_key',f'{title} AS title',
      f"{j('$.source_record_id')} AS filing_id",f"{j('$.source_url')} AS source_url",
      f"substr(coalesce({j('$.payload.filing_date')},{j('$.event_at.value')}),1,10) AS filing_date",
      f"{j('$.observation_id')} AS observation_id",
      *[f'{x} AS {n}' for n,x in fields.items()]])
def sql_in(expr,vals):
    return expr+' IN ('+','.join(map(q,sorted(set(vals))))+')'
def annual_sql(source,targets):
    ds,idpath,pattern=ROUTES[source]
    keys={k for t in targets.values() for k in t['routes'].get(source if source!=DOC else SEC,{})}
    # HKEX supplemental materialization is queried together with SEC documents.
    hk={k for t in targets.values() for k in t['routes'].get(HK,{})}
    if not keys and not (source==DOC and hk):return
    scope=f"source={q(source)} AND dataset={q(ds)}"
    fields={}
    join=''
    if source==SEC:
        join=" CROSS JOIN UNNEST(CAST(json_extract(record_json,'$.payload.issuer_rows') AS ARRAY(JSON))) AS u(issuer)"
        expr="lpad(json_extract_scalar(issuer,'$.cik'),10,'0')"
        title=j('$.payload.form')
        where=f"{sql_in(expr,keys)} AND {sql_in(title,['10-K','10-K405','10-KSB','20-F','40-F'])}"
        fields={'issuer_name':"json_extract_scalar(issuer,'$.company_name')",'accession':j('$.payload.accession_number')}
    elif source==DOC:
        origin=j('$.payload.origin_source')
        form=j('$.payload.form')
        title=j('$.payload.title')
        # Supplemental records carry S3 proof but may not carry stock code. SEC
        # original binds CIK in its URL and the worker revalidates accession/CIK.
        expr=f"lpad(regexp_extract({j('$.source_url')},'/data/(\\d+)/',1),10,'0')"
        if not keys:return
        where=f"{origin}='sec_edgar' AND {sql_in(expr,keys)} AND {sql_in(form,['10-K','10-K405','10-KSB','20-F','40-F'])}"
        title=form
        fields={'refs':J('$.payload.source_evidence'),'issuer_names':J('$.payload.company_names')}
    elif source==HK:
        raw=j(idpath)
        expr=f'lpad(trim({raw}),5,\'0\')'
        title=j('$.payload.title')
        where=f"regexp_like(trim({raw}),'^[0-9]{{1,5}}$') AND {sql_in(expr,keys)} AND regexp_like({title},{q(pattern)})"
        fields={'issuer_name':j('$.payload.data.STOCK_NAME'),'refs':J('$.payload.source_evidence')}
    elif source==JP:
        expr=f"substr({j(idpath)},1,4)"
        title=j('$.payload.data.docDescription')
        where=f"{sql_in(expr,keys)} AND {j('$.payload.data.docTypeCode')}='120'"
        fields={'issuer_name':j('$.payload.data.filerName'),'native_id':j('$.payload.data.edinetCode'),'period_end':j('$.payload.data.periodEnd'),'documents':J('$.payload.documents')}
    elif source in (CN,KR):
        legacy='$.payload.data.'; p=legacy+'filing.'
        def c(k):return f"coalesce({j(p+k)},{j(legacy+k)})"
        expr=c('secCode' if source==CN else 'stock_code')
        title=c('announcementTitle' if source==CN else 'report_nm')
        where=f"{sql_in(expr,keys)} AND regexp_like({title},{q(pattern)})"
        fields={'issuer_name':c('secName' if source==CN else 'corp_name'),'native_id':c('orgId' if source==CN else 'corp_code'),
                'primary_document':J('$.payload.data.primary_document'),'refs':J('$.payload.source_evidence'),'document_error':J('$.payload.data.document_error')}
    else:
        expr=j(idpath);title=j('$.payload.data.filing_description')
        where=f"{sql_in(expr,keys)} AND ({j('$.payload.data.form')}='AA' OR regexp_like({title},'(?i)accounts'))"
        fields={'refs':J('$.payload.source_evidence')}
    return 'SELECT '+projection(expr,title,fields)+f'\nFROM optima_collected_data.committed_records{join}\nWHERE {scope} AND {where}\n'

def produce_queries(out,targets):
    for source in ROUTES:
        sql=annual_sql(source,targets)
        if sql:(out/(source+'.sql')).write_text(sql,encoding='utf-8')
    from collections import Counter
    c=Counter(k for t in targets.values() for k in t['routes'])
    write(out/'route-coverage.json',{'target_count':len(targets),'route_counts':dict(c),'no_route':sum(not t['routes'] for t in targets.values())})

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('out',type=Path)
    p.add_argument('recovery',type=Path)
    p.add_argument('initial',type=Path)
    a=p.parse_args()
    produce_queries(a.out,prepare(a.out,a.recovery,a.initial))
if __name__=='__main__':main()
