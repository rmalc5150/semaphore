"""Hydrate only exact, verified, point-in-time registry matches. Read-only RDS."""
from argparse import ArgumentParser
from collections import defaultdict
from datetime import timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from uuid import UUID
from pymysql import MySQLError

from metadata_engine.runtime_db import Database
from news_agent_paragraph import artifact_key
from news_central_activity import as_time, fallback, registry_link
from news_isic_benchmark import read
from semiotic_sectors import native_industry_pair

ROOT=Path(__file__).resolve().parent
ENTITY_TYPE={'location':'place','security':'financial_listing','trial':'study'}
FUND=re.compile(r'\b(?:ETF[s]?|index fund|exchange.traded fund|shares?)\b|ETF|开放式指数基金|份额',re.I)
TRADE=re.compile(r'\b(?:bought|sold|adds?|cuts?|buying|net sellers?|net buyers?|selling|share purchases?|net buys?|holdings?|trades?|positions?)\b|增持|减持|净买入|净卖出|买入|卖出|持仓',re.I)
REPEATED_TRADES=re.compile(r'\b(?:largest (?:buys|sellers|sells|buyers|sales)|by dollar value|shares bought|shares sold)\b|最大买入|最大卖出',re.I)
TICKER_IN_TITLE = re.compile(r'\(([A-Z][A-Z0-9.-]{1,8})\)')

def verify_trade_label(article,round3):
    """Development rule for a narrow, directly evidenced securities-trading story.

    Excludes broad index commentary, a bare ticker, stock-price reactions to a
    different operating event, and a manufacturer mentioned as a traded asset.
    Leaves the model's raw choice available for separate scoring.
    """
    title=article['title']
    if not TRADE.search(title):return
    title_ids=set(TICKER_IN_TITLE.findall(title))
    hit=next((a for a in round3['activities'] if a['focus_proposal']=='primary' and
              FUND.search(a['evidence']['quote_original']) and TRADE.search(' '.join((a['action'],a['object']))) and
              (FUND.search(title) or title_ids & set(TICKER_IN_TITLE.findall(a['evidence']['quote_original']))) and
              (FUND.search(a['actor']) or FUND.search(a['object']) or
               re.search(r'\b(?:funds?|managers?|investors?)\b|基金',a['actor'],re.I))),None)
    if not hit:return
    rs=round3['isic'];old=rs['primary']
    alt=old['section'] if old['section']!='L' and old['assignment_path']=='document_text' else old.get('closest_alternative')
    if not alt or alt=='L':
        alt=next((x['section'] for x in hit['title_only'] if x['section']!='L'),None)
    rs['primary']={'section':'L','activity_id':hit['activity_id'],'closest_alternative':alt,
        'assignment_path':'document_text','decision_method':'explicit_fund_share_trading_check@1.0.0',
        'evidence':hit['evidence'],'model_primary_before_check':old,
        'reason':'The numbered passage describes trades in securities, not buying or making the investee’s underlying goods.'}
    rs['secondary']=[s for s in rs['secondary'] if s['section']!='L' and s['activity_id']!=hit['activity_id'] and
                     not REPEATED_TRADES.search(s['evidence']['quote_original'])]

def company_key(text):
    return ' '.join(re.sub(r'[,.]','',artifact_key(text)).split())

def checked_company_index(directory):
    import pyarrow.parquet as pq
    release=json.loads((directory/'company-universe-release.json').read_text())
    def load(name):
        b=(directory/(name+'.parquet')).read_bytes()
        spec=release['files'][name]
        if sha256(b).hexdigest()!=spec['sha256'] or len(b)!=spec['bytes']:raise ValueError('company_registry_checksum')
        return pq.read_table(BytesIO(b)).to_pylist()
    registered={r['company_id']:r for r in load('universe_companies') if r['review_status']=='verified'
                and r['entity_type']=='legal_entity' and as_time(r['observed_at'])}
    idx=defaultdict(list)
    for t,field in [('universe_companies','canonical_name'),('universe_aliases','alias')]:
        for row in (registered.values() if t=='universe_companies' else load(t)):
            if row['review_status']!='verified' or row['company_id'] not in registered or not as_time(row['observed_at']):continue
            k=company_key(row[field]); cid=row['company_id']
            try:uid=str(UUID(cid.removeprefix('cmp_')))
            except ValueError:continue
            idx[k].append({'company_uuid':uid,'company_id':cid,'observed_at':row['observed_at'],
                          'company_observed_at':registered[cid]['observed_at'],'valid_from':row.get('valid_from'),
                          'valid_to':row.get('valid_to'),'matched_name':row[field],'registry_release':release['release_id'],
                          'reference':release['files'][t]['location']})
    return idx

def company_match(mention,at,index):
    if not at or mention['entity_type']!='organization' or mention['entity_subtype'] not in ('company',None):return None
    entries={}
    for e in index.get(company_key(mention['surface_text']),[]):
        if max(as_time(e['observed_at']),as_time(e['company_observed_at']))>at:continue
        if (lo:=as_time(e['valid_from'])) and lo>at or (hi:=as_time(e['valid_to'])) and at>=hi:continue
        entries[e['company_uuid']]=e
    if len(entries)!=1:return None
    return next(iter(entries.values()))

def utc(x):
    return x.replace(tzinfo=timezone.utc).isoformat() if x is not None else None

def snapshot(names,db,lookup_status=None):
    normalized=sorted({' '.join(n.casefold().split()) for n in names if n.strip() and len(n)<=180})
    index=defaultdict(list)
    industry_available=True
    with db.tx() as c:
        c.execute('SET TRANSACTION READ ONLY')
        try:
            c.execute('SELECT assertion_id FROM entity_industry_assertions LIMIT 0')
        except MySQLError as e:
            if e.args[0] not in (1142,1146):raise
            industry_available=False
        for off in range(0,len(normalized),100):
            batch=normalized[off:off+100]
            marks=','.join(['%s']*len(batch))
            base="""SELECT e.entity_id,e.entity_type,n.name_original,n.evidence_uri AS identity_reference,
                    n.known_at AS identity_known_at,n.valid_from AS identity_valid_from,n.valid_to AS identity_valid_to"""
            names_join=" FROM entity_names n JOIN entities e USING(entity_id)"
            conditions=f""" WHERE n.name_normalized IN ({marks}) AND n.review_status='verified'
                AND e.lifecycle_status='active' AND n.evidence_uri IS NOT NULL"""
            try:
                c.execute(base+""", i.assertion_id AS isic_assertion_id,i.isic_code,i.isic_revision,i.basis AS isic_basis,
                    i.review_status AS isic_status,i.evidence_uri AS isic_reference,i.known_at,i.valid_from,i.valid_to"""
                    +names_join+""" LEFT JOIN entity_industry_assertions i ON i.entity_id=e.entity_id AND i.is_primary=1
                      AND i.review_status='verified' AND i.basis='self_reported' AND i.isic_revision=5"""+conditions,batch)
            except MySQLError as e:
                if e.args[0] not in (1142,1146):raise
                industry_available=False
                c.execute(base+names_join+conditions,batch)
            for r in c.fetchall():
                # SQL collation is not evidence of an exact identity match.
                if ' '.join(r['name_original'].casefold().split()) not in batch: continue
                r['entity_uuid']=str(UUID(bytes=r.pop('entity_id')))
                r['entity_type']=ENTITY_TYPE.get(r['entity_type'],r['entity_type'])
                r['verification']='verified'
                for k in ('known_at','valid_from','valid_to','identity_known_at','identity_valid_from','identity_valid_to'):
                    r[k]=utc(r.get(k))
                if r.get('isic_code'):
                    try:r['isic_section']=native_industry_pair(r['isic_code'])[0].removeprefix('isic_')
                    except ValueError:pass
                index[artifact_key(r['name_original'])].append(r)
    if lookup_status is not None:
        lookup_status.update(industry_assertion_table='metadata_engine.entity_industry_assertions',
                             industry_lookup_available=industry_available,
                             verified_self_reported_assertions_matched=len({r['isic_assertion_id'] for rows in index.values()
                               for r in rows if r.get('isic_assertion_id')}))
    return dict(index)

def available_times(payloads,orig):
    result={}
    for hfile in payloads:
        h=json.loads(hfile.read_text())
        for b in h.get('frozen',{}).get('batches',[]):
            from semiotic_sandbox import encoded,sha
            if sha(encoded(b['observations']))!=b['observations_sha256']:
                raise ValueError('unverified_time_handoff')
            for rec in b['observations']:
                oid=rec['observation_id']
                if oid not in orig:continue
                body=orig[oid]['artifact_sha256']
                if not any(x.get('sha256','').removeprefix('sha256:')==body for x in rec.get('raw_artifacts',[])):
                    continue
                date=next((rec.get(k) for k in ('available_at','source_published_at','labelled_at','ingested_at')
                           if as_time(rec.get(k))),None)
                if date and (oid not in result or as_time(date)<as_time(result[oid])):result[oid]=date
    return result

def hydrate(article,rows,registry,bindings,companies=None):
    at=as_time(article.get('available_at'))
    # No later name can retrospectively become an eligible identity on an
    # older article. An undated registry observation stays unlinked.
    index={}
    if at:
        for k,group in registry.items():
            index[k]=[r for r in group if ((known:=as_time(r['identity_known_at'])) and known<=at
                      and ((start:=as_time(r['identity_valid_from'])) is None or start<=at)
                      and ((end:=as_time(r['identity_valid_to'])) is None or at<end))]
    for variant in rows['rounds'].values():
        for m in variant['entity_mentions']:
            m['registry']=registry_link(m,index)
            m['company_registry']=company_match(m,at,companies or {})
        if variant['isic']['primary']['assignment_path']!='document_text':
            variant['isic']['primary']=fallback(article,variant['activities'],variant['entity_mentions'],index,bindings)
    verify_trade_label(article,rows['rounds']['3'])
    rows['registry_lookup']={'observation_available_at':article.get('available_at'),'point_in_time_checked':bool(at)}
    return rows

def main():
    p=ArgumentParser(description=__doc__)
    for k in ('corpus','input','bindings','snapshot','output'):p.add_argument(k,type=Path)
    p.add_argument('--handoff',type=Path,action='append',default=[])
    p.add_argument('--company-universe',type=Path)
    a=p.parse_args()
    orig={r['observation_id']:r for r in read(a.corpus)}
    rows=read(a.input)
    if len(rows)!=len(orig) or {r['observation_id']:r['artifact_sha256'] for r in rows} != {
            key:r['artifact_sha256'] for key,r in orig.items()}:
        raise ValueError('different_or_incomplete_model_capture')
    names={m['surface_text'] for r in rows for v in r['rounds'].values() for m in v['entity_mentions']}
    times=available_times(a.handoff,orig)
    db=Database(json.loads((ROOT/'config/metadata-engine.json').read_text()))
    lookup_status={}
    reg=snapshot(names,db,lookup_status)
    company_index=checked_company_index(a.company_universe) if a.company_universe else {}
    a.snapshot.write_text(json.dumps(reg,ensure_ascii=False,indent=2)+'\n')
    bindings=json.loads(a.bindings.read_text())
    with a.output.open('w',encoding='utf-8') as f:
        for r in rows:
            o={**orig[r['observation_id']],'available_at':times.get(r['observation_id'])}
            linked=hydrate(o,r,reg,bindings,company_index)
            linked['registry_lookup'].update(lookup_status)
            print(json.dumps(linked,ensure_ascii=False),file=f)
    print(json.dumps({'unique_names_requested':len(names),'names_with_verified_registry_evidence':len(reg),
            'article_timestamps_in_verified_handoffs':len(times),'snapshot_sha256':sha256(a.snapshot.read_bytes()).hexdigest(),
            **lookup_status}))

if __name__=='__main__':main()
