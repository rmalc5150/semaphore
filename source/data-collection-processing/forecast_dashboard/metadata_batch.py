"""Run selected archive datapoints through their versioned sandbox profiles on Semaphore."""
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen
from zipfile import ZipFile

from forecast_workflow import write

VALUE_STATES = {'source_reported','deterministically_derived','model_candidate'}
PREVIEW_FIELDS = ('isic_section','isic_division','measurements','geographic_coverage','population_coverage',
                  'language_segments','english_thesis','entity_mentions','tone','assertions')
MAX_INPUT = 18 * 1024 * 1024


def read_selection(item):
    query = urlencode({'source':item['source_key'],**{key:item[key] for key in ('dataset','digest','batch','offset','row_sha256')}})
    try:
        with urlopen('http://127.0.0.1:8797/metadata-input?'+query,timeout=35) as reply:
            if reply.headers.get_content_type() != 'application/zip':
                raise ValueError('The private archive reader did not return staged evidence.')
            content = reply.read(MAX_INPUT+1)
    except HTTPError as error:
        with error:
            raise ValueError(json.load(error)['error']) from error
    if len(content)>MAX_INPUT:
        raise ValueError('Original evidence exceeds the batch byte budget.')
    return BytesIO(content)


def archive_only(event, arguments):
    if event == 'socket.getaddrinfo' and arguments[:2] != ('127.0.0.1',8797):
        raise PermissionError('batch_uses_archived_originals_only')
    if event in {'socket.connect','socket.sendto'} and arguments[1] != ('127.0.0.1',8797):
        raise PermissionError('batch_uses_archived_originals_only')


def prepare_record(item, work, paths):
    from forecast_bridge_worker import Archives, BUCKET
    from metadata_engine.evidence import evidence_for
    from metadata_engine.labelling import label_observation

    with ZipFile(read_selection(item)) as bundle:
        selection=json.loads(bundle.read('selection.json'))
        refs,proof=selection['refs'],selection['receipt']
        if proof['row_sha256'] != item['row_sha256'] or proof['manifest_sha256'] != item['digest']:
            raise ValueError('Selected datapoint and staged archive receipt do not match.')
        if not refs:
            raise ValueError(' · '.join(selection['notes']) or 'No linked full original or native source record was found.')
        source=selection['record']
        index={}
        for ref in refs:
            digest=ref['sha256']
            if not re.fullmatch('[a-f0-9]{64}',digest):
                raise ValueError('Invalid staged original checksum.')
            key=urlsplit(ref['s3_uri']).path.lstrip('/')
            if digest not in paths:
                raw=bundle.read(digest)
                if sha256(raw).hexdigest()!=digest:
                    raise ValueError('Staged original checksum mismatch.')
                path=work/digest
                path.write_bytes(raw)
                paths[digest]=path
            index[key]=paths[digest]
        original={**source,'source_evidence':[], 'payload':{**source['payload'],'source_evidence':refs}}
        contract=selection['contract']
        artifacts=evidence_for(original,contract,Archives(index),BUCKET)
        if not artifacts or any(item['sha256'].removeprefix('sha256:') not in paths for item in artifacts):
            raise ValueError('The source verifier did not bind an archived original.')
        first=artifacts[0]
        envelope={'artifact_kind':'provider_record','s3_uri':proof['collector_object'],'sha256':proof['row_sha256'],
                  'origin':'first_party_source','representation':'committed collector envelope','checksum_scope':'jsonl_record',
                  'byte_offset':item['offset']}
        observed=label_observation({**original,'raw_artifacts':[envelope,*artifacts],'raw_s3_uri':first['s3_uri'],
                                    'raw_sha256':first['sha256'],'raw_completeness_status':'complete'},contract)
        # This checksum covers the exact selected line, and the manifest proves
        # the collection file belonged to the committed dataset.
        receipt={'job_id':source.get('run_id') or 'collector-'+proof['row_sha256'],
                 'receipt_sha256':proof['manifest_sha256'],'publication_receipt_uri':proof['manifest_uri']}
        return observed,receipt,{**proof,'selected_observation_id':source.get('observation_id'),
                                'contract_version':contract['contract_version'],'staging_notes':selection['notes']}


def summarize(row):
    actual=row.get('metadata') or {}
    fields=actual.get('field_records') or []
    values=[field for field in fields if field['status'] in VALUE_STATES and field.get('value') not in (None,'',[],{})]
    preview=[]
    by_path={field['field_path']:field['value'] for field in values}
    for name in PREVIEW_FIELDS:
        if name not in by_path:
            continue
        value=by_path[name]
        text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,separators=(',',':'))
        preview.append([name,text if len(text)<=320 else text[:320]+'…'])
    return {'source':row['source'], 'record':row['provider_record_id'], 'profile':row['requested_profile'],
            'executed_profile':actual.get('metadata_profile_id'), 'parser':actual.get('parser_id'), 'state':row['state'],
            'reason':(row.get('reason') or '')[:280], 'fields':len(values),
            'tags':sorted(by_path)[:25], 'preview':preview}


def run_metadata_batch(request, output, home, run):
    from metadata_profile_inventory import resolve
    from metadata_profile_nlp import LocalNLP
    from metadata_profile_sample_audit import run_record
    from metadata_multipass import Multipass
    import metadata_engine

    bridge=run/'bridge-code'
    if (bridge/'metadata_engine').is_dir():
        metadata_engine.__path__.insert(0,str(bridge/'metadata_engine'))
        sys.path.append(str(bridge))
    sys.addaudithook(archive_only)
    nlp=LocalNLP(home/'hybrid/assets',max_passages=4)
    news=Multipass(home/'hybrid/assets')
    summary=[]
    total=sum(len(item['profiles']) for item in request['items'])
    with TemporaryDirectory(dir=output) as temporary, (output/'metadata-results.jsonl').open('w',encoding='utf-8') as dest:
        for number,item in enumerate(request['items'],1):
            write(output/'progress.json',{'current':len(summary), 'total':total,
                                          'message':f'Checking the original for datapoint {number} of {len(request["items"])}'})
            paths={}
            staged=None
            blocked=None
            with TemporaryDirectory(dir=temporary) as original_dir:
                try:
                    staged=prepare_record(item,Path(original_dir),paths)
                    binding=resolve(item['catalogue_id'],item['source_key'])
                    if not binding:
                        raise ValueError('The selected source route is unavailable on the worker.')
                except (OSError,ValueError,KeyError,TypeError) as error:
                    blocked=str(error)[:280]
                for profile in item['profiles']:
                    state='skipped'
                    outcome = {'source':item['source_key'],'catalogue_id':item['catalogue_id'],'dataset':item['dataset'],
                               'provider_record_id':item['record_id'],'requested_profile':profile,
                               'state':state,'reason':blocked,'row_sha256':item['row_sha256']}
                    if blocked is None:
                        observed,receipt,proof=staged
                        engine=int(profile[3:5])
                        entry={'id':item['catalogue_id'], 'key':item['source_key'], 'profile':engine,'section':binding.code}
                        write(output/'progress.json',{'current':len(summary),'total':total,
                                                      'message':f'Running {profile} on datapoint {number} of {len(request["items"])}'})
                        outcome.update(provider_record_id=observed['source_record_id'],input_provenance=proof)
                        try:
                            result=run_record(entry,observed,receipt,None,paths,{},parser_seconds=24,pdf_pages=5,
                                              fast_pdf=True,table_pages=2,nlp=nlp,use_exact_committed_url=True,
                                              multipass=news if engine==1 else None)
                            checks=result.get('checked') or {}
                            state=('processed' if result['status']=='processed_partial' and checks and all(checks.values())
                                   else 'intake_only' if result['status']=='intake_only' and checks and all(checks.values())
                                   else 'failed' if result['status'] in {'processed_partial','intake_only','failed'} else 'skipped')
                            outcome.update(state=state, reason=result.get('reason'),runner_status=result['status'],
                                           checks=checks,metadata=result.get('record_output'))
                            if result.get('original_review'):
                                outcome['original_review']=result['original_review']
                        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as error:
                            outcome.update(state='failed',reason=str(error)[:280])
                    dest.write(json.dumps(outcome,ensure_ascii=False,allow_nan=False)+'\n')
                    dest.flush()
                    summary.append(summarize(outcome))
    counts=Counter(row['state'] for row in summary)
    return {'state':'complete' if counts['processed'] or counts['intake_only'] else 'blocked',
            'selected':len(request['items']), 'runs':total, 'outcomes':dict(counts), 'rows':summary,
            'message':'Sandbox metadata batch finished.'}
