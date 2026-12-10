"""Freeze unused, exact-reference news originals without seeing model predictions."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from metadata_multipass import publisher_candidates, web_key
from news_isic_benchmark import read
from semiotic_sandbox import encoded, sha


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('archive_sample',type=Path)
    p.add_argument('prior_corpus',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--per-source',type=int,default=8)
    a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False)
    prior=read(a.prior_corpus)
    used_ids={r['observation_id'] for r in prior}
    used_urls={web_key(r.get('url')) for r in prior}
    used_shas={r.get('artifact_sha256') for r in prior}
    seed='news-isic-fresh-archives-2026-12-07-v1'
    manifest=[]
    for sid in ('011','013'):
        doc=json.loads((a.archive_sample/'handoffs'/f'{sid}.json').read_text())
        eligible=[]
        for batch in doc['frozen']['batches']:
            if sha(encoded(batch['observations']))!=batch['observations_sha256']:
                raise ValueError('previous_handoff_checksum_mismatch')
            for row in batch['observations']:
                oid=row['observation_id']
                url=web_key(row.get('original_url'))
                refs=publisher_candidates(row)
                if oid in used_ids or url in used_urls or len(refs)!=1:
                    continue
                ref,=refs
                if ref['sha256'] not in used_shas:
                    eligible.append((url[0],sha256(f'{seed}|{sid}|{oid}'.encode()).hexdigest(),url,row,ref))
        picked=set()
        hosts=Counter()
        eligible.sort(key=lambda x:x[1])
        for host_cap in (1,2,3,4):
            for host,_,url,row,ref in eligible:
                if len(picked)==a.per_source:
                    break
                oid=row['observation_id']
                if hosts[host]>=host_cap or oid in used_ids or url in used_urls or ref['sha256'] in used_shas:
                    continue
                used_ids.add(oid)
                used_urls.add(url)
                used_shas.add(ref['sha256'])
                hosts[host]+=1
                picked.add(oid)
                manifest.append(dict(id=oid,catalog_id=sid,host=host,url=row['original_url']))
        keep=[]
        expected_jobs=set()
        for batch in doc['frozen']['batches']:
            rows=[r for r in batch['observations'] if r['observation_id'] in picked]
            if rows:
                keep.append({**batch,'observations':rows,'observations_sha256':sha(encoded(rows))})
                expected_jobs.update(batch['jobs'])
        doc['frozen']['batches']=keep
        doc['frozen']['files']=[f for f in doc['frozen']['files'] if f['job_id'] in expected_jobs]
        doc['summary']['selected']=len(picked)
        print(sid,'unused selected',len(picked),'distinct publishers',len(hosts))
        (a.output/f'{sid}.json').write_text(json.dumps(doc,ensure_ascii=False)+'\n')
    (a.output/'sampling-manifest.json').write_text(json.dumps(dict(seed=seed, records=manifest),ensure_ascii=False,indent=2)+'\n')


if __name__=='__main__':
    main()
