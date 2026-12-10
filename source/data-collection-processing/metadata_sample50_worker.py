"""Process one frozen catalogue entry on the semiotic worker."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import re
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import unquote,urlsplit

from metadata_original_review import exact_committed_original_refs
from metadata_profile_native import MAX_BYTES,detect
from metadata_profile_sample_audit import ROOT, STOCK, run_record
from semiotic_sandbox import encoded, sha


def receive(directory):
    limit=2*1024**3
    paths={}
    documents={}
    with tarfile.open(mode='r|',fileobj=sys.stdin.buffer) as feed:
        for member in feed:
            name=member.name
            if not member.isfile() or name in paths or name in documents:
                raise ValueError('invalid or repeated staging member')
            with feed.extractfile(member) as content:
                if name in {'input.json','staging.json'} and member.size<=64*1024**2:
                    documents[name]=json.load(content)
                elif re.fullmatch('[0-9a-f]{64}',name) and 0<=member.size<=min(limit,MAX_BYTES):
                    path=directory/name
                    with path.open('xb') as target:
                        shutil.copyfileobj(content,target)
                    paths[name]=path
                    limit-=member.size
                else:
                    raise ValueError('unexpected staging member')
    return documents['input.json'], documents['staging.json'], paths


def route_entry(source,obs,paths):
    specialized={
        'hkex_prices':{'pdf':8},
        'brazil_anm_mineral_yearbook':{'pdf':8,'html':9},
        'market_source_204':{'zip':17},
    }
    if source['profile'] not in {4,9} and source['key'] not in specialized:
        return source
    refs,exact=exact_committed_original_refs(obs,source['profile'])
    if not exact:
        return source
    ref,=refs
    dg=(ref.get('sha256') or '').removeprefix('sha256:')
    if dg not in paths:
        return source
    with paths[dg].open('rb') as stream:
        fmt=detect(stream.read(256))
    if native_profile:=specialized.get(source['key'],{}).get(fmt):
        return dict(source,profile=native_profile,routing_note='verified_original_native_artifact_route_'+fmt)
    if fmt!='pdf':
        return source
    if source['profile']==9:
        return dict(source,profile=8,routing_note='verified_committed_document_is_pdf_not_html')
    if source['key']!='biorxiv_medrxiv_preprints':
        return source
    doi,_,version=obs['source_record_id'].rpartition(':')
    if re.fullmatch(r'10\.\d{4,9}/[^\s?#]+',doi) and re.fullmatch(r'v\d+',version):
        url=urlsplit(ref.get('source_url',''))
        if (url.hostname in {'www.biorxiv.org','www.medrxiv.org','biorxiv.org','medrxiv.org'}
                and unquote(url.path).casefold()==f'/content/{doi}{version}.full.pdf'.casefold()):
            return dict(source,profile=8,routing_note='exact_committed_doi_version_pdf')
    return source


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--assets',type=Path)
    p.add_argument('--model')
    p.add_argument('--model-docs',type=int,default=0)
    p.add_argument('--model-port',type=int,default=18084)
    a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=True)
    ready,nlp=None,None
    if a.assets:
        try:
            from metadata_profile_nlp import LocalNLP
            nlp=LocalNLP(a.assets,max_passages=2,port=a.model_port)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            ready=type(exc).__name__
    stock=json.loads(STOCK.read_text())
    # The controller supplies only staged, hash-bound objects. Delete local scratch after reading.
    with TemporaryDirectory(prefix='raw-',dir=a.output) as tmp:
        doc,stage,paths=receive(Path(tmp))
        source=doc['entry']
        multipass=None
        if doc.get('multipass') and source['profile']==1:
            from metadata_multipass import Multipass
            multipass=Multipass(a.assets,doc.get('people_registry') or (),
                                joint_news_model=bool(doc.get('joint_news_model')),
                                shared_entity_news_model=bool(doc.get('shared_entity_news_model')))
            if nlp:
                nlp.max_passages=12
        receipts={r['job_id']:r for r in doc['frozen']['files']}
        counts=Counter()
        started=monotonic()
        temporary=a.output/'rows.partial.gz'
        outbox=a.output/'owner-review.jsonl'
        with gzip.open(temporary,'wt',encoding='utf-8',compresslevel=3) as dest, outbox.open('w',encoding='utf-8') as queue:
            for batch in doc['frozen']['batches']:
                records=batch['observations']
                if sha(encoded(records))!=batch['observations_sha256'] or batch['environment']!='sandbox':
                    raise ValueError('invalid frozen committed input')
                job,=batch['jobs']
                for obs in records:
                    if obs['source_key']!=source['key']:
                        raise ValueError('wrong source in committed handoff')
                    if nlp is not None:
                        nlp.model=a.model if nlp.model_attempts<a.model_docs else None
                    route=route_entry(source,obs,paths)
                    lean=not multipass and monotonic()-started>100
                    try:
                        limit=(325 if multipass and multipass.shared_entity_news_model else
                               180 if multipass and multipass.joint_news_model else
                               60 if multipass else 9 if lean else 26)
                        result=run_record(route,obs,receipts[job],None,paths,stock,parser_seconds=limit,
                                          pdf_pages=3 if lean else 8,nlp=None if lean else nlp,
                                          use_exact_committed_url=True,table_pages=1 if lean else 4,fast_pdf=True,
                                          multipass=multipass)
                        if result.get('reason')=='sandbox_record_parser_time_budget':
                            result=run_record(route,obs,receipts[job],None,paths,stock,parser_seconds=12,pdf_pages=3,
                                              use_exact_committed_url=True,table_pages=1,fast_pdf=True,multipass=multipass)
                            result['reason']=';'.join(filter(None,('shorter_native_replay_after_budget_timeout',result.get('reason'))))
                    except Exception as exc:
                        result=dict(observation_id=obs['observation_id'],provider_record_id=obs['source_record_id'],
                                    catalog_id=source['id'],source_key=source['key'],profile=source['profile'],
                                    status='failed',reason='record_exception_'+type(exc).__name__,record_output=None)
                    result['dataset']=obs['dataset']
                    if lean:
                        result['reason']=';'.join(filter(None,('source_document_budget_native_fallback',result.get('reason'))))
                    if route['profile']!=source['profile']:
                        result['requested_profile']=source['profile']
                        result['routing_note']=route['routing_note']
                    result['committed_job_id']=job
                    result['staging_notes']=sorted({stage.get(r.get('sha256','').removeprefix('sha256:'),'not_selected_for_staging')
                        for r in obs.get('raw_artifacts',[]) if r.get('origin')=='first_party_source' and not r.get('representation')})
                    if ready:
                        result['nlp_setup_failure']=ready
                    review=result.pop('original_review',None)
                    probe=result.pop('archive_check',None)
                    if (probe and result['staging_notes']==['archive_not_found']):
                        review={**probe,'processing_status':'skipped_original_review'}
                        result.update(status='skipped_original_review',reason=review['reason'])
                    if item:=review:
                        result['owner_review']=item
                        queue.write(json.dumps(item,ensure_ascii=False,allow_nan=False)+'\n')
                        queue.flush()
                    dest.write(json.dumps(result,ensure_ascii=False,allow_nan=False)+'\n')
                    dest.flush()
                    counts[result['status']]+=1
        temporary.replace(a.output/'rows.jsonl.gz')
    print(json.dumps({'source':source['id'],'outcomes':dict(counts),'nlp':bool(nlp),'nlp_error':ready,
                      'generative_document_attempts':nlp.model_attempts if nlp else 0}),file=sys.stderr,flush=True)
    with (a.output/'rows.jsonl.gz').open('rb') as file:
        shutil.copyfileobj(file,sys.stdout.buffer)


if __name__=='__main__':
    main()
