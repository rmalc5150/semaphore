"""Coordinate transfer and inspection of alternate committed-route samples."""
import sys,json,fcntl,ast,tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from forecast30_controller import OUT,ROOT,DEST,worker_connection,remote,put,get,relay,RUNTIME,publication

def stage_validation_code(s):
    """Keep the source-adapter snapshot separate from the shared runtime."""
    seen=set();todo=['metadata_engine.evidence','metadata_engine.labelling']
    def enqueue(n):
        parts=n.split('.')
        if len(parts)>1:todo.append(parts[0])
        todo.append(n)
    while todo:
        name=todo.pop();item=ROOT.joinpath(*name.split('.'));p=item.with_suffix('.py')
        if not p.is_file():p=item/'__init__.py'
        if not p.is_file() or p in seen:continue
        seen.add(p)
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node,ast.Import):
                for m in node.names:enqueue(m.name)
            elif isinstance(node,ast.ImportFrom) and not node.level and node.module:
                enqueue(node.module)
                for m in node.names:enqueue(node.module+'.'+m.name)
    dest=DEST+'/bridge-code'
    remote(s,['install','-d','-m','700',dest],check=True)
    with TemporaryDirectory(prefix='forecast-adapters-') as tmp:
        p=Path(tmp)/'adapters.tar'
        with tarfile.open(p,'w') as a:
            for f in sorted(seen):a.add(f,arcname=str(f.relative_to(ROOT)),recursive=False)
        with p.open('rb') as f:remote(s,['tar','--no-same-owner','--no-same-permissions','-x','-C',dest,'-f','-'],stdin=f,check=True)
    print(json.dumps({'bridge_source_validator_modules':len(seen)}),flush=True)

def main():
    p=OUT/'alternative-committed-routes.json'
    with worker_connection() as s:
        if '--audit' in sys.argv:
            get(s,'bridge-admission-audit.json',OUT/'bridge-admission-audit.json')
            return
        remote(s,['install','-d','-m','700',DEST,DEST+'/bridge-raw',DEST+'/bridge-originals'],check=True)
        put(s,p);put(s,ROOT/'forecast_bridge_worker.py')
        relay.DEST=DEST;relay.OUT=OUT
        if '--admit' in sys.argv:
            batch='fresh-bridge-001';put(s,ROOT/'forecast30_worker.py')
            stage_validation_code(s)
            # Match the reader budget to the already-bounded relay. The
            # calibrated nightly runtime's global 8 MiB cap is unchanged.
            env=['env','OPTIMA_SANDBOX_ORIGINAL_MIB=10',*RUNTIME[1:]]
            remote(s,[*env,DEST+'/forecast_bridge_worker.py',DEST,'run',batch],check=True)
            get(s,'bridge-admission-audit.json',OUT/'bridge-admission-audit.json')
            if any(x['admitted'] for x in json.loads((OUT/'bridge-admission-audit.json').read_bytes())):
                publication(s,batch)
            return
        if '--plan' in sys.argv:
            put(s,OUT/'bridge-contracts.json');put(s,OUT/'source-entries.json','bridge-source-entries.json')
            remote(s,[*RUNTIME,DEST+'/forecast_bridge_worker.py',DEST,'plan'],check=True)
            for name in ('bridge-original-requests.json','bridge-staging-audit.json'):
                get(s,name,OUT/name)
            req=json.loads((OUT/'bridge-original-requests.json').read_bytes())
            relay.relay_files(s,[(h,u,10*1024*1024) for h,u in req.items()],'bridge-originals')
            return
        if '--staged' not in sys.argv:
            files={e['sha256']:(e['s3_uri'],e['bytes']) for a in json.loads(p.read_bytes()) for e in a['examples']}
            relay.relay_files(s,[(h,u,b) for h,(u,b) in files.items()],'bridge-raw')
        remote(s,[*RUNTIME,DEST+'/forecast_bridge_worker.py',DEST],check=True)
        get(s,'bridge-intake-audit.json',OUT/'bridge-intake-audit.json')
if __name__=='__main__':
    if '--admit' in sys.argv:
        with (OUT/'controller.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            main()
    else:main()
