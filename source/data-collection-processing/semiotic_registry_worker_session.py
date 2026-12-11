"""Use the reader secret only in the m7i process receiving it over private SSH."""
import argparse, json, sys
from pathlib import Path
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=('score','registry-probe'))
    p.add_argument('workdir',type=Path);a=p.parse_args()
    import free_text_entity_worker as job
    if job.BOARD.read_text().strip()!=job.WORKER:raise SystemExit('wrong EC2 worker')
    blob=sys.stdin.buffer.read(8193)
    if len(blob)>8192:raise SystemExit('credential envelope exceeds expected size')
    creds=json.loads(blob)
    if (creds.get('username')!='semiotic_registry_reader' or creds.get('database')!='metadata_engine'
        or not str(creds.get('host','')).endswith('.us-east-1.rds.amazonaws.com')
        or int(creds.get('port',0))!=3306 or len(creds.get('password',''))<25):
        raise SystemExit('not the expected dedicated reader envelope')
    factory=job.db
    def in_memory_db():
        client=factory()
        client.credentials=creds
        return client
    job.db=in_memory_db
    try:
        with job.db().tx() as c:
            c.execute('START TRANSACTION READ ONLY')
            c.execute('SELECT CURRENT_USER() AS mysql_user')
            if not c.fetchone()['mysql_user'].startswith('semiotic_registry_reader@'):
                raise RuntimeError('unexpected SQL identity')
            c.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
            if not c.fetchone()['Value']:raise RuntimeError('no TLS cipher')
            for t in ('entities','entity_names','entity_identifiers'):
                c.execute('SELECT 1 FROM '+t+' LIMIT 0')
            try:c.execute('SELECT 1 FROM engine_jobs LIMIT 0')
            except Exception as e:
                if e.args[0]!=1142:raise
            else:raise RuntimeError('reader unexpectedly has access to jobs')
    except Exception as e:
        print(json.dumps({'status':'direct_reader_verification_failed','error_type':type(e).__name__,
             'error_code':e.args[0] if e.args and isinstance(e.args[0],int) else None}),flush=True)
        raise SystemExit(1) from None
    info={'status':'direct_tls_read_only_verified','worker':job.WORKER,'credential_storage':'process_memory_only',
          'other_table_access':'denied','tables':['entities','entity_names','entity_identifiers']}
    job.out(a.workdir/'registry-probe.json',info);print(json.dumps(info),flush=True)
    if a.stage=='score':
        # Don't let an older controller-side registry row export mask a direct read.
        relay=a.workdir/'read-only-registry-snapshot.json'
        if relay.is_file():relay.replace(a.workdir/'past-registry-relay-audit.json')
        job.score(a.workdir)
if __name__=='__main__':main()
