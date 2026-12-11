"""Control-plane metadata only. No Parquet or source artifact is parsed here."""
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from metadata_engine.runtime_db import Database

ROOT=Path(__file__).resolve().parent
SOURCES=('fda_dd_compliance_actions','fda_dd_import_refusals','fda_dd_inspections_citations',
         'wto_eping_sps_tbt_notifications','sec_edgar','sam_gov_opportunities','usa_spending')
def main():
    cfg=json.loads((ROOT/'config/metadata-engine.json').read_text())
    def gather(source):
        db=Database(cfg)
        cap=230 if source in SOURCES[:4] else 25
        rows=[]
        with db.tx() as c:
            c.execute('START TRANSACTION READ ONLY')
            c.execute("""SELECT j.job_id,j.output_rows,j.output_uri,r.s3_uri AS receipt_uri,r.manifest_sha256
              FROM (SELECT job_id,output_rows,output_uri FROM engine_jobs FORCE INDEX(source_publication_order)
                    WHERE source_key=%s AND state='accepted' AND output_rows>0
                    ORDER BY finished_at DESC,job_id DESC LIMIT %s) j
              JOIN publication_releases r ON r.release_id=UNHEX(SUBSTRING(j.job_id,1,32))
              WHERE r.status='published' AND r.release_kind='labelled'""",(source,cap))
            rows=[{'source':source,**x} for x in c.fetchall()]
        if len(rows)<25 and source in SOURCES[:4]:
            with db.tx() as c:
                c.execute('START TRANSACTION READ ONLY')
                c.execute("""SELECT j.job_id,j.output_rows,j.output_uri,r.s3_uri AS receipt_uri,r.manifest_sha256
                    FROM (SELECT job_id,output_rows,output_uri FROM engine_jobs FORCE INDEX(source_publication_order)
                      WHERE source_key=%s AND state='accepted' AND output_rows>0
                      ORDER BY finished_at,job_id LIMIT %s) j
                    JOIN publication_releases r ON r.release_id=UNHEX(SUBSTRING(j.job_id,1,32))
                    WHERE r.status='published' AND r.release_kind='labelled'""",(source,800))
                old=[{'source':source,**x} for x in c.fetchall()]
            rows=list({x['job_id']:x for x in rows+old}.values())[:230]
        print(source,len(rows),flush=True)
        return rows
    with ThreadPoolExecutor(max_workers=4) as pool:rows=[x for rr in pool.map(gather,SOURCES) for x in rr]
    p=ROOT/'sandbox/semiotic/non-news-entity-depth-2026-12-10/job-refs.json'
    tmp=p.with_suffix('.part');tmp.write_text(json.dumps(rows));tmp.replace(p)
if __name__=='__main__':main()
