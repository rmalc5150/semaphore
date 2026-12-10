from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import hashlib,json,sys,time
from pathlib import Path
from constellation.control import Control

root=Path('repair-notes/2026-12-03-zenodo-window-trial')
dates=json.loads(next(line for line in (root/'deployment.log').read_text().splitlines() if line.startswith('{"start"')))
start,interval=dates['start'],dates['phase_seconds']
finish=start+interval*4
utc=lambda x:datetime.fromtimestamp(x,timezone.utc).isoformat()
c=Control()
key='legacy:constellation-specialist-zenodo_research_artifacts_and_usage.service'
edinet='legacy:constellation-specialist-edinet_filings.service'
report_prefix='s3://'+c.config['bucket']+'/'+c.config['prefix']+'/legacy-operation-receipts/'+key.removeprefix('legacy:')+'/executions/'
cached=root/'receipt-cache';cached.mkdir(exist_ok=True)
def get_object(key, max_size=12*1024*1024):
    with c.s3.get_object(Bucket=c.config['bucket'],Key=key)['Body'] as body:
        raw=body.read(max_size+1)
    if len(raw)>max_size:raise ValueError('Bounded read exceeded')
    return raw
def obj(key):return json.loads(get_object(key))

def receipt(uri):
    assert uri.startswith(report_prefix) and uri.endswith('.json')
    name=uri.removeprefix(report_prefix)
    assert len(name)==69 and all(c in '0123456789abcdef' for c in name[:-5])
    file=cached/name
    if file.is_file():return json.loads(file.read_bytes())
    doc=obj(uri.split('/',3)[3])
    trial=doc.get('trial')
    if trial:
        out={k:doc[k] for k in ('at','trial','remaining_jobs')}
        out['outcomes']=[{key:row[key] for key in ('start','end_exclusive','status','reason','job_id','manifest','pages','provider_requests','lowest_remaining','trial','already_complete','last_attempt','records') if key in row} for row in doc['outcomes']]
    else:out={'at':doc['at']}
    file.write_text(json.dumps(out)+'\n')
    return out

now=time.time()
with c.db() as db:
    db.execute("SELECT source_key, job_id,status,updated_at, result_json FROM backfill_jobs WHERE source_key IN (%s,%s) AND status IN ('succeeded','running','retryable_failed','blocked') AND updated_at >= %s ORDER BY updated_at", (key,edinet,start-120))
    rows=db.fetchall()
reports={}
invocations=Counter()
for row in rows:
    invocations[(row['source_key'].split(':',1)[1],row['status'])]+=1
    if row['source_key']!=key:continue
    info=json.loads(row['result_json']) if row['result_json'] else {}
    if not info.get('checkpoint_verified') or row['status']!='succeeded':continue
    for uri in {r.get('evidence_uri') for r in info.get('coverage_windows',[])}:
        if uri and uri.startswith(report_prefix):
            reports[uri]=None
with ThreadPoolExecutor(max_workers=4) as pool:
    for uri,report in zip(reports,pool.map(receipt,reports)):reports[uri]=report
verified=[{'proof':uri,**d} for uri,d in reports.items() if d.get('trial')]
overview=[]
complete={}
for i,width in enumerate((1,2,2,1),1):
    b=start+(i-1)*interval;e=b+interval
    matching=[d for d in verified if d['trial']['phase']==i]
    outs=[r for d in matching for r in d['outcomes']]
    for r in outs:
        if r['status']=='complete' and not r.get('already_complete'):
            complete[r['job_id']]={'phase':i,**r}
    mins=[r['lowest_remaining'] for r in outs if r.get('lowest_remaining') is not None]
    seconds=max(0,int(min(e,now)-b))
    collector_seconds=sum((datetime.fromisoformat(d['at'])-datetime.fromisoformat(d['trial']['started_at'])).total_seconds() for d in matching)
    overview.append({'phase':i,'width':width,'start':utc(b),'end':utc(e),'seconds_observed':seconds,
        'collector_seconds':round(collector_seconds,1),'verified_invocations':len(matching),'windows':len({r['job_id'] for r in outs if r['status']=='complete' and not r.get('already_complete')}),
        'already_complete':sum(bool(r.get('already_complete')) for r in outs),'paired_attempts':sum(r['trial']['width']==2 for r in outs),
        'attempts':len(outs),'failed':dict(Counter(r.get('reason') for r in outs if r['status']=='failed')),
        'committed_pages':sum(r.get('pages',0) for r in outs),'requests':sum(r.get('provider_requests',0) for r in outs),
        'lowest_remaining':min(mins) if mins else None})
stamp=utc(now)
stats={'utc':stamp,'finished':now>=finish,'phases':overview,'legacy_invocations':{' | '.join(k):v for k,v in invocations.items()},'complete_windows':list(complete.values())}
if '--verify' in sys.argv:
    # Confirm every newly complete manifest's scope, exhaustion, and count.
    def verify(row):
        k=row['manifest']
        assert k.startswith('manifests/collection_runs/source=zenodo_research_artifacts_and_usage/')
        d=obj('research-data/'+k); pages=d['pages']
        assert (d['status']=='complete' and d['exhausted']
                and row['records']==d['expected_records']==d['record_count']
                and sum(x['record_count'] for x in pages)==d['record_count'])
        window=d.get('task',d.get('task_spec',d.get('spec',{}))).get('window',d.get('window',{}))
        if window:
            assert window['start'].startswith(row['start']) and window['end'].startswith(row['end_exclusive'])
        return {**row,'manifest_total':d['record_count'],'last_batch':next((p['batches'][-1] for p in reversed(pages) if p.get('batches')),None)}
    with ThreadPoolExecutor(max_workers=4) as pool:
        checked=list(pool.map(verify,complete.values()))
    sampled={}
    for row in checked:
        batch=row.pop('last_batch')
        if row['phase'] in sampled or not batch:continue
        raw=get_object('research-data/'+batch['key'],6*1024*1024)
        assert hashlib.sha256(raw).hexdigest()==batch['sha256']
        sampled[row['phase']]={'window':row['start'],'checksum_match':True}
    stats['manifest_proofs']=checked;stats['sample_batch_proofs']=sampled
path=root/('comparison-final.json' if '--verify' in sys.argv else 'latest.json')
path.write_text(json.dumps(stats,indent=2)+'\n')
print(json.dumps({k:v for k,v in stats.items() if k not in ('complete_windows','manifest_proofs')},indent=2))
