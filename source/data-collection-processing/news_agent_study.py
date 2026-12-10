"""Capture frozen inference once, then score agent and ISIC variants independently."""
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import monotonic

from news_agent_paragraph import (ALIAS,VERSION,agent_tone_priors,agents_from_parser,evaluate_agents,grouped_paragraphs,
    llm_candidates,paragraph_scores,sector_vote,tone_priors)
from news_isic_benchmark import read,taxonomy

ROOT=Path(__file__).resolve().parent
QWEN_SHA='0af96165ea615bea39a04118d63f0b6d35908aea850ee4a51aa6151d851b8b35'
ASSETS='/home/ec2-user/semiotic-run/hybrid/assets'


def tag(row):
    return {k:row[k] for k in ('observation_id','artifact_sha256')}


def write_rows(stream,rows):
    for row in rows:
        print(json.dumps(row,ensure_ascii=False),file=stream,flush=True)


def capture(a):
    import sys
    from semiotic_specialists import Language,SectorRanker
    import torch

    torch.set_num_threads(a.threads)
    torch.set_num_interop_threads(1)
    ling=Language(a.assets)
    ranker=SectorRanker(a.assets)
    cats,_,digest=taxonomy()
    for article in read(a.corpus):
        if article['admission']!='admitted':
            raise ValueError('unverified_original')
        start=monotonic()
        passages,groups=grouped_paragraphs(article)
        txt=' '.join(v['text'] for v in passages.values())
        lang,prob=ling.language_score(txt[:10000])
        if not lang:
            lang='und'
        subjects=agents_from_parser(passages,lang,ling)
        preliminary=tone_priors(article,passages,[g[0]['passage_id'] for g in subjects[:3]],ranker)
        write_rows(sys.stdout,[{**tag(article),'method':VERSION,'taxonomy_sha256':digest,
                   'ranker':ranker.version,'language':lang,'language_weight':prob,
                   'subjects':subjects,'paragraphs':paragraph_scores(groups,ranker,cats),
                   'tone_priors':preliminary,'elapsed_seconds':round(monotonic()-start,3)}])


def enrich(a):
    import sys
    from semiotic_specialists import Language,SectorRanker
    import torch

    torch.set_num_threads(1)
    ling=Language(a.assets)
    ranker=SectorRanker(a.assets)
    # Run the E5 tone checks in the consuming thread to avoid racing model
    # initialization or oversubscribing the worker during the LLM calls.
    features={r['observation_id']:r for r in read(a.features)}
    def run(article):
        start=monotonic()
        current=features[article['observation_id']]
        p,_=grouped_paragraphs(article)
        llm=llm_candidates(article,p,current['subjects'],a.port)
        return article,current,p,llm,start
    def finish(job):
        article,current,passages,llm,start=job
        cache=dict(current['tone_priors'])
        tone_priors(article,passages,[x.get('tone_passage_id') for x in llm['agents']],ranker,cache)
        for x in llm['agents']:
            t=x.get('thesis','')
            x['english_confidence']=ling.language_score(t) if t else (None,0)
        return {**tag(article),'model_candidates':llm,'tone_priors':cache,
                'agent_tone_priors':agent_tone_priors(passages,llm['agents'],ranker),'qwen_sha256':QWEN_SHA,
                'elapsed_seconds':round(monotonic()-start,3)}
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        jobs=[pool.submit(run,r) for r in read(a.corpus)]
        write_rows(sys.stdout,(finish(job.result()) for job in as_completed(jobs)))


def retone(a):
    from semiotic_specialists import SectorRanker
    import torch
    torch.set_num_threads(1)
    ranker=SectorRanker(a.assets)
    articles={x['observation_id']:x for x in read(a.corpus)}
    with a.output.open('w',encoding='utf8') as f:
        for r in read(a.candidates):
            article=articles[r['observation_id']]
            if tag(article)!=tag(r):raise ValueError('tone_anchor_provenance_mismatch')
            p,_=grouped_paragraphs(article)
            write_rows(f,[{**r,'agent_tone_priors':agent_tone_priors(p,r['model_candidates']['agents'],ranker)}])


def score(a):
    cfg=json.loads(a.config.read_text())
    features={r['observation_id']:r for r in read(a.features)}
    candidate={r['observation_id']:r for r in read(a.candidates)} if a.candidates else {}
    outputs=[]
    for article in read(a.corpus):
        oid=article['observation_id']
        raw=features[oid]
        if tag(article)!=tag(raw) or oid in candidate and tag(article)!=tag(candidate[oid]):
            raise ValueError('feature_provenance_mismatch')
        if a.track=='isic':
            result=sector_vote(raw['paragraphs'],cfg)
        else:
            model=candidate.get(oid,{}) if cfg.get('agent_mode')=='llm' else {}
            if cfg.get('agent_mode')=='llm' and not model:
                raise ValueError('llm_observations_required_for_agent_variant')
            full={**raw,**model}
            scoremap={x['thesis'].strip():x.get('english_confidence',(None,0)) for x in
                      model.get('model_candidates',{}).get('agents',[]) if x.get('thesis')}
            result=evaluate_agents(article,full,cfg,lambda s:scoremap.get(s,('en',1) if raw['language']=='en' and cfg['agent_mode']=='dependency' else (None,0)))
        outputs.append({**tag(article),'track':a.track,'variant':cfg['id'],'result':result})
    with a.output.open('w',encoding='utf8') as f:
        write_rows(f,outputs)


def remote_run(a):
    from metadata_profile_worker_controller import REMOTE_CODE,RUNTIME,remote,worker_connection
    from news_isic_benchmark_controller import REMOTE,upload

    if not re.fullmatch('[a-z0-9-]+',a.job):
        raise ValueError('invalid_job')
    base=f'{REMOTE}/agent-paragraph-{a.job}'
    expected={row['observation_id']:row['artifact_sha256'] for row in read(a.corpus)}
    if len(expected)!=len(read(a.corpus)):
        raise ValueError('duplicate_articles')
    if a.output.is_file():
        prior=read(a.output)
        if len(prior)!=len(expected) or {r['observation_id']:r['artifact_sha256'] for r in prior}!=expected:
            raise ValueError('completed_study_output_does_not_match_input')
        return
    path=a.output.with_suffix('.partial.jsonl')
    done={row['observation_id']:row['artifact_sha256'] for row in read(path)} if path.exists() else {}
    if not done.items()<=expected.items():
        raise ValueError('unexpected_resume_rows')
    with worker_connection() as ssh:
        remote(ssh,['mkdir','-p',base],check=True)
        for local in ('news_agent_study.py','news_agent_paragraph.py','news_calibration.py',
                      'news_joint_model.py','news_shared_entity_model.py','start_news_agent_model.sh'):
            upload(ssh,ROOT/local,f'{base}/{local}')
        if a.stage=='enrich':
            remote(ssh,['bash',f'{base}/start_news_agent_model.sh'],check=True)
            upload(ssh,a.features,f'{base}/features.jsonl')
        remaining=a.output.with_suffix('.remaining.jsonl')
        with remaining.open('w',encoding='utf8') as f:
            write_rows(f,(r for r in read(a.corpus) if r['observation_id'] not in done))
        try:
            upload(ssh,remaining,f'{base}/corpus.jsonl')
            if expected.keys()!=done.keys():
                runtime=['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64','OMP_NUM_THREADS=1','OPENBLAS_NUM_THREADS=1',
                  'TOKENIZERS_PARALLELISM=false',
                  f'PYTHONPATH={REMOTE_CODE}:/home/ec2-user/semiotic-run/hybrid/packages:/home/ec2-user/semiotic-run/hybrid/nlp:{RUNTIME}/packages',
                  f'{RUNTIME}/bin/python3.12','-u',f'{base}/news_agent_study.py',a.stage,f'{base}/corpus.jsonl']
                if a.stage=='enrich':
                    runtime.extend(['--features',f'{base}/features.jsonl','--workers',str(a.workers)])
                with path.open('ab') as stream:
                    remote(ssh,runtime,stdout=stream,check=True)
        finally:
            remaining.unlink(missing_ok=True)
    out=read(path)
    if len(out)!=len(expected) or {r['observation_id']:r['artifact_sha256'] for r in out}!=expected:
        raise ValueError('incomplete_study_capture')
    path.replace(a.output)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='cmd',required=True)
    for mode,handler in (('capture',capture),('enrich',enrich),('score',score),('remote',remote_run),('retone',retone)):
        q=sub.add_parser(mode)
        q.set_defaults(handler=handler)
        q.add_argument('corpus',type=Path)
        q.add_argument('--assets',type=Path,default=Path(ASSETS))
        if mode in ('enrich','score','remote'):
            q.add_argument('--features',type=Path,required=mode!='remote')
        if mode in ('remote','enrich'):
            q.add_argument('--workers',type=int,choices=range(1,4),default=3)
            q.add_argument('--port',type=int,default=18088)
        if mode=='capture':
            q.add_argument('--threads',type=int,default=3)
        if mode in ('score','remote','retone'):
            q.add_argument('output',type=Path)
        if mode=='remote':
            q.add_argument('--job',required=True)
            q.add_argument('--stage',choices=['capture','enrich'],required=True)
        if mode=='score':
            q.add_argument('--candidates',type=Path)
            q.add_argument('--config',type=Path,required=True)
            q.add_argument('--track',choices=['isic','agent'],required=True)
        if mode=='retone':
            q.add_argument('--candidates',type=Path,required=True)
    a=p.parse_args()
    a.handler(a)


if __name__=='__main__':
    main()
