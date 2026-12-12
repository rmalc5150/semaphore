"""Take a read-only snapshot of registered source contracts for bridge intake."""
import json
from pathlib import Path
from forecast30_controller import OUT,ROOT
from metadata_engine.runtime_db import Database,fingerprint

def main():
    routes=json.loads((OUT/'alternative-committed-routes.json').read_bytes())
    keys=sorted({r['source_key'] for r in routes});slots=','.join(['%s']*len(keys))
    cfg=json.loads((ROOT/'config/metadata-engine.json').read_bytes())
    with Database(cfg).tx() as c:
        c.execute('START TRANSACTION READ ONLY')
        c.execute(f'''SELECT e.source_key,e.state,s.contract_json,s.contract_sha256
            FROM engine_sources e JOIN source_contracts s ON s.source_key=e.source_key AND s.contract_version=e.contract_version
            WHERE e.source_key IN ({slots})''',keys)
        a=c.fetchall()
    contracts={}
    for r in a:
        body=json.loads(r['contract_json'])
        if fingerprint(body)!=r['contract_sha256']:raise ValueError('registered contract checksum mismatch')
        contracts[r['source_key']]={'contract':body,'state':r['state'],'sha256':r['contract_sha256']}
    (OUT/'bridge-contracts.json').write_text(json.dumps(contracts,sort_keys=True)+'\n')
    print(json.dumps({'registered_source_contracts':len(contracts),'source_keys_checked':len(keys)}))
if __name__=='__main__':main()
