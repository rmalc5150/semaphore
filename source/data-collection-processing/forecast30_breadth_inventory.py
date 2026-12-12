"""Catalogue-wide admission inventory. Only indexed RDS control-plane reads here."""
from concurrent.futures import ThreadPoolExecutor
import csv,hashlib,json,re,sys
from pathlib import Path
from collections import Counter,defaultdict
from metadata_engine.runtime_db import Database
ROOT=Path(__file__).resolve().parent
REG=ROOT.parent/'key.registry.json'
PLAN=ROOT/'sandbox/semiotic/profile-sample-50-2026-12-05/selection-plan.csv'
def main():
    dest=Path(sys.argv[1]); data=REG.read_bytes();reg=json.loads(data)
    catalogue=reg['sources_by_id'];paths=defaultdict(list)
    for cid,info in catalogue.items():paths[info['source_key']].append(cid)
    csvrows={r['id']:r for r in csv.DictReader(PLAN.open(encoding='utf-8-sig'))}
    cfg=json.loads((ROOT/'config/metadata-engine.json').read_bytes())
    env={}
    with Database(cfg).tx() as c:
        c.execute('START TRANSACTION READ ONLY')
        c.execute('SELECT source_key,state,contract_version FROM engine_sources')
        env={x['source_key']:x for x in c.fetchall()}
    def gather(key):
        if not key:return key,[]
        db=Database(cfg)
        def search(order,lim):
            with db.tx() as c:
                c.execute('START TRANSACTION READ ONLY')
                c.execute('''SELECT j.job_id,j.output_rows,j.output_uri,j.finished_at,r.s3_uri AS receipt_uri,r.manifest_sha256
                FROM (SELECT job_id,output_rows,output_uri,finished_at FROM engine_jobs FORCE INDEX(source_publication_order)
                      WHERE source_key=%s AND state='accepted' AND output_rows>0 AND output_uri IS NOT NULL
                      ORDER BY finished_at '''+order+',job_id '+order+''' LIMIT %s) j
                JOIN publication_releases r ON r.release_id=UNHEX(SUBSTRING(j.job_id,1,32))
                WHERE r.status='published' AND r.release_kind='labelled' ''',(key,lim))
                return c.fetchall()
        result=search('DESC',40)
        if not result:result=search('ASC',140)
        return key,[{**r,'finished_at':r['finished_at'].isoformat()+'Z','source':key} for r in result]
    with ThreadPoolExecutor(max_workers=5) as ex:
        alljobs=dict(ex.map(gather,sorted(paths)))
    entries=[];coverage=[];jobs=[]
    for source,cids in sorted(paths.items()):
        js=alljobs[source]; shared=len(cids)!=1
        for cid in sorted(cids):
            r=catalogue[cid]; profile=r.get('metadata_version',{}).get('target_profile_id');ph=re.fullmatch(r'ME-(\d+)@[^\s]+',profile or '')
            diag=r['athena_publication'];p=csvrows.get(cid,{})
            status=('shared_key_requires_dataset_and_route_binding' if shared else
                    'no_registered_metadata_profile' if not ph else
                    'pending_exact_original_sampling' if js else 'no_published_metadata_receipt_found')
            coverage.append({'catalog_id':cid,'source_key':source,'name':r['name'],'profile':profile or '',
              'configured_state':env.get(source,{}).get('state','not_registered'),
              'catalogue_reported_committed_rows':diag.get('committed_rows'),'catalogue_reported_grouped_metadata_rows':diag.get('grouped_metadata_rows'),
              'catalogue_artifact_inventory_rows':diag.get('artifact_inventory_rows'),'bounded_receipts':len(js),
              'upstream_rows_in_bounded_receipts':sum(x['output_rows'] for x in js),'status':status})
            if ph:
                entries.append({**p,'id':cid,'name':r['name'],'key':source,'profile':int(ph[1]),
                  'section':p.get('section') or 'K','document_route':profile,'shared_key':shared,
                  'registered_datasets':r.get('registered_datasets') or []})
            if status=='pending_exact_original_sampling':
                jobs.extend({**x,'catalog':cid} for x in js)
        if shared and js:
            jobs.extend({**x,'catalogs':sorted(cids),'catalog':sorted(cids)[0]} for x in js)
    rollup={'registry_sha256':hashlib.sha256(data).hexdigest(),'catalogue_rows':len(coverage),'distinct_source_keys':len(paths),
      'registered_rds_keys':sum(k in env for k in paths),'source_keys_with_discovered_receipts':sum(bool(x) for x in alljobs.values()),
      'status_by_catalogue_row':dict(Counter(x['status'] for x in coverage)),
      'candidate_only_rows':sum(j['output_rows'] for j in jobs),'candidate_jobs':len(jobs),
      'shared_routes':{k:v for k,v in paths.items() if len(v)!=1}}
    p=dest/'all-source-cohort-inventory.json';p.write_text(json.dumps({'source_entries':entries,'jobs':jobs,'coverage':coverage,'summary':rollup},sort_keys=True)+'\n')
    with (dest/'all-source-inventory.csv').open('w',encoding='utf-8-sig',newline='') as q:
        w=csv.DictWriter(q,fieldnames=list(coverage[0]));w.writeheader();w.writerows(sorted(coverage,key=lambda x:x['catalog_id']))
    (dest/'all-source-inventory-summary.json').write_text(json.dumps(rollup,indent=2)+'\n')
    print(json.dumps(rollup),flush=True)
if __name__=='__main__':main()
