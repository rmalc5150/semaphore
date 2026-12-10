"""Resolve uncertain EODHD issuer profiles using the existing quota and raw archive."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
from hashlib import sha256
import json
from pathlib import Path
from threading import Event
from urllib.parse import quote

from eodhd_company_rds_import import prep_row, mappings, taxonomy, name_key, lei, cik, isin, dump, digest
from eodhd_universe import EODHDClient, ROOT, StorageSettings, load_json, valid_symbol
from regulatory_collection import EvidenceClient, SourceIssue

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('run',type=Path)
    ap.add_argument('--limit',type=int)
    a=ap.parse_args()
    with gzip.open(a.run/'snapshot.jsonl.gz','rt',encoding='utf-8') as f:
        profiles={x['provider_symbol']:x for x in map(json.loads,f)}
    with gzip.open(a.run/'issuer-plan.jsonl.gz','rt',encoding='utf-8') as f:
        groups=list(map(json.loads,f))
    queue = [(g['anchor_symbol'],g['key']) for g in groups if not g['isic']]
    queue.extend((g['anchor_symbol'],g['key']) for g in groups if g['isic'] and g['isic']['method'] in {'vendor_label_low_specificity','profile_name_activity_candidate'})
    issues=json.loads((a.run/'worker-review.json').read_text())
    queue.extend((x['symbol'],'') for x in issues if x['kind']=='no_distinct_issuer_name')
    queue=list(dict.fromkeys(k for k,_ in queue if valid_symbol(k)))
    qconfig=load_json(ROOT/'config/eodhd-quota.json');config=load_json(ROOT/'config/eodhd-universe.json')
    client=EODHDClient.configured(config)
    quota=client.quota.status();cost=config['fundamentals_general_api_calls'];limit=min(
        (quota['ceiling']-quota['reserved_calls'])//cost,
        (qconfig['daily_group_caps']['profiles']-quota['groups'].get('profiles',0))//cost)
    if a.limit is not None:limit=min(limit,a.limit)
    path=a.run/'live-api-evidence.csv'
    receipt=a.run/'live-api-attempts.jsonl'
    seen=set()
    if receipt.is_file():
        with receipt.open() as f:
            seen={r['symbol'] for r in map(json.loads,f) if r['status'] not in {'quota_deferred','transient_source_error'}}
    queue=[k for k in queue if k not in seen]
    print(dump({'eligible':len(queue),'remaining_quota_requests':limit}),flush=True)
    dest=StorageSettings.load(ROOT/'config/collection-storage.s3.json').store()
    tax=taxonomy(ROOT/'config/semiotic-isic-rev5.csv');cross=mappings(ROOT/'config/eodhd-isic-rev5-crosswalk-v1.txt',tax)
    stop=Event()
    def fetch(symbol):
        if stop.is_set():return symbol,'quota_deferred',None
        old=profiles[symbol]
        try:
            result,raw,url=client.get('fundamentals/'+quote(symbol,safe=''),{'filter':'General'})
        except SourceIssue as exc:
            if exc.code=='eodhd_http_404':return symbol,'not_found',None
            if exc.code in {'eodhd_shared_quota_reached','eodhd_quota_refresh_required','eodhd_authentication_denied','eodhd_endpoint_access_denied'}:
                stop.set()
                return symbol,'quota_deferred',None
            return symbol,'transient_source_error',None
        g=result.get('General',result) if isinstance(result,dict) else None
        if not isinstance(g,dict) or g.get('Code')!=symbol.rsplit('.',1)[0] or not g.get('Name'):
            return symbol,'missing_or_inconsistent_profile',None
        identical = sha256(raw).hexdigest()==old['raw_sha256']
        if identical:return symbol,'same_raw_profile',None
        pairs=[(f(old[field]),f(g.get(native))) for f,field,native in [(lei,'lei','LEI'),(cik,'cik','CIK'),(isin,'isin','ISIN')]]
        if any(x and y and x!=y for x,y in pairs[:2]):
            return symbol,'identity_disagreement',None
        old_key=name_key(old.get('name'));new_key=name_key(g.get('Name'))
        same=any(x and x==y for x,y in pairs)
        if not same and old_key!=new_key and old_key!=name_key(symbol.rsplit('.',1)[0]):
            # A changed company name needs consistent durable identity, or human review.
            return symbol,'name_changed_without_identifier_corroboration',None
        props=dict(old)
        for out,src in [('provider_symbol','Code'),('name','Name'),('domicile','Address'),('industry','Industry'),('sector','Sector'),('gics_subindustry','GicSubIndustry'),('gics_industry','GicIndustry'),('description','Description'),('lei','LEI'),('cik','CIK'),('isin','ISIN')]:
            if out!='provider_symbol':props[out]=g.get(src)
        previous=prep_row(dict(old),cross,tax)
        proposed=prep_row(props,cross,tax)
        new_identity=previous['name_is_symbol'] and not proposed['name_is_symbol']
        richer=not bool(previous['description']) and bool(proposed['description'])
        mapped=bool(proposed['classification']) and not bool(previous['classification'])
        new_issuer_anchor=any(not a and b for a,b in pairs[:2])
        if not (new_identity or richer or mapped or new_issuer_anchor):
            return symbol,'no_material_improvement',None
        evidence=EvidenceClient(dest,'eodhd');evidence.save(raw,url)
        e=evidence.evidence[0]
        observation='obs_'+digest({'dataset':'eodhd_company_profile_direct_capture','symbol':symbol,'evidence':e})
        return symbol,'improved_and_archived',{'sym':symbol,'observation_id':observation,
            'ingested_at':e['retrieved_at'],'source_url':url,'general_json':dump(g),
            'source_evidence_json':dump([e]),'raw_s3_uri':'','raw_sha256':e['sha256']}
    counts=Counter()
    with receipt.open('a',encoding='utf-8',buffering=1) as history,path.open('a',encoding='utf-8',newline='',buffering=1) as f, ThreadPoolExecutor(max_workers=8) as workers:
        fields=('sym','observation_id','ingested_at','source_url','general_json','source_evidence_json','raw_s3_uri','raw_sha256')
        out=csv.DictWriter(f,fieldnames=fields)
        if f.tell()==0:out.writeheader()
        for offset in range(0,min(limit,len(queue)),64):
            if stop.is_set():break
            for symbol,status,row in workers.map(fetch,queue[offset:min(offset+64,limit)]):
                if row:out.writerow(row)
                print(dump({'symbol':symbol,'status':status,'observation_id':row['observation_id'] if row else None}),file=history)
                counts[status]+=1
            if offset%256==0:print(dump({'api_lookup':sum(counts.values()),'counts':counts}),flush=True)
    total=Counter(item['status'] for item in map(json.loads,receipt.read_text().splitlines()))
    result={'eligible':len(queue),'attempt_results':total,'quota_stopped':stop.is_set()}
    (a.run/'live-api-summary.json').write_text(dump(result)+'\n')
    print(dump(result),flush=True)

if __name__=='__main__':main()
