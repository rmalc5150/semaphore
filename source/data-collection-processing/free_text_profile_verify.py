"""Verify source-shaped rules against passage text unseen in two prior runs."""
import argparse,json,os,sys
from collections import Counter
from pathlib import Path
R2=Path('/home/ec2-user/semiotic-run/non-news-free-text-r2-2026-12-10')
sys.path.insert(0,str(R2))
import free_text_entity_round2 as r2
from free_text_entity_round2 import v1,DEPTH,WORKER,BOARD,sha,fp,jd,out,csv_out,read_rows,artifact_path,cached_paths,hash_art,mapping
from free_text_profile_patterns import specialize,V

def prepare(root):
    files=[DEPTH/'verify-sealed.jsonl.gz',DEPTH/'development-sealed.jsonl.gz']
    broad=DEPTH.parent/'non-news-expanded-calibration-2026-12-10'
    files.extend(p for n in ('round1','round2','round3','verify') if (p:=broad/(n+'-sealed.jsonl.gz')).is_file())
    docs=[d for p in (r2.PREV,R2) for d in jd(p/'documents.json')]
    ids={d['observation_id'] for d in docs};arts={d['artifact_sha256'] for d in docs}
    oldtext={p['text_sha256'] for d in (r2.PREV,R2) for p in read_rows(d/'passages.jsonl.gz')}
    xs=[x for p in files for x in read_rows(p) if x['row']['entry']['id'] in v1.CAT]
    groups={x['known_event_group'] for x in xs if x['row']['observation']['observation_id'] in ids}
    by=Counter();pan=[]
    cache=cached_paths(DEPTH)
    for x in sorted(xs,key=lambda x:fp(V,x['known_event_group'])):
        row=x['row'];o=row['observation'];cat=row['entry']['id']
        obs=o['observation_id'];src=o['source_key'];h=hash_art(x['original'])
        if cat not in v1.CAT or obs in ids or h in arts or x['known_event_group'] in groups:
            continue
        if by[src]>=(6 if cat in {'062','043'} else 4):continue
        try:
            raw=artifact_path(DEPTH,x,cache)
            views=list(v1.text_views(x,raw))
            if sum(len(s) for s,_ in views)>24000:continue
            p=[]
            for i,(t,loc) in enumerate(views,1):
                for a,b in v1.segment(t):
                    text=t[a:b];th=sha(text.encode())
                    if not v1.is_prose(text) or th in oldtext:continue
                    p.append({'passage_id':fp(obs,i,a,b)[:14],'observation_id':obs,'source':src,'cat':cat,
                        'locator':{**loc,'view':i,'transcript_start':a,'transcript_end':b},
                        'original_uri':x['original']['s3_uri'],'original_sha256':h,'text':text,'text_sha256':th})
            if not p:continue
            _,native,_,_=__import__('entity_depth_worker').apply(x,DEPTH,cache)
        except (KeyError,ValueError,TypeError,OSError):
            continue
        def rank(w):
            n=len(__import__('re').findall(r'\b[A-Z][a-z]{2,}\b',w['text']))
            return (-min(n,12),fp(V,w['passage_id']))
        q=min(p,key=rank);q['native_entities']=native
        pan.append(q);by[src]+=1;oldtext.add(q['text_sha256'])
        groups.add(x['known_event_group']);arts.add(h);ids.add(obs)
    out(root/'panel.json',pan)
    m={'sources':dict(by),'records':len(pan),'panel_sha256':sha((root/'panel.json').read_bytes()),'selection':'disjoint original, group and text from both previous free-text panels'}
    out(root/'panel-manifest.json',m);print(json.dumps(m),flush=True)

def checkfiles(root):
    return {'panel':sha((root/'panel.json').read_bytes()),'labels':sha((root/'reviewed-spans.json').read_bytes()),
            'worker':sha(Path(__file__).read_bytes()),'r2':sha(Path(r2.__file__).read_bytes()),'rules':sha((Path(__file__).parent/'free_text_profile_patterns.py').read_bytes())}
def freeze(root):
    p=mapping(root/'panel.json','passage_id');g=jd(root/'reviewed-spans.json');gold={}
    if set(p)!=set(g):raise ValueError('one review per passage required')
    for k,w in p.items():
        a=[]
        for v in g[k]:
            s,t=v[:2];match=v1.instances(w['text'],s)
            if not match or t not in v1.TYPES.values():raise ValueError((k,'bad review span',v))
            if len(match)>1 and len(v)<3:raise ValueError((k,'repeated span requires index or all',v))
            for x,y in match if len(v)>2 and v[2]=='all' else [match[int(v[2])-1]] if len(v)>2 else match:
                a.append(v1.row(w['text'],x,y,t,'assistant_reviewed_original'))
        if len(a)!=len(set(map(v1.mkey,a))):raise ValueError((k,'duplicate annotations'))
        gold[k]=a
    sig={**checkfiles(root),'gold':fp(gold)}
    if (root/'freeze.json').is_file() and jd(root/'freeze.json')!=sig:raise ValueError('cannot edit frozen verifier')
    out(root/'gold.json',gold);out(root/'freeze.json',sig)
    print(json.dumps({'references':sum(map(len,gold.values())),'reviewed_passages':len(gold)}),flush=True)

def run(root):
    g=jd(root/'gold.json');f=jd(root/'freeze.json')
    if f!={**checkfiles(root),'gold':fp(g)}:raise ValueError('holdout changed')
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    import torch
    torch.set_num_threads(3)
    from gliner import GLiNER
    gl=GLiNER.from_pretrained(str(v1.MODEL),local_files_only=True)
    pp=jd(root/'panel.json');stats=Counter();by=Counter();errs=[]
    variants=['v2','source_shaped']
    for i in range(0,len(pp),8):
        batch=pp[i:i+8]
        for p,y in zip(batch,gl.batch_predict_entities([x['text'] for x in batch],list(v1.TYPES),threshold=.35,flat_ner=False),strict=True):
            _,base=v1.variants(p,p,y)
            nxt=r2.refined(p,p,base);fined=specialize(p,p,nxt)
            k=p['passage_id']; expected={v1.mkey(x):x for x in g[k]}
            for q,rr in zip(variants,[nxt,fined],strict=True):
                found={v1.mkey(x):x for x in rr}
                for span in sorted(set(found)|set(expected)):
                    state='tp' if span in found and span in expected else 'fp' if span in found else 'fn'
                    stats[q,state]+=1;by[q,p['source'],state]+=1
                    m=found.get(span) or expected[span]
                    errs.append({'variant':q,'source':p['source'],'observation_id':p['observation_id'],'passage_id':k,'text':m['text'],
                               'type':span[2],'start':span[0],'end':span[1],'outcome':state,'original_uri':p['original_uri'],
                               'methods':'|'.join(m['methods'])})
    measure=lambda q,src=None:v1.rates({s:(by[q,src,s] if src else stats[q,s]) for s in ('tp','fp','fn')})
    results={'worker':WORKER,'cohort':jd(root/'panel-manifest.json'),'overall':{q:measure(q) for q in variants},
             'by_source':{q:{src:measure(q,src) for src in sorted({p['source'] for p in pp})} for q in variants}}
    out(root/'metrics.json',results);csv_out(root/'profile-audit.csv',errs,list(errs[0]))
    print(json.dumps(results),flush=True)

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('step',choices=('prepare','freeze','run'));ap.add_argument('root',type=Path)
    a=ap.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('wrong worker')
    globals()[a.step](a.root)
if __name__=='__main__':main()
