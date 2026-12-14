"""Stage frozen originals, relay bounded read-only RDS lookups, and collect the m7i report."""
from argparse import ArgumentParser
from collections import defaultdict
from datetime import timezone
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryFile
from uuid import UUID

from metadata_engine.runtime_db import Database
from metadata_profile_worker_controller import REMOTE_ROOT, RUNTIME, remote, worker_connection

ROOT = Path(__file__).resolve().parent
WORKING = ROOT/'sandbox/semiotic/metadata-engine-pilot-2026-12-13'
REMOTE = '/home/ec2-user/semiotic-run/metadata-engine-pilot-2026-12-13'
TYPE_MAP = {'security':'financial_instrument','location':'place','publication':'information_resource',
            'patent':'intellectual_property','trial':'study','vessel':'physical_asset','grant':'project'}
NS_ALIASES = {'DOI':('DOI',),'US_PATENT_APPLICATION':('US_PATENT_APPLICATION','USPTO_APPLICATION_NUMBER'),
              'EMA_PRODUCT_NUMBER':('EMA_PRODUCT_NUMBER','EMA_PRODUCT'),'HKEX_STOCK_CODE':('HKEX_STOCK_CODE',),
              'USA_SPENDING_CONTRACT_AWARD':('USA_SPENDING_CONTRACT_AWARD',),
              'ISO_3166_1_ALPHA3':('ISO_3166_1_ALPHA3','ISO3')}


def lookup(rows, db):
    entities = [entity for row in rows for entity in row['entities']]
    names = {' '.join(entity['text_original'].split()).casefold() for entity in entities}
    identifiers = {(item['namespace'],item['value']) for entity in entities
                   if (item := entity.get('authority_identifier'))}
    if len(names)>150 or len(identifiers)>40:
        raise ValueError('pilot exceeds bounded registry lookup size')
    result = {'names':defaultdict(list),'ids':defaultdict(list),'industries':defaultdict(list)}
    with db.tx() as cur:
        cur.execute('START TRANSACTION READ ONLY')

        def query(table, field, conditions, args):
            cur.execute(f'''SELECT e.entity_id,e.entity_type,e.lifecycle_status,
                x.review_status,x.evidence_uri,x.valid_to,x.{field} FROM {table} x
                JOIN entities e ON e.entity_id=x.entity_id
                WHERE {conditions} AND x.review_status<>'rejected' LIMIT 101''',args)
            bucket = cur.fetchall()
            if len(bucket)>100:
                raise ValueError('ambiguous identifier or name exceeds pilot lookup bound')
            for row in bucket:
                row['uuid'] = str(UUID(bytes=row.pop('entity_id')))
                kind = row.pop('entity_type')
                row['type'] = TYPE_MAP.get(kind,kind)
                if row['valid_to']:
                    row['valid_to'] = row['valid_to'].isoformat()
            return bucket

        for name in sorted(names):
            matches = query('entity_names','name_original','x.name_normalized=%s',(name,))
            result['names'][name] = [row for row in matches if ' '.join(row['name_original'].casefold().split())==name]

        actor_ids = set()
        for namespace, value in sorted(identifiers):
            aliases = NS_ALIASES.get(namespace,(namespace,))
            marks = ','.join('%s' for _ in aliases)
            key = namespace+'|'+value
            matches = query('entity_identifiers','identifier_value',
                            f'x.namespace IN ({marks}) AND x.identifier_value=%s',(*aliases,value))
            result['ids'][key] = [row for row in matches if row['identifier_value']==value]
            actor_ids.update(UUID(row['uuid']).bytes for row in result['ids'][key] if row['type']=='organization')

        for actor in actor_ids:
            cur.execute('''SELECT isic_code AS code, evidence_uri, known_at, valid_from, valid_to
                FROM entity_industry_assertions WHERE entity_id=%s AND isic_revision=5
                AND is_primary=1 AND review_status='verified' AND basis='self_reported' ''',(actor,))
            for assertion in cur.fetchall():
                for key in ('known_at','valid_from','valid_to'):
                    if assertion[key]:
                        assertion[key] = assertion[key].replace(tzinfo=timezone.utc).isoformat()
                result['industries'][str(UUID(bytes=actor))].append(assertion)
    return result


def run(source_directory):
    manifest = json.loads((WORKING/'sample.json').read_bytes())
    paths = list(manifest['entries'])
    setup = ['env',f'LD_LIBRARY_PATH={RUNTIME}/lib64',
             f'PYTHONPATH={REMOTE_ROOT}/parser-packages:{RUNTIME}/packages',f'{RUNTIME}/bin/python3.12']
    with worker_connection() as ssh:
        remote(ssh,['install','-d','-m','700',REMOTE],check=True)
        with TemporaryFile() as bundle:
            subprocess.run(['tar','-cf','-','-C',str(source_directory),*paths,
                            '-C',str(WORKING),'sample.json','-C',str(ROOT),'metadata_engine_pilot.py'],
                           stdout=bundle,check=True)
            bundle.seek(0)
            remote(ssh,['tar','-xf','-','-C',REMOTE],stdin=bundle,check=True)
        remote(ssh,setup+[REMOTE+'/metadata_engine_pilot.py','extract',REMOTE],check=True)
        extracted = json.loads(remote(ssh,['cat',REMOTE+'/extracted.json'],capture_output=True,check=True).stdout)
        db = Database(json.loads((ROOT/'config/metadata-engine.json').read_bytes()))
        registry = lookup(extracted,db)
        remote(ssh,['bash','-c','umask 077; cat > "$1"','registry',REMOTE+'/registry.json'],
               check=True,input=json.dumps(registry).encode())
        remote(ssh,setup+[REMOTE+'/metadata_engine_pilot.py','resolve',REMOTE],check=True)
        receipt = remote(ssh,['cat',REMOTE+'/results.json'],capture_output=True,check=True).stdout
        remote(ssh,['rm','--',REMOTE+'/registry.json'],check=True)
    temp = WORKING/'results.json.part'
    temp.write_bytes(receipt)
    temp.replace(WORKING/'results.json')
    results = json.loads(receipt)
    print(json.dumps({key:results[key] for key in ('seed','admitted','held','registry_counts')}))
    for row in results['records']:
        print(row['catalogue_id'],row['state'],f"{row['passed']}/{row['checked']}",row['summary'])


if __name__=='__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('originals',type=Path)
    run(parser.parse_args().originals)
