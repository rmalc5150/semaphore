"""Seeded, per-source v1.1 validation of retained committed records and archived originals."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import signal

from metadata_original_review import (SKIPPED, append_outbox, archive_check_item, blocked_reason,
                                      evidence_replacement_reason, exact_committed_original_refs, original_refs,
                                      preferred_original_refs, review_item)
from metadata_profile_native import MAX_BYTES, detect
from metadata_profile_runner import PROFILES, DATES, DISCOVERY_ONLY, STRICT_ORIGINAL, process, valid_time
from semiotic_sandbox import sha, encoded

ROOT = Path(__file__).resolve().parent
SANDBOX = ROOT / 'sandbox/semiotic'
INVENTORY = ROOT.parent / 'data-source-overview.txt'
HEADER = re.compile(r'^((?:\d{3}|D\d{2})) (.+?) \[([^\]\n]+)\][ \t]*$', re.M)
STOCK = SANDBOX / 'profile-contract-v1.1/reviewed-source-profiles.json'


class RecordBudgetExceeded(BaseException):
    """Do not let a nested native parser convert timeout into a parse error."""



def read_inventory():
    text = INVENTORY.read_text()
    heads = list(HEADER.finditer(text))
    for i, h in enumerate(heads):
        fragment = text[h.end():heads[i+1].start() if i+1<len(heads) else len(text)]
        p, = re.findall(r'^    Metadata version +ME-(\d{2})@[^\n]+', fragment,re.M)
        section, = re.findall(r'^    ISIC fallback +([A-V]) — ',fragment,re.M)
        yield dict(id=h[1], name=h[2], key=h[3], profile=int(p), section=section,
                   raw_examples=len(re.findall(r'^    Raw evidence \d+ +https?://',fragment,re.M)),
                   provisional='provisional route' in fragment)


def digest_record(seed, key, record_id):
    return sha256(f'{seed}\x00{key}\x00{record_id}'.encode()).hexdigest()


def local_stock(extra_dirs=(), handoffs=(), *, handoff_only=False):
    dirs = list(SANDBOX.glob('**/archive'))+list(extra_dirs)
    paths = {}
    for d in dirs:
        for p in d.iterdir():
            if p.is_file() and re.fullmatch(r'[a-f0-9]{64}',p.name):
                paths.setdefault(p.name,p)
    by_source = defaultdict(dict)
    pilot = sorted(SANDBOX.glob('pilot*-handoff/handoff.json'), reverse=True)
    historic = sorted(SANDBOX.glob('published*/*-sample-input.json'),reverse=True)
    inputs = list(handoffs) if handoff_only else list(handoffs)+pilot+historic
    for p in inputs:
        doc = json.loads(p.read_text())
        frozen = doc.get('frozen',doc)
        refs = {f['job_id']:f for f in frozen['files']}
        for batch in frozen['batches']:
            if sha(encoded(batch['observations'])) != batch['observations_sha256'] or len(batch['jobs'])!=1:
                raise ValueError(f'not a verified job snapshot: {p.name}')
            job = batch['jobs'][0]
            for o in batch['observations']:
                if o.get('quality_status')!='accepted':
                    continue
                record = (o['dataset'],o['source_record_id'])
                if record not in by_source[o['source_key']]:
                    by_source[o['source_key']][record] = (o,refs[job],p)
    return by_source,paths


def artifact_candidates(o, paths, *, refs=None):
    candidates = []
    for a in original_refs(o) if refs is None else refs:
        dg = (a.get('sha256') or '').removeprefix('sha256:')
        path = paths.get(dg)
        if path:
            candidates.append((a,path,dg))
    return candidates


def select_sources(inventory, stock, paths, grouped, *, prioritize_local):
    by_profile = defaultdict(list)
    key_counts = Counter(e['key'] for e in inventory)
    overrides = json.loads(STOCK.read_text())
    for item in inventory:
        e = dict(item)
        e['saved_athena_rows'] = grouped.get(e['key'],{}).get('rows')
        # A published source key shared by entries needs dataset-specific selection.
        e['shared_key'] = key_counts[e['key']]>1
        if e['shared_key']:
            e['local_frozen_records'] = None
            e['local_original_candidates'] = None
        else:
            local = stock.get(e['key'],{})
            e['local_frozen_records'] = len(local)
            e['local_original_candidates'] = sum(bool(artifact_candidates(o,paths)) for o,_,_ in local.values())
        by_profile[e['profile']].append(e)
    selections = []
    for profile in sorted(PROFILES):
        def rank(e):
            local = -int(bool(e['local_original_candidates']))
            ready = -int((e['saved_athena_rows'] or 0)>=20 and bool(e['raw_examples']))
            return (*( (local, ready) if prioritize_local else (ready, local) ),
                    -int(bool(e['raw_examples'])), e['provisional'], -int(not e['shared_key']),
                    -(e['saved_athena_rows'] or 0), -int(e['key'] in overrides), e['id'])
        ranked=sorted(by_profile[profile],key=rank)
        selections.extend(ranked[:2])
        if len(ranked)<2:
            selections.append(dict(id=None,name=None,key=None,profile=profile,section=None,raw_examples=0,
                saved_athena_rows=None,shared_key=False,provisional=None,local_frozen_records=None,local_original_candidates=None))
    return selections


def as_time(value):
    return valid_time(value.get('value') if isinstance(value,dict) else value)


def run_record(e, row, receipt, where, paths, stable_specs, *, parser_seconds=0, pdf_pages=0, nlp=None,
               use_exact_committed_url=False, table_pages=0, fast_pdf=False, multipass=None):
    result = {'profile':e['profile'],'catalog_id':e['id'],'source_key':e['key'],
              'observation_id':row['observation_id'],'provider_record_id':row['source_record_id'],
              'status':None,'reason':None,'checked':None,'record_output':None}
    def owner_skip(reason, detail):
        result.update(status=SKIPPED, reason=detail, original_review=review_item(row, catalog_id=e['id'],
                      profile_id=f"ME-{e['profile']:02d}@1.1.0", job_id=receipt['job_id'],
                      reason=reason, detail=detail))
        return result
    specs = dict(stable_specs.get(e['key'],{}))
    # Bind reviewed settings to the exact original, and do not copy source
    # pointers, graph annotations, or attestation from another document.
    pin = specs.get('artifact_sha256')
    if multipass and e['profile']==1:
        from metadata_multipass import publisher_candidates
        refs=publisher_candidates(row)
        exact_url=True
        if not refs:
            return owner_skip('discovery_or_excerpt_only' if original_refs(row) else 'original_not_linked',
                              'no_exact_first_party_publisher_article_linked')
        if len(refs)>1:
            return owner_skip('ambiguous_original_binding','multiple_exact_publisher_article_artifacts')
    elif use_exact_committed_url:
        refs, exact_url = exact_committed_original_refs(row,e['profile'])
    else:
        refs, exact_url = preferred_original_refs(original_refs(row),e['profile']),False
    originals = artifact_candidates(row,paths,refs=refs)
    if pin and all(pair[2]!=pin for pair in originals):
        specs = {}
        pin = None
    if not originals:
        if not refs:
            return owner_skip('original_not_linked','no_committed_first_party_original_reference')
        result.update(status='not_run',reason='archived_original_not_staged')
        check = archive_check_item(row, refs=refs, catalog_id=e['id'],
                                   profile_id=f"ME-{e['profile']:02d}@1.1.0", job_id=receipt['job_id'])
        if check:
            result['archive_check'] = check
        return result
    if pin:
        originals = [pair for pair in originals if pair[2]==pin]
    if len(originals)>1 and e['key'] in {'people_rss','fred_alfred_series_and_vintages','openalex_scholarly_graph'}:
        if e['key']=='people_rss':
            direct=[o for o in originals if o[0].get('artifact_kind')=='publisher_document']
        elif e['key']=='fred_alfred_series_and_vintages':
            direct=[o for o in originals if '/series/observations?' in (o[0].get('source_url') or '')]
        else:
            direct=[o for o in originals if o[0].get('artifact_kind')=='openalex_work_metadata']
        if len(direct)==1:
            originals=direct
    if len(originals)>1:
        preferred_scope = {row.get('raw_sha256'), (row.get('payload') or {}).get('source_evidence',{}).get('sha256')
                           if isinstance((row.get('payload') or {}).get('source_evidence'),dict) else None}
        likely = [pair for pair in originals if pair[0].get('artifact_kind') in {'primary_document','full_text'}]
        match = [pair for pair in originals if pair[2] in preferred_scope or
                 pair[0].get('s3_uri')==row.get('raw_s3_uri')]
        if len(likely)==1 and e['profile'] not in DISCOVERY_ONLY:
            originals=likely
        elif len(match)==1:
            originals=match
    if len(originals)!=1:
        return owner_skip('ambiguous_original_binding','missing_or_ambiguous_bound_original')
    artifact,path,dg=originals[0]
    if path.stat().st_size>MAX_BYTES:
        result.update(status='not_run',reason='original_exceeds_sandbox_byte_budget')
        return result
    raw=path.read_bytes()
    if sha(raw)!=dg:
        return owner_skip('original_checksum_conflict','original_checksum_mismatch')
    native_format=detect(raw)
    if reason := evidence_replacement_reason(e['key'],e['profile'],raw,native_format,artifact):
        return owner_skip(reason,reason)
    original_url=(artifact.get('source_url') or '')
    from urllib.parse import urlsplit
    host=urlsplit(original_url).hostname or ''
    peer_host={'international_federation_of_robotics_world_robotics':'ifr.org',
               'japan_pmda':'pmda.go.jp','iea_pvps_solar_deployment_reports':'iea-pvps.org',
               'nist_robotics_documents':'nist.gov','nist_robotics_methods':'nist.gov'}
    match_host=peer_host.get(e['key'])
    known_native=match_host and (host==match_host or host.endswith('.'+match_host)) and native_format in {'html','pdf'}
    proven_direct_document = row.get('raw_completeness_status')=='complete' and (
        (artifact.get('artifact_kind') in {'full_text','primary_document'} and native_format not in {'json','gzip','unsupported'})
        or artifact.get('artifact_kind')=='publisher_document' and native_format=='html'
        or artifact.get('artifact_kind')=='provider_record' and known_native
        or exact_url and (
            e['profile'] in {2,8,9} and native_format in {'html','pdf'}
            or e['profile']==3 and native_format=='xml'
            or e['profile']==5 and native_format=='sec_submission')
        or e['key']=='market_source_169' and host=='hacker-news.firebaseio.com' and native_format=='json')
    specs['raw_source_url']=original_url
    if multipass and artifact.get('proof_route'):
        specs['_news_archive_proof']=artifact['proof_route']
    specs['record_context']=(row.get('payload') or {}).get('data')
    if e['key'] in {'nist_robotics_documents','nist_robotics_methods'} and native_format=='html' and known_native:
        specs['content_xpath']='//main | //*[@role="main"]'
    if e['profile'] in STRICT_ORIGINAL and not (specs.get('original_attested') or proven_direct_document):
        return owner_skip('original_identity_unverified','full_original_identity_not_reviewed')
    if specs.get('original_attested') or proven_direct_document:
        specs['original_attested']=True
    if e['profile']==5 and detect(raw)=='sec_submission':
        payload=row.get('payload',{})
        issuers=payload.get('issuer_rows',[])
        if issuers and payload.get('form'):
            specs['submission_identity']={'ciks':[str(i['cik']) for i in issuers if i.get('cik')],
              'accession':row['source_record_id'],'form':payload['form']}
    specs.update(profile_id=f"ME-{e['profile']:02d}@1.1.0",catalog_id=e['id'])
    if pdf_pages and not specs.get('reviewed_graph'):
        specs.update(max_pdf_text_pages=pdf_pages,pdf_table_page_budget=table_pages or pdf_pages)
        if fast_pdf:
            specs['pdfium_text_pages']=True
    if 'receipt_sha256' in receipt:
        result['input_provenance'] = 'verified_publication_receipt'
        manifest_sha, manifest_uri = receipt['receipt_sha256'],receipt.get('publication_receipt_uri')
    else:
        # Legacy local snapshots have the registered committed Parquet digest,
        # not a release receipt. Carry its true basis, never invent a receipt.
        result['input_provenance'] = 'retained_registered_parquet_checksum'
        manifest_sha,manifest_uri = receipt['sha256'],None
    meta={'catalog_id':e['id'],'source_key':e['key'],'dataset_key':row['dataset'],
          'provider_record_id':row['source_record_id'],'observation_id':row['observation_id'],
          'source_url':row.get('original_url') or row.get('source_url'),
          'committed_job_id':receipt['job_id'],'input_manifest_sha256':manifest_sha.removeprefix('sha256:'),
          'input_manifest_uri':manifest_uri,'collected_at':as_time(row.get('ingested_at'))}
    meta.update({k:as_time(row.get(k)) for k in DATES if k!='collected_at'})
    role= 'discovery' if e['profile'] in DISCOVERY_ONLY else 'original'
    if role=='discovery' and artifact.get('artifact_kind') in {'primary_document','full_text'}:
        result.update(status='not_run', reason='locally_staged_artifact_is_target_not_discovery_record')
        return result
    def timeout(signum, frame):
        raise RecordBudgetExceeded('sandbox record parser time budget')
    previous = None
    if parser_seconds:
        previous = signal.signal(signal.SIGALRM,timeout)
        signal.setitimer(signal.ITIMER_REAL,parser_seconds)
    try:
        out=process(meta,raw,specs,uri=artifact.get('s3_uri'),role=role,expected_sha=dg,nlp=nlp,multipass=multipass)
    except RecordBudgetExceeded:
        result.update(status='failed',reason='sandbox_record_parser_time_budget')
        return result
    finally:
        if parser_seconds:
            signal.setitimer(signal.ITIMER_REAL,0)
            signal.signal(signal.SIGALRM,previous)
    if out['processing_status']=='blocked' and (owner_block := blocked_reason(out['coverage_flags'])):
        return owner_skip(*owner_block)
    result['status']=out['processing_status']
    result['reason']=';'.join(out['coverage_flags']) or None
    evidence={x['evidence_id'] for x in out['evidence']}
    passed={
      'observation_identity':out['observation_id']==row['observation_id'],
      'raw_sha256':out['artifacts'][0]['sha256']==dg,
      'evidence_references':all(set(f['evidence_ids']) <= evidence for f in out['field_records']),
      'sandbox_publication':out['publication']['status']=='not_published',
    }
    if out['processing_status'] in {'processed_partial','intake_only'}:
        prov, = out.get('isic_assignment_evidence') or [{}]
        bound=bool(prov.get('evidence_ids')) and set(prov['evidence_ids'])<=evidence
        if out['isic_scope']=='source':
            passed['mapped_source_ISIC']=out['isic_section']==e['section'] and (
                out['isic_assignment_basis']=='configured_source_fallback' and out['isic_division'] is None)
            passed['typed_ISIC_provenance']=(bound and prov.get('kind')=='source_registry'
                and prov.get('catalog_id')==e['id'] and prov.get('source_key')==e['key']
                and prov.get('mapping_version')=='source-isic-fallbacks@1.0.0')
        else:
            passed['typed_ISIC_provenance']=bound and prov.get('kind') in ('document_text','native_field','entity_registry')
    result['checked']=passed
    result['record_output']=out
    return result


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--seed',default='optima-metadata-sampling-2026-12-01')
    p.add_argument('--per-source',type=int,default=20)
    p.add_argument('--handoff',action='append',type=Path,default=[])
    p.add_argument('--artifact-root',action='append',type=Path,default=[])
    p.add_argument('--selection-plan',type=Path)
    p.add_argument('--handoff-only',action='store_true')
    p.add_argument('--parser-seconds',type=float,default=0)
    p.add_argument('--pdf-pages',type=int,default=0)
    a=p.parse_args()
    if a.per_source<20:
        p.error('sample at least 20 per source')
    if not 0<=a.parser_seconds<=120:
        p.error('parser budget must be 0 to 120 seconds')
    a.output.mkdir(parents=True,exist_ok=False)
    outbox=a.output/'original-review.jsonl'
    outbox.touch(exist_ok=False)
    inventory=list(read_inventory())
    if len(inventory)!=269 or {e['profile'] for e in inventory}!=set(PROFILES):
        raise ValueError('unexpected catalogue coverage')
    stock,paths=local_stock(a.artifact_root,a.handoff,handoff_only=a.handoff_only)
    published=json.loads((ROOT/'state/metadata-publication-counts.athena.json').read_text())
    def write_sources(filename,data):
        with (a.output/filename).open('w',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
    selections=select_sources(inventory,stock,paths,published['sources'],prioritize_local=True)
    planned=select_sources(inventory,stock,paths,published['sources'],prioritize_local=False)
    if a.selection_plan:
        all_rows={e['id']:dict(e,saved_athena_rows=published['sources'].get(e['key'],{}).get('rows'),
                  shared_key=sum(x['key']==e['key'] for x in inventory)>1,
                  local_frozen_records=len(stock.get(e['key'],{})),
                  local_original_candidates=sum(bool(artifact_candidates(row,paths))
                     for row,_,_ in stock.get(e['key'],{}).values())) for e in inventory}
        with a.selection_plan.open(newline='') as f:
            requested=list(csv.DictReader(f))
        selections=[all_rows[r['id']] if r['id'] else
                    next(e for e in planned if e['profile']==int(r['profile']) and e['id'] is None)
                    for r in requested]
    write_sources('next-live-candidates.csv',planned)
    specs=json.loads(STOCK.read_text())
    journal=[]
    for e in selections:
        if not e['key']:
            e.update(selected=0,processed=0,blocked=0,missing=a.per_source, reason='only_one_catalogue_source_for_profile')
            continue
        candidates=list(stock.get(e['key'],{}).values()) if not e['shared_key'] else []
        # Random order within the retained snapshot, never within an unobserved live population.
        # Keep non-eligible rows in the audit rather than replacing them with easier cases.
        sample=sorted(candidates,key=lambda t:digest_record(
            a.seed,e['id'],t[0]['dataset']+'/'+t[0]['source_record_id']))[:a.per_source]
        runs=[]
        for row,rec,where in sample:
            result=run_record(e,row,rec,where,paths,specs,parser_seconds=a.parser_seconds,pdf_pages=a.pdf_pages)
            if item := result.get('original_review') or result.get('archive_check'):
                append_outbox(outbox,item)
            runs.append(result)
        journal.extend(runs)
        if a.handoff_only:
            print(f"{e['id']} {e['key']}: {dict(Counter(r['status'] for r in runs))}",flush=True)
        processed=sum(x['status'] in {'processed_partial','intake_only'} for x in runs)
        e.update(selected=len(sample),processed=processed,
                 blocked=len(sample)-processed,missing=a.per_source-processed,
                 reason=None if processed>=a.per_source else ('executed_source_shortfall' if a.handoff_only else 'live_collection_needs_authenticated_session'))
    write_sources('sources.csv',selections)
    record_counts=Counter(row['status'] for row in journal)
    checks=Counter()
    with (a.output/'observations.jsonl').open('w') as f:
        for row in journal:
            for check, result in (row['checked'] or {}).items():
                checks[(check,'pass' if result else 'fail')]+=1
            print(json.dumps(row,ensure_ascii=False,allow_nan=False),file=f)
    summary=dict(seed=a.seed,profile_count=len(PROFILES),target_source_slots=len(selections),
        target_observations=len(selections)*a.per_source,assigned_source_slots=sum(e['id'] is not None for e in selections),
        data_source_keys=len({e['key'] for e in selections if e['key']}),selected_local_observations=len(journal),
        per_source_target=a.per_source, retained_snapshot_is_not_live_population=True,
        athena_coverage_snapshot_as_of=published['as_of'],status_counts=dict(record_counts),
        checks={f'{k}:{v}':n for (k,v),n in sorted(checks.items())},
        completed_sources=sum(e['processed']>=a.per_source for e in selections),
        sources_with_any_processed=sum(e['processed']>0 for e in selections),
        inventory_sha256=sha(INVENTORY.read_bytes()))
    (a.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':
    main()
