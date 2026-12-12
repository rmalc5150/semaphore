"""Summarize coverage controls without reading or processing raw observations on t3."""
import csv,json,re,sys
from collections import Counter,defaultdict
from pathlib import Path

def issue(reason):
    if any(k in reason for k in ('discovery_or_excerpt','original_retrieval_not_attempted','no_admissible_full_text','retrieval_receipt_only')):return 'find_substantive_original'
    if any(k in reason for k in ('exceeds_sandbox_byte_budget','expanded_archive_budget_exceeded')):return 'bounded_large_file_reader'
    if any(k in reason for k in ('not_staged','no_staged_exact_original')):return 'check_archive_and_relay'
    if any(k in reason for k in ('ambiguous_bound_original','target_not_discovery','not_bound')):return 'fix_original_or_dataset_binding'
    if any(k in reason for k in ('unsupported_format','unreadable','dependency_missing','native_geospatial','dataset_header','delimited_headers','AttributeError')):return 'fix_profile_or_parser'
    if 'no_registered_source_contract' in reason:return 'configure_source_and_validate_original'
    return 'review_admission_proof'

def main(root):
    c=list(csv.DictReader((root/'source-coverage-live.csv').open(encoding='utf-8-sig')))
    m=defaultdict(Counter);a=defaultdict(list)
    for f in sorted(root.glob('fresh-*-holding.jsonl')):
        for ln in f.open():
            if not ln.strip():continue
            v=json.loads(ln)
            if cid:=v.get('catalogue_id'):m[cid][(v.get('reason') or 'not_reported').split(';')[0]]+=1
    br=root/'bridge-admission-audit.json';st=root/'bridge-staging-audit.json'
    if br.is_file() or st.is_file():
        for v in json.loads((br if br.is_file() else st).read_bytes()):a[v['catalogue_id']].append(v)
    report=[]
    for r in c:
        if int(r['fresh_committed'] or 0):continue
        cid=r['catalog_id'];top=m[cid].most_common(1); route=a[cid]
        reason=top[0][0] if top else r['trace_state']
        lane='alternate_committed_archive' if route else 'no_alternate_sample_route'
        if route and not top:
            reason=(max((v for z in route for v in z.get('faults',{}).items()),default=('alternate_original_readiness_pending',0),key=lambda v:v[1])[0] if br.is_file()
                    else route[0]['stage'])
        step=issue(reason)
        if step=='review_admission_proof' and r['trace_state']=='no_published_metadata_receipt_found' and not route:step='identify_committed_archive_or_original'
        state=r.get('configured_state')
        if state in {'owner_paused','access_layer'}:step='respect_existing_source_hold'
        report.append({'catalogue_id':cid,'source_key':r['source_key'],'source_name':r['name'],'catalogue_profile':r['profile'],
                       'source_state':state,'alternative_route':lane,'primary_observed_blocker':reason,'next_action':step,
                       'sample_scope_note':'A sampled blocker does not establish that all originals for this source are unavailable.'})
    with (root/'source-recovery-queue.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(report[0]));w.writeheader();w.writerows(report)
    print(json.dumps({'uncommitted_catalogue_rows':len(report),'ranked_next_actions':dict(Counter(r['next_action'] for r in report))},indent=2))
if __name__=='__main__':main(Path(sys.argv[1]))
