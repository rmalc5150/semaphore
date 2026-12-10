"""Freeze a reproducible news development/holdout split before model output."""
import argparse,csv,json,re,unicodedata
from collections import Counter
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from metadata_multipass import web_key
from news_isic_benchmark import read

STORY_GROUPS=(
    'a5318909 a84c1234 c95a9fb3 62c20d5b 8c05dbcd 7cae174c',
    'b5acd0b5 80370205',
    'db45a9d9 506695e2 55e3084e',
    'c64df92d 9d3070b5',
    'cdbcf433 0d5362d8',
)
STORY_KEY={prefix:f'reviewed-story-{i}' for i,s in enumerate(STORY_GROUPS) for prefix in s.split()}
EXCLUDED={'02ce3eaf':'rolling tracker rather than a single bounded story',
          'aff6a4cd':'extracted text does not include the eight companies promised in the headline'}


def fp(r):
    title=re.split(r' _ | - ',r['title'])[0]
    def norm(s):
        return re.sub(r'\W+','',unicodedata.normalize('NFKC',s).casefold())
    text=norm(' '.join(p['text'] for p in r['paragraphs']))
    return web_key(r['url']), r['artifact_sha256'], norm(title), {text[i:i+7] for i in range(len(text)-6)},STORY_KEY.get(r['observation_id'][4:12])


def overlaps(a,b):
    if a[4] is not None and a[4]==b[4]:
        return True
    if a[0]==b[0] or a[1]==b[1] or (a[2] and a[2]==b[2]):
        return True
    if len(a[2])>24 and len(b[2])>24 and SequenceMatcher(None,a[2],b[2]).ratio()>=.88:
        return True
    return min(len(a[3]),len(b[3]))>=100 and len(a[3]&b[3])/min(len(a[3]),len(b[3]))>=.50


def language(r):
    t=''.join(p['text'] for p in r['paragraphs'])
    return 'zh' if sum('\u3400'<=c<='\u9fff' for c in t)>max(60,len(t)*.18) else 'en'


def choose(rows, seed, n, excluded=()):
    picked=[]
    hosts=Counter()
    ordered=sorted(rows,key=lambda r:sha256(f"{seed}|{r['observation_id']}".encode()).digest())
    seen=list(excluded)
    for cap in (4,6,9,15,60):
        for r in ordered:
            h=urlsplit(r['url']).netloc
            if hosts[h]>=cap:
                continue
            f=r['_fp']
            if any(overlaps(f,prior) for prior in seen):
                continue
            hosts[h]+=1
            picked.append(r)
            seen.append(f)
            if len(picked)==n:
                return picked
    return picked


def main():
    p=argparse.ArgumentParser()
    p.add_argument('output',type=Path)
    p.add_argument('--additional-pool',type=Path,action='append',default=[])
    p.add_argument('--seed',default='news-agents-paragraphs-2026-12-08-v1')
    a=p.parse_args()
    root=Path('sandbox/semiotic')
    last=root/'news-calibration-2026-12-07'
    known={}
    old_refs={}
    for name in ('canary','development-extension','holdout'):
        known.update({r['observation_id']:r for r in read(last/(name+'.jsonl'))})
        with (last/(name+'-review.tsv')).open(newline='') as f:
            old_refs.update({r['id']:r for r in csv.DictReader(f,delimiter='\t')})
    prior={**known}
    for path in root.glob('news-*/**/verified-article-review.jsonl'):
        if path.is_relative_to(a.output):
            continue
        prior.update({r['observation_id']:r for r in read(path) if r['admission']=='admitted'})
    pool={}
    for path in [*last.glob('*-pool/articles-*.jsonl'),*a.additional_pool]:
        pool.update({r['observation_id']:r for r in read(path) if r['admission']=='admitted'})
    for r in [*pool.values(),*known.values()]:
        r['_fp']=fp(r)
    # The new holdout excludes anything already scored in a prior news benchmark,
    # as well as exact and near-duplicate articles in either split.
    archived=[fp(r) for r in prior.values()]
    fresh=[r for k,r in pool.items() if k not in prior and k[4:12] not in EXCLUDED]
    holdout=choose(fresh,a.seed+'|holdout',20,archived)
    fresh_dev=choose(fresh,a.seed+'|extra-development',12,[*archived,*(r['_fp'] for r in holdout)])
    dev=choose(known.values(),a.seed+'|prior-development',50-len(fresh_dev),[r['_fp'] for r in holdout+fresh_dev])+fresh_dev
    if len(dev)<50:
        # Other already reviewed originals may be reused only in development.
        for k,r in prior.items():
            if '_fp' not in r:r['_fp']=fp(r)
        dev.extend(choose(prior.values(),a.seed+'|extra-prior',50-len(dev),[r['_fp'] for r in holdout+dev]))
    if len(holdout)<20 or len(dev)<50:
        raise SystemExit(f'insufficient distinct verified originals: {len(dev)} development and {len(holdout)} new holdout')
    a.output.mkdir(parents=True,exist_ok=True)
    paths=[]
    mf={'seed':a.seed,'prior_reviewed_originals_excluded_from_holdout':len(prior),
        'manually_grouped_story_ids':STORY_GROUPS,'excluded_articles':EXCLUDED,'cohorts':{}}
    for name, group in [('development',dev),('holdout',holdout)]:
        path=a.output/(name+'.jsonl')
        with path.open('x',encoding='utf8') as f:
            for r in group:
                print(json.dumps({k:v for k,v in r.items() if k!='_fp'},ensure_ascii=False),file=f)
        paths.append(path)
        mf['cohorts'][name]=[dict(id=r['observation_id'],artifact_sha256=r['artifact_sha256'],
            source=r['source_key'], publisher=urlsplit(r['url']).netloc,language=language(r),
            previously_reviewed=r['observation_id'] in prior) for r in group]
        print(name,len(group),Counter(language(r) for r in group),Counter(urlsplit(r['url']).netloc for r in group))
    path=a.output/'prior-development-reference.tsv'
    with path.open('x',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(next(iter(old_refs.values()))),delimiter='\t')
        w.writeheader()
        w.writerows(old_refs[r['observation_id'][4:12]] for r in dev if r['observation_id'][4:12] in old_refs)
    (a.output/'split-manifest.json').write_text(json.dumps(mf,ensure_ascii=False,indent=2)+'\n')
    (a.output/'corpus.sha256').write_text(''.join(f'{sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in paths))


if __name__=='__main__':
    main()
