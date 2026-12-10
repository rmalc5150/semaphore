"""Supplement the sandbox entity test and exercise exact linking without mutating RDS."""
import argparse
from collections import Counter,defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import UUID

from complete_news_central_registry import as_time, available_times, checked_company_index, company_match, snapshot
from metadata_engine.runtime_db import Database
from news_agent_paragraph import artifact_key, grouped_paragraphs
from news_central_activity import registry_link
from news_independent_fields import entity_offset, html_boundary, ref
from news_isic_benchmark import read
from semiotic_sandbox import encoded,sha

ROOT=Path(__file__).resolve().parent

def inventory_names(documents,handoffs):
    native=defaultdict(list)
    for path in handoffs:
        data=json.loads(path.read_text())
        for batch in data.get('frozen',{}).get('batches',[]):
            if sha(encoded(batch['observations']))!=batch['observations_sha256']:
                raise ValueError('handoff_not_verified')
            for row in batch['observations']:
                doc=documents.get(row['observation_id'])
                if not doc:continue
                if not any(x.get('sha256','').removeprefix('sha256:')==doc['artifact_sha256'] for x in row.get('raw_artifacts',[])):
                    continue
                payload=row.get('payload',{})
                # Native matched company names are mention hints, not identities.
                for name in payload.get('company_names',[]):
                    if isinstance(name,str) and 2<=len(name)<=100:native[ref(doc)].append((name,'organization','source_native_company_name'))
                for field,typ in [('author','person'),('byline','person'),('publisher_name','organization')]:
                    name=payload.get(field)
                    if isinstance(name,str) and 3<=len(name.strip())<=90:native[ref(doc)].append((name.strip(),typ,'source_native_'+field))
    return native

def supplements(a,at,index,native):
    p,_=grouped_paragraphs(a)
    choices=list(native)
    for entries in index.values():
        display=entries[0]['matched_name']
        if company_match({'surface_text':display,'entity_type':'organization','entity_subtype':'company'},at,index):
            choices.append((display,'organization','verified_company_alias'))
    out={}
    for name,typ,origin in choices:
        for k,body in p.items():
            text=body['text']
            for hit in re.finditer(re.escape(name),text,re.I):
                if not html_boundary(text,hit.start(),hit.end()):continue
                row=entity_offset(p,k,hit.start(),hit.end(),typ,1,origin)
                key=(row['paragraph'],row['start'],row['end'],typ)
                out[key]=row
    return sorted(out.values(),key=lambda m:(m['paragraph'],m['start']-m['end'],m['start']))

def real_links(docs,panel,index,reg,times):
    result=[]
    for doc in docs.values():
        k=ref(doc);at=as_time(times.get(doc['observation_id']))
        for m in panel[k]['mentions']:
            if m['type'] not in ('organization','person','product','place','facility','study'):continue
            rr={'surface_text':m['text'],'entity_type':m['type'],'entity_subtype':None}
            allowed={}
            for name,rows in reg.items():
                for r in rows:
                    known=as_time(r.get('identity_known_at'))
                    lo=as_time(r.get('identity_valid_from'));hi=as_time(r.get('identity_valid_to'))
                    if at and known and known<=at and (lo is None or lo<=at) and (hi is None or at<hi):
                        allowed.setdefault(name,[]).append(r)
            db=registry_link(rr,allowed)
            co=company_match(rr,at,index)
            if db['entity_uuid'] or co:
                result.append({'id':k,'p':m['p'],'name':m['text'],'type':m['type'],'rds':db,'company':co})
    return result

def fixture(index):
    when=as_time('2026-12-08T00:00:00+00:00')
    early=as_time('2019-01-01T00:00:00+00:00')
    cases=[]
    def add(name,typ,time,expected,reason):
        row={'surface_text':name,'entity_type':typ,'entity_subtype':None}
        actual=company_match(row,time,index)
        cases.append({'name':name,'type':typ,'expected':expected,'actual':actual['company_uuid'] if actual else None,'reason':reason})
    from complete_news_central_registry import company_key
    positives=('MODERNA, INC.','BioNTech SE','ASML Holding N.V.','HUTCHMED (CHINA) LIMITED',
               'SAMSUNG DISPLAY Co., Ltd.','LG Energy Solution, Ltd.')
    for name in positives:
        allowed=index[company_key(name)]
        assert len({r['company_uuid'] for r in allowed})==1
        uid=allowed[0]['company_uuid']
        add(name,'organization',when,uid,'exact verified name or alias in committed release')
    for name,typ,time,why in [
        ('MODERNA, INC.','product',when,'company-versus-product type collision'),
        ('ASML Holding N.V.','organization',early,'future registry name must not link'),
        ('HUTCHMED (CHINA) LIMITED subsidiaries','organization',when,'corporate group mention not the legal entity'),
        ('Samsung Display Research Unit','organization',when,'subsidiary-like name not canonical alias'),
        ('BioNTech vaccine','product',when,'product of a verified parent is not the parent'),
        ('BMS-986495','product',when,'named drug code is not a corporate identifier')]:
        add(name,typ,time,None,why)
    r={'surface_text':'Casey Lee','entity_type':'person','entity_subtype':None}
    synthetic=[
        {'verification':'verified','entity_type':'person','identity_reference':'test fixture only','entity_uuid':str(UUID(int=1))},
        {'verification':'verified','entity_type':'person','identity_reference':'test fixture only','entity_uuid':str(UUID(int=2))}]
    for keys,expected,reason in [(synthetic,None,'synthetic namesake collision, no link'),
        (synthetic[:1],str(UUID(int=1)),'synthetic unambiguous person, link')]:
        guess=registry_link(r,{artifact_key(r['surface_text']):keys})
        cases.append({'name':r['surface_text'],'type':'person','expected':expected,'actual':guess['entity_uuid'],'reason':reason})
    correct=sum(bool(x['actual']) and x['expected']==x['actual'] for x in cases)
    attempted=sum(bool(x['actual']) for x in cases)
    need=sum(bool(x['expected']) for x in cases)
    negative=sum(not x['expected'] for x in cases)
    return {'cases':cases,'metrics':{'provided_mentions':len(cases),'positive':need,'negative':negative,
              'attempted':attempted,'correct_links':correct,'precision':correct/attempted if attempted else None,
              'overall_link_coverage':attempted/len(cases),'positive_recall':correct/need,
              'correct_negative':sum(not x['actual'] and not x['expected'] for x in cases)}}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('out',type=Path);p.add_argument('company',type=Path)
    p.add_argument('--handoff',type=Path,action='append',default=[])
    a=p.parse_args()
    docs={d['observation_id']:d for d in read(a.out/'entity-panel.jsonl')}
    panel=json.loads((a.out/'entity-reference.json').read_text())
    native=inventory_names(docs,a.handoff)
    time=available_times(a.handoff,docs)
    index=checked_company_index(a.company)
    additions={ref(d):supplements(d,as_time(time.get(k)),index,native.get(ref(d),[])) for k,d in docs.items()}
    all_names={m['text'] for group in panel.values() for m in group['mentions']}
    status={}
    db=Database(json.loads((ROOT/'config/metadata-engine.json').read_text()))
    reg=snapshot(all_names,db,status)
    links=real_links(docs,panel,index,reg,time)
    stats={'live':{
        **status,'real_articles':len(docs),'real_articles_with_available_at':len(time),
        'reviewed_mention_occurrences':sum(len(v['mentions']) for v in panel.values()),
        'linked_mentions':len(links),'matched_rds_names':len(reg),'links':links,
        'precision':'not estimable without independently adjudicated expected live IDs where coverage is absent'},
        'fixture':fixture(index),'supplements':dict(Counter(x['origin'] for v in additions.values() for x in v))}
    (a.out/'entity-supplements.json').write_text(json.dumps(additions,ensure_ascii=False,indent=2)+'\n')
    (a.out/'uuid-benchmark.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:v for k,v in stats['live'].items() if k!='links'},ensure_ascii=False))
    print(json.dumps(stats['fixture']['metrics']))
    print(json.dumps(stats['supplements']))
if __name__=='__main__':main()
