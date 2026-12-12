"""Bounded control-plane inventory of published job references. No source data processed here."""
import csv,json,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from metadata_engine.runtime_db import Database
R=Path(__file__).resolve().parent
C=R/'sandbox/semiotic/profile-sample-50-2026-12-05/selection-plan.csv'
def main():
    dest=Path(sys.argv[1]);dest.mkdir(parents=True,exist_ok=True)
    allow=set(json.loads((R/'nonnews_expanded_sources.json').read_text()))|{'032','033','034','073'}
    entries=list({x['key']:x for x in csv.DictReader(C.open(encoding='utf-8-sig')) if x['id'] in allow and x['profile']!='1'}.values())
    cfg=json.loads((R/'config/metadata-engine.json').read_text())
    def f(e):
        with Database(cfg).tx() as c:
            c.execute('START TRANSACTION READ ONLY')
            c.execute("""SELECT j.job_id,j.output_rows,j.output_uri,j.finished_at,r.s3_uri AS receipt_uri,r.manifest_sha256
                FROM (SELECT job_id,output_rows,output_uri,finished_at FROM engine_jobs FORCE INDEX(source_publication_order)
                      WHERE source_key=%s AND state='accepted' AND output_rows>0 AND output_uri IS NOT NULL ORDER BY finished_at DESC,job_id DESC LIMIT 140) j
                JOIN publication_releases r ON r.release_id=UNHEX(SUBSTRING(j.job_id,1,32))
                WHERE r.status='published' AND r.release_kind='labelled'""",(e['key'],))
            return [dict(x,finished_at=x['finished_at'].isoformat()+'Z',source=e['key'],catalog=e['id']) for x in c.fetchall()]
    with ThreadPoolExecutor(max_workers=3) as p:
        jobs=[x for l in p.map(f,entries) for x in l]
    (dest/'committed-job-inventory.json').write_text(json.dumps({'source_entries':entries,'jobs':jobs},sort_keys=True)+'\n')
    print(json.dumps({'sources_queried':len(entries),'sources_with_published_jobs':len({r['source'] for r in jobs}),
         'committed_job_receipts':len(jobs),'upstream_rows_in_receipts':sum(x['output_rows'] for x in jobs),
         'note':'Not an accepted-original count.'}),flush=True)
if __name__=='__main__':main()
