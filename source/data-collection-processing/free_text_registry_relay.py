"""Relay only RDS SELECT results for m7i requests. No linking or benchmark scoring here."""
from collections import defaultdict
from datetime import timezone
import hashlib,json,re
from pathlib import Path
from uuid import UUID
from free_text_entity_controller import OUT,ROOT,DEST,upload,worker_connection
from metadata_engine.runtime_db import Database

TYPE_DB={'location':'place','security':'financial_instrument','publication':'information_resource',
         'trial':'study','vessel':'physical_asset','patent':'intellectual_property','grant':'project'}
def build(req):
    names=defaultdict(list);ids=defaultdict(list)
    assert len(req['names'])<=1500 and len(req['ids'])<=40
    wanted={tuple(i) for i in req['ids']}
    aliases={'CIK':('CIK',),'UEI':('UEI','US_UEI','SAM_UEI'),'LEI':('LEI',)}
    for kind,value in wanted:
        assert (kind in aliases and re.fullmatch({'CIK':'[0-9]{10}','UEI':'[A-Z0-9]{12}','LEI':'[A-Z0-9]{20}'}[kind],value))
    conf=json.loads((ROOT/'config/metadata-engine.json').read_text())
    with Database(conf).tx() as c:
        c.execute('START TRANSACTION READ ONLY')
        def query(table,value,condition,items):
            index={'entity_names':'entity_names_lookup','entity_identifiers':'entity_identifiers_lookup'}[table]
            c.execute(f'''SELECT e.entity_id,e.entity_type,e.lifecycle_status,e.created_at,t.review_status,
              t.evidence_uri,t.known_at,t.valid_from,t.valid_to,{value}
              FROM {table} t FORCE INDEX ({index}) STRAIGHT_JOIN entities e ON t.entity_id=e.entity_id
              WHERE {condition} AND t.review_status<>'rejected' LIMIT 12001''',items)
            rows=c.fetchall()
            if len(rows)>12000:raise ValueError('too many registry results')
            for r in rows:
                r['entity_uuid']=str(UUID(bytes=r.pop('entity_id')))
                r['entity_type']=TYPE_DB.get(r['entity_type'],r['entity_type'])
                for k in ('created_at','known_at','valid_from','valid_to'):
                    if r[k]:r[k]=r[k].replace(tzinfo=timezone.utc).isoformat()
            return rows
        # Reject case-fold mismatches introduced by SQL collation.
        for j in range(0,len(req['names']),100):
            batch=req['names'][j:j+100]
            assert all(isinstance(x,str) and 2<=len(x)<=180 for x in batch)
            for r in query('entity_names','t.name_original,t.name_kind',
                           't.name_normalized IN ('+','.join('%s' for _ in batch)+')',batch):
                k=' '.join(r['name_original'].casefold().split())
                if k in batch:names[k].append(r)
        for kind in sorted({k for k,v in wanted}):
            values={v for k,v in wanted if k==kind}
            if kind=='CIK':values.update(str(int(v)) for v in list(values))
            kinds=aliases[kind]
            args=list(kinds)+sorted(values)
            for r in query('entity_identifiers','t.namespace,t.identifier_value',
                           't.namespace IN ('+','.join('%s' for _ in kinds)+') AND t.identifier_value IN ('+
                           ','.join('%s' for _ in values)+')',args):
                v=r['identifier_value']
                if kind=='CIK' and v.isdigit():v=v.zfill(10)
                if (kind,v) in wanted:ids[kind+'|'+v].append(r)
    return {'names':dict(names),'ids':dict(ids)}
def main():
    req=json.loads((OUT/'registry-requests.json').read_text())
    snap=build(req)
    h=hashlib.sha256(json.dumps([req],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    p=OUT/'read-only-registry-snapshot.json'
    with open(p,'w',opener=lambda path,flags:__import__('os').open(path,flags,0o600)) as f:
        json.dump({'requests_sha256':h,'snapshot':snap},f,ensure_ascii=False)
    try:
        with worker_connection() as s:upload(s,p)
    finally:p.unlink()
    print(json.dumps({'read_only_rds':True,'requested_names':len(req['names']),'names_with_rows':len(snap['names']),
                      'requested_external_ids':len(req['ids']),'external_ids_with_rows':len(snap['ids'])}))
if __name__=='__main__':main()
