"""Classify missing-input and parser/admission failures without treating them as equivalent."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from metadata_profile_native import detect

OK={'processed_partial','intake_only'}
BUCKET='data-collection-059416028963-us-east-1-an'


def load(args):
    originals={}
    for file in args.handoff:
        doc=json.loads(file.read_bytes())
        for batch in doc['frozen']['batches']:
            for row in batch['observations']:
                originals[row['observation_id']]=row
    cases=[]
    with args.audit.open() as f:
        for line in f:
            a=json.loads(line)
            if a['status'] in OK:continue
            row=originals[a['observation_id']]
            refs=[]
            for ref in row.get('raw_artifacts',[]):
                if ref.get('origin')!='first_party_source' or ref.get('representation'):
                    continue
                sp=urlsplit(ref.get('s3_uri') or '')
                digest=ref.get('sha256','').removeprefix('sha256:')
                if sp.scheme!='s3' or sp.netloc!=BUCKET or not sp.path.startswith('/research-data/') or (
                        sp.query or sp.fragment or '..' in sp.path.split('/') or not re.fullmatch('[0-9a-f]{64}',digest)):
                    continue
                refs.append(dict(key=sp.path[1:],sha256=digest,kind=ref.get('artifact_kind'),
                    publisher_host=urlsplit(ref.get('source_url') or '').hostname))
            cases.append(dict(source_key=a['source_key'],catalog_id=a['catalog_id'],observation_id=a['observation_id'],
                              status=a['status'],reason=a['reason'],refs=refs))
    return cases


def probe(client,key):
    from botocore.exceptions import BotoCoreError,ClientError
    try:
        h=client.head_object(Bucket=BUCKET,Key=key)
        size=h['ContentLength']
        response=client.get_object(Bucket=BUCKET,Key=key,Range=f'bytes=0-{min(size-1,4095)}') if size else None
        if response:
            with response['Body'] as body:
                raw=body.read(4096)
        else:
            raw=b''
        kind=detect(raw)
        if raw.startswith(b'\xff\xd8\xff') or raw.startswith(b'\x89PNG'):
            kind='image'
        if raw.startswith(b'CDF\x01') or raw.startswith(b'CDF\x02') or raw.startswith(b'\x89HDF'):
            kind='netcdf_or_hdf'
        if raw.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
            kind='ole_compound'
        return dict(state='accessible',bytes=size,signature=kind,content_type=h.get('ContentType'))
    except ClientError as exc:
        code=exc.response.get('Error',{}).get('Code','ClientError')
        return dict(state='missing' if code in {'404','NoSuchKey','NotFound'} else
                    'restricted_or_unverified' if code in {'403','AccessDenied'} else 'probe_failed',code=code)
    except (BotoCoreError,OSError) as exc:
        return dict(state='probe_failed',code=type(exc).__name__)


def classify(case):
    refs=[r for r in case['refs'] if r.get('state')=='accessible']
    why=(case.get('reason') or '').split(';')[-1]
    source=case['source_key']
    if not refs:
        states={r.get('state') for r in case['refs']}
        if states and states<={'missing'}:
            return 'linked_archive_object_missing'
        if not states:
            return 'no_usable_archive_reference'
        return 'archive_availability_unverified'
    if source=='finlight' and not any(r['kind'] in {'primary_document','publisher_document','full_text'} and
                                    r['signature'] in {'html','pdf'} for r in refs):
        return 'full_original_not_linked_discovery_only'
    if source=='copernicus_era5_era5_land' and not any(r['signature']=='netcdf_or_hdf' for r in refs):
        return 'full_original_not_linked_retrieval_receipt_only'
    if source=='eurostat_comext_goods_trade' and all(r['signature']=='pdf' for r in refs):
        return 'not_native_dataset_for_this_profile'
    if all(r['signature']=='image' for r in refs):
        return 'full_original_not_linked_image_only'
    if source=='mlperf_results' and why=='unsupported_format':
        return 'not_catalogue_record_for_this_profile'
    if any(r['bytes']>8*1024*1024 for r in refs) and why in (
            'archived_original_not_staged','original_exceeds_sandbox_byte_budget'):
        return 'original_accessible_over_old_worker_budget'
    if why=='full_original_identity_not_reviewed':
        return 'native_object_attestation_or_binding_missing'
    if why=='missing_or_ambiguous_bound_original':
        return 'multiple_candidates_need_original_binding'
    return 'original_accessible_parser_or_coverage_gap'


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('--handoff',action='append',type=Path,required=True)
    p.add_argument('--audit',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    import boto3
    from botocore.config import Config
    client=boto3.Session(region_name='us-east-1').client('s3',config=Config(
        connect_timeout=4,read_timeout=7,retries={'total_max_attempts':2},max_pool_connections=10))
    cases=load(a)
    keys=sorted({r['key'] for c in cases for r in c['refs']})
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=dict(zip(keys,pool.map(lambda k:probe(client,k),keys),strict=True))
    for c in cases:
        for r in c['refs']:
            r.update(results[r['key']])
        c['disposition']=classify(c)
    a.output.mkdir(parents=True,exist_ok=False)
    (a.output/'cases.json').write_text(json.dumps(cases,indent=2)+'\n')
    by=defaultdict(Counter)
    for c in cases:by[c['source_key']][c['disposition']]+=1
    with (a.output/'by-source.csv').open('w',newline='') as f:
        w=csv.writer(f);w.writerow(['source_key','disposition','observations'])
        for s,d in sorted(by.items()):
            for k,n in sorted(d.items()):w.writerow([s,k,n])
    summary=dict(total_cases=len(cases),unique_objects=len(keys),archive_checks=dict(Counter(
        r['state'] for r in results.values())),case_dispositions=dict(Counter(c['disposition'] for c in cases)))
    (a.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))

if __name__=='__main__':
    main()
