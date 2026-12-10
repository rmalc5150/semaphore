"""Deploy the guarded market retry changes only to the C7 market workspace."""
import argparse
import base64
import json
import zlib

from constellation.finish_aux_migration import M7, ROOT, remote

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--apply', action='store_true')
apply = p.parse_args().apply
files = {f: (ROOT/f).read_text() for f in ('config/market-reviewed-price-exclusions.json', 'market_collection.py')}
payload = base64.b64encode(zlib.compress(json.dumps(files).encode())).decode()
code = '''
import ast, base64, fcntl, hashlib, json, os, stat, tempfile, zlib
from pathlib import Path
files = json.loads(zlib.decompress(base64.b64decode(PAYLOAD)))
root = Path('/opt/constellation/legacy/optima-market-collection-historical.service')
lock_path = Path('/dev/shm/constellation-legacy/optima-market-collection-historical.service/runtime.lock')
allowed = {'market_collection.py': {'reviewed_price_exclusions', 'collect_eodhd'}}

def nodes(raw):
    result = {}
    for i, node in enumerate(ast.parse(raw).body):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            result[node.name] = ast.dump(node) if isinstance(node, ast.FunctionDef) else ast.dump(
                ast.ClassDef(name=node.name, bases=node.bases, keywords=node.keywords,
                             decorator_list=node.decorator_list, body=[]))
            if isinstance(node, ast.ClassDef):
                for j, member in enumerate(node.body):
                    result[node.name+'.'+getattr(member, 'name', str(j))] = ast.dump(member)
        elif isinstance(node, ast.ImportFrom):
            result['import:'+str(node.module)] = ast.dump(node)
        elif isinstance(node, ast.Import):
            result['import:'+','.join(x.name for x in node.names)] = ast.dump(node)
        elif isinstance(node, ast.Assign):
            result[getattr(node.targets[0], 'id', f'assign:{i}')] = ast.dump(node)
        else:
            result[ast.dump(node)] = ast.dump(node)
    return result

with lock_path.open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    verified = []
    for name, new in files.items():
        path = root/name
        old = path.read_text() if path.exists() else None
        if name.endswith('.json'):
            # This is a new exact-date policy. Do not overwrite a different existing policy.
            assert old is None or json.loads(old) == json.loads(new)
            data = json.loads(new)
            assert data['source'] == 'eodhd_market' and data['kind'] == 'prices'
            assert sum(len(x['dates']) for x in data['decisions']) == 33
            changed = ['reviewed_price_dates'] if old != new else []
        else:
            a, b = nodes(old), nodes(new)
            changed = sorted(k for k in (a.keys() | b.keys()) if a.get(k) != b.get(k))
            if APPLY and not set(changed) <= allowed[name]:
                raise ValueError('Unrelated worker changes would be replaced')
            compile(new, str(path), 'exec')
        print(json.dumps({'file': name, 'changes': changed, 'new_sha256': hashlib.sha256(new.encode()).hexdigest(),
                          'old_sha256': hashlib.sha256(old.encode()).hexdigest() if old is not None else None}), flush=True)
        verified.append((path, old, new))
    if APPLY:
        backups = []
        for path, old, new in verified:
            if old == new:
                continue
            st = path.stat() if old is not None else (root/'market_collection.py').stat()
            backup = path.with_name(path.name+'.before-reviewed-price-exclusions-20261207')
            if old is not None and not backup.exists():
                backup.write_text(old)
            with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as tmp:
                tmp.write(new)
                os.fchmod(tmp.fileno(), stat.S_IMODE(st.st_mode))
                os.fchown(tmp.fileno(), st.st_uid, st.st_gid)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            assert path.read_text() == new
            backups.append(str(backup) if old is not None else None)
        print(json.dumps({'installed': len(backups), 'backups': backups, 'no_restart': True}), flush=True)
'''.replace('PAYLOAD',repr(payload)).replace('APPLY',repr(apply))
remote(M7, code)
