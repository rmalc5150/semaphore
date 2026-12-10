"""Controller-only read of committed metadata and publication receipts for non-news."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv,json
from pathlib import Path

from boto3 import client
from botocore.config import Config
from collect_metadata_profile_sample import fetch_source
from metadata_engine.runtime_db import Database
from semiotic_sandbox import encoded

ROOT=Path(__file__).resolve().parent
CATALOG_IDS=('005','007','042','043','062','048','045','058','151','006','100','066','067','040','074','147','D05','014')
SEED='non-news-calibration-1000-2026-12-10-v1'
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('out',type=Path)
    a=p.parse_args();a.out.mkdir(exist_ok=True)
    plan=ROOT/'sandbox/semiotic/profile-sample-50-2026-12-05/selection-plan.csv'
    entries={r['id']:r for r in csv.DictReader(plan.open(encoding='utf-8-sig')) if r['id'] in CATALOG_IDS}
    cfg=json.loads((ROOT/'config/metadata-engine.json').read_text())
    db=Database(cfg)
    opts=Config(connect_timeout=5,read_timeout=12,retries={'total_max_attempts':2},max_pool_connections=10)
    s3=db.session.client('s3',config=opts);glue=db.session.client('glue',config=opts)
    # Glue and S3 use shared clients after startup. Give each collection thread a
    # distinct Database session to avoid sharing a connection or boto session.
    def work(n):
        e=entries[n];path=a.out/(n+'.json')
        if path.exists():
            d=json.loads(path.read_bytes());return d['summary']
        n_target=210 if n in {'005','007','042','043','062'} else 105
        b,f,s=fetch_source(e,cfg,Database(cfg),glue,s3,None,SEED,n_target,True,candidate_limit=220,job_limit=180)
        temp=path.with_suffix('.part');temp.write_bytes(encoded({'seed':SEED,'summary':s,'frozen':{'batches':b,'files':f}})+b'\n')
        temp.replace(path);print(json.dumps(s,ensure_ascii=False),flush=True)
        return s
    with ThreadPoolExecutor(max_workers=6) as pool:
        totals=list(pool.map(work,[i for i in CATALOG_IDS if i in entries]))
    (a.out/'frame-receipts.json').write_text(json.dumps(totals,indent=2)+'\n')
if __name__=='__main__': main()
