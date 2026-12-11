"""Scoped identity resolution and leak checks for the non-news sandbox on m7i."""
import argparse,csv,json,re,sys
from collections import Counter,defaultdict
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID
HOME=Path('/home/ec2-user/semiotic-run')
PREVIOUS=HOME/'non-news-uuid-mapping-review-2026-12-10'
sys.path.insert(0,str(PREVIOUS))
import registry_mapping_review_worker as rev
from registry_mapping_review_worker import WORKER,BOARD,jd,out,csv_out,sha,v1,r2,name_key
VERSION='scoped-issuer-listing-identity@1.0.0'

def variants(n):
    s=' '.join(n.casefold().split())
    return {s,s.rstrip(',. '),s.replace(',','').replace('.',''),name_key(n)}

def Sanofi_lookup(p):
    names=set(p['names']); check=names|set(p['negative_parent_names'])
    terms=sorted(set().union(*(variants(s) for s in check)))
    id_requests=p['linked_identifiers']
    ctr=defaultdict(list); rows=[]
    with v1.db().tx() as c:
        c.execute('START TRANSACTION READ ONLY')
        m=','.join(['%s']*len(terms))
        c.execute('SELECT n.name_id,n.name_original,n.known_at,n.review_status,n.evidence_uri,'
                  ' e.entity_id,e.entity_type,e.lifecycle_status,e.created_at FROM entity_names n FORCE INDEX(entity_names_lookup)'
                  ' STRAIGHT_JOIN entities e USING (entity_id) WHERE n.name_normalized IN ('+m+') LIMIT 1501',terms)
        got=c.fetchall()
        if len(got)>1500:raise ValueError('name search exceeded bound')
        keys={name_key(n) for n in check}
        for d in got:
            if name_key(d['name_original']) in keys:rows.append(rev.convert(d))
        for req in id_requests:
            space=req['registry_namespaces']; ident=req['value']
            if not space or not re.fullmatch('[A-Z0-9]{4,18}',ident):raise ValueError('unexpected authority identifier')
            c.execute('SELECT i.identifier_id,i.namespace,i.identifier_value,i.known_at,i.valid_from,i.valid_to,'
                      ' i.review_status,i.evidence_uri,i.source_observation_id,e.entity_id,e.entity_type,e.lifecycle_status,e.created_at'
                      ' FROM entity_identifiers i FORCE INDEX(entity_identifiers_lookup) STRAIGHT_JOIN entities e USING (entity_id)'
                      ' WHERE i.namespace IN ('+','.join(['%s']*len(space))+') AND i.identifier_value=%s LIMIT 1501',space+[ident])
            found=c.fetchall()
            if len(found)>1500:raise ValueError('id search exceeded bound')
            ctr[req['kind']]=[rev.convert(r) for r in found if r['identifier_value']==ident]
    positives=[r for r in rows if name_key(r['name_original']) in {name_key(n) for n in names} and r['review_status']!='rejected']
    negatives=[r for r in rows if name_key(r['name_original']) in {name_key(n) for n in p['negative_parent_names']} and r['review_status']!='rejected']
    return {'queries':{'names':sorted(names),'negative_parent_names':p['negative_parent_names'],'identifier_namespaces':id_requests},
            'exact_name_rows':positives,'parent_name_rows':negatives,'identifier_rows':dict(ctr)}

def collect(root):
    checked=jd(PREVIOUS/'verification-summary.json')
    if sha((PREVIOUS/'rds-read-only-snapshot.json').read_bytes())!=checked['checkpoint_sha256']:
        raise ValueError('prior verification snapshot changed')
    proven=rev.authority_from_archive()
    old=jd(PREVIOUS/'native-proof.json')
    if proven!=old:raise ValueError('sealed archive evidence changed')
    live=rev.get_registry(proven)
    _,cs=rev.candidate_summary(proven,live)
    s=Sanofi_lookup(jd(root/'market-identity-proofs.json')['sanofi'])
    out(root/'live-snapshot.json',{'read_at_utc':datetime.now(timezone.utc).isoformat(),'native':proven,'rds':live,
                                  'candidates':cs,'sanofi':s,'prior_reviewed_overlay_sha256':sha((PREVIOUS/'verified-mapping-overlay.json').read_bytes())})
    summary={'archive_controls_revalidated':len(proven),
             'exact_sanofi_name_uuids':sorted({r['entity_id'] for r in s['exact_name_rows']}),
             'parent_name_uuids':len({r['entity_id'] for r in s['parent_name_rows']}),
             'sanofi_exact_authority_identifier_uuid_counts':{k:len({r['entity_id'] for r in rows if r['review_status']!='rejected'})
                                                                  for k,rows in s['identifier_rows'].items()},
             'names_and_identifiers_checked':s['queries']}
    out(root/'lookup-summary.json',summary)
    print(json.dumps(summary),flush=True)


def checked_inputs(root):
    p={'worker':Path(__file__),'resolver':Path(__file__).with_name('semiotic_typed_identity.py'),
       'reviewed_cases':root/'test-cases.json','market_proofs':root/'market-identity-proofs.json',
       'live':root/'live-snapshot.json','prior_review':PREVIOUS/'verified-mapping-overlay.json'}
    return {n:sha(v.read_bytes()) for n,v in p.items()}

def freeze(root):
    sources=checked_inputs(root)
    tests=jd(root/'test-cases.json')
    s=jd(root/'live-snapshot.json')
    keys={a['namespace']+'|'+a['external_id'] for a in s['native']}
    assert keys==tests['archived_review_expected'].keys()
    assert len({a['id'] for a in tests['extra']})==len(tests['extra'])
    if (root/'freeze.json').is_file():
        f=jd(root/'freeze.json')
        if f['inputs_sha256']!=sources:raise ValueError('test inputs already frozen')
    else:
        f={'worker':WORKER,'version':VERSION,'known_at_utc':datetime.now(timezone.utc).isoformat(),
           'inputs_sha256':sources,'mode':'pinned controls and sourced sandbox operational readback'}
        out(root/'freeze.json',f)
    print(json.dumps({'archived_controls':len(s['native']),'extra_case_count':len(tests['extra']),
                      'assertions_expected':2*len(s['native'])+len(tests['extra']),'known_at_utc':f['known_at_utc']}),flush=True)

def assert_links(fr,defs):
    got=set()
    for edge in fr:
        key=(edge['source'],edge['relation'],edge['target'])
        if key in got or edge['source']==edge['target'] or not edge['evidence_url']:
            raise ValueError('malformed typed relation')
        got.add(key)
        ty=(defs[edge['source']]['type'],defs[edge['target']]['type'])
        expected={'listed_instrument':('financial_listing','financial_instrument'),
                  'represents_underlying_security':('financial_instrument','financial_instrument'),
                  'issued_by':('financial_instrument','organization'),
                  'underlying_issuer':('financial_instrument','organization')}[edge['relation']]
        if ty!=expected:raise ValueError('edge crossed wrong entity scope')

def bundle_and_graph(root):
    from semiotic_typed_identity import valid_isin
    f=jd(root/'freeze.json');ts=f['known_at_utc']
    live=jd(root/'live-snapshot.json')
    prior=jd(PREVIOUS/'verified-mapping-overlay.json')
    if f['inputs_sha256']['prior_review']!=live['prior_reviewed_overlay_sha256']:raise ValueError('prior review differs from collection')
    evidence=jd(root/'market-identity-proofs.json')
    bound=defaultdict(list);external={};blocked=[];ls=[];securities={};node={};edges=[]
    def put_node(key,t,rec):
        p={'key':key,'type':t,**rec}
        if key in node and node[key]!=p:raise ValueError('ambiguous graph node')
        node[key]=p
    def edge(a,k,b,u):
        edges.append({'source':a,'relation':k,'target':b,'evidence_url':u,'known_at':ts,'scope':'sandbox_review_only'})
    def source_bind(k,uid,names,known,url,mode):
        cs=[r for r in live['candidates'] if r['external_key']==k]
        chosen=[r for r in cs if r['candidate_uuid']==uid]
        matching={r['entity_id'] for r in live['rds']['identifiers'].get(k,[]) if r['review_status']!='rejected'}
        if len(chosen)!=1 or matching!={uid}:
            raise ValueError('exact external ID no longer binds one UUID '+k)
        r=chosen[0]
        if not r['exact_name_rows'] or r['competing_same_namespace_values'] or r['entity_type']!='organization' or r['lifecycle'] not in {'active','provisional'}:
            raise ValueError('candidate changed grain, identity or lifecycle '+k)
        bound[k].append({'registry_uuid':uid,'names':names,'known_at':known,'review_status':'verified_in_sandbox',
                         'authority_url':url,'basis':mode,'rds_lifecycle_observed':r['lifecycle']})
    for b in prior['mappings']:
        source_bind(b['external_key'],b['canonical_test_uuid'],[b['legal_name']],b['verified_mapping_known_at'],
                    b['corroboration_url'],'previous_exact_cik_review')
    annex={r['issuer_cik']:r for r in evidence['listings']}
    holds={r['external_key']:r for r in prior['holds']}
    for cik,spec in annex.items():
        k='CIK|'+cik;hold=holds[k];uid=hold['exact_identifier_side_uuid']
        legacy=hold['other_registry_uuids']
        proof=hold['listing_evidence']
        if len(legacy)!=1 or set(legacy)!=set(proof['supported_registry_candidate_uuids']):
            raise ValueError('listing-wrapper record no longer attributable')
        olduid=legacy[0];records=live['rds']['candidate_registry_rows'].get(olduid,[])
        current=[r for r in live['candidates'] if r['external_key']==k and r['candidate_uuid']==olduid]
        matches=[r for r in records if r.get('namespace')=='EODHD_ISSUER' and r.get('identifier_value')==spec['provider_key'] and r['review_status']!='rejected']
        ciks=[r for r in records if r.get('namespace','').upper() in {'CIK','SEC_CIK','LEI'} and r['review_status']!='rejected']
        if not matches or ciks or not current or olduid==uid:
            raise ValueError('legacy listing wrapper needs new owner reconciliation')
        if any(q['candidate_uuid'] not in {uid,olduid} for q in live['candidates'] if q['external_key']==k and q['exact_name_rows']):
            raise ValueError('unreviewed new same-name issuer candidate')
        if urlsplit(spec['evidence_url']).hostname not in {'finservices.b3.com.br','www.bmv.com.mx'}:
            raise ValueError('bad exchange proof source')
        if not valid_isin(spec['listed_isin']) or (spec.get('underlying_isin') and not valid_isin(spec['underlying_isin'])):
            raise ValueError('bad instrument checksum')
        names=[hold['legal_name']]
        source_bind(k,uid,names,ts,hold['corroboration_url'],'issuer_cik_after_separating_exchange_listing')
        blocked.append(name_key(hold['legal_name']))
        ck='entity:'+uid;lk=spec['listing_key'];sk='instrument:ISIN|'+spec['listed_isin']
        put_node(ck,'organization',{'registry_uuid':uid,'name':hold['legal_name'],'external_id':k,'known_at':ts})
        put_node(lk,'financial_listing',{'registry_uuid':None,'symbol':spec['display_symbol'],'exchange':spec['exchange'],'known_at':ts})
        put_node(sk,'financial_instrument',{'registry_uuid':None,'isin':spec['listed_isin'],'instrument_kind':spec['instrument_kind'],'known_at':ts})
        securities['ISIN|'+spec['listed_isin']]={'known_at':ts,'instrument_kind':spec['instrument_kind'],'evidence_url':spec['evidence_url']}
        ls.append({'exchange':spec['exchange'],'aliases':spec['aliases'],'listing_key':lk,'instrument_key':sk,
                   'known_at':ts,'evidence_url':spec['evidence_url'],'provider_key':spec['provider_key'],
                   'legacy_registry_row_for_audit_not_resolution':olduid})
        edge(lk,'listed_instrument',sk,spec['evidence_url'])
        if underlying:=spec.get('underlying_isin'):
            uk='instrument:ISIN|'+underlying
            put_node(uk,'financial_instrument',{'registry_uuid':None,'isin':underlying,'instrument_kind':'common_equity','known_at':ts})
            securities['ISIN|'+underlying]={'known_at':ts,'instrument_kind':'common_equity','evidence_url':spec['evidence_url']}
            edge(sk,'represents_underlying_security',uk,spec['evidence_url'])
            edge(uk,'issued_by',ck,spec['evidence_url'])
        else:
            u=spec['issuer_instrument_evidence_url']
            if urlsplit(u).hostname!='www.sec.gov':raise ValueError('bad issuer corroboration source')
            edge(sk,'underlying_issuer',ck,u)
    sanofi=evidence['sanofi'];u='UEI|'+sanofi['uei'];s=live['sanofi']
    # Explicitly re-audit the no-binding assumption rather than inferring it from
    # the test expectation. A new scoped candidate would require its own review.
    relevant_ids={r['entity_id'] for rows in s['identifier_rows'].values() for r in rows if r['review_status']!='rejected'}
    aliases={r['entity_id'] for r in s['exact_name_rows']}
    if relevant_ids or aliases:
        raise ValueError('new exact Sanofi identifier/name candidate, adjudication is required before running the frozen cases')
    if u not in holds or holds[u]['status']!='external_id_verified_registry_uuid_missing' or not any(
       a['namespace']+'|'+a['external_id']==u and name_key(a['native_name'])==name_key('Sanofi Pasteur Inc.')
       for a in live['native']):
        raise ValueError('Sanofi original evidence missing or changed')
    external[u]={'known_at':ts,'names':sanofi['names'],'evidence':sanofi['identity_refs'],
                 'basis':'exact_award_uei_and_authoritative_legal_name_history','registry_uuid':None}
    put_node('external:UEI|'+sanofi['uei'],'organization',{'registry_uuid':None,'external_id':u,'known_at':ts,'scope':'sandbox_external_only_input'})
    assert_links(edges,node)
    obj={'scope':'sandbox_only','issuer_uuid_promotions':0,'organizations':dict(bound),'external_only':external,
         'hold_promotion_on_legacy_listing_records':True,'blocked_issuer_name_aliases':sorted(blocked),
         'listings':ls,'instruments':securities}
    graph={'schema_version':'typed-identity-sandbox@1.0.0','known_at_utc':ts,'nodes':list(node.values()),'edges':edges,
           'scope':'fixture_projection_only_no_rds_or_athena_writes'}
    return obj,graph

def run(root):
    from copy import deepcopy
    from semiotic_typed_identity import resolve
    frozen=jd(root/'freeze.json')
    if checked_inputs(root)!=frozen['inputs_sha256']:raise ValueError('input changed after freeze')
    known=frozen['known_at_utc']; old='2026-11-09T23:30:00+00:00'
    s=jd(root/'live-snapshot.json');plan=jd(root/'test-cases.json')
    bindings,graph=bundle_and_graph(root)
    rs=[]
    def execute(c,cl,cutoff,request,exp,changed=None,original=None):
        got=resolve({**request,'as_of':cutoff},changed or bindings)
        want={k:exp.get(k) for k in ('status','node_key','registry_uuid','external_id') if k in exp}
        take={k:got[k] for k in want}
        rs.append({'test_case':c,'group':cl,'as_of_utc':cutoff,'source_observation_id':original,
            'selector':request['kind'],'requested_entity_type':request.get('entity_type'),
            'namespace':request.get('namespace'),'identifier_or_ticker':request.get('value'),'venue':request.get('exchange'),
            'surface_text':request.get('name'),'expected_status':exp['status'],'actual_status':got['status'],
            'expected_uuid':exp.get('registry_uuid'),'actual_uuid':got['registry_uuid'],
            'expected_node_key':exp.get('node_key'),'actual_node_key':got['node_key'],
            'external_identifier_retained':got['external_id'],'passed':take==want})
    test_uid=lambda u: {'status':'linked_issuer_uuid','node_key':'entity:'+u,'registry_uuid':u}
    blank=lambda s,ext=None: {'status':s,'node_key':None,'registry_uuid':None,**({'external_id':ext} if ext else {})}
    for i,a in enumerate(s['native'],1):
        k=a['namespace']+'|'+a['external_id']
        request={'kind':'issuer_id','entity_type':'organization','namespace':a['namespace'],
                 'value':a['external_id'],'name':a['mention'],'anchored_native_identifier':True}
        execute(f'archive-{i:02d}-original-cutoff','originals_historical',a['archive_as_of_utc'],request,
                blank('not_yet_eligible',k),original=a['observation_id'])
        uuid=plan['archived_review_expected'][k]
        expected=test_uid(uuid) if uuid else blank('verified_external_identifier_only',k)
        execute(f'archive-{i:02d}-review-cutoff','originals_reviewed',known,request,expected,original=a['observation_id'])
    for item in plan['extra']:
        lookup={'as_now':known,'historical':old,'no_cutoff':None}
        req={'anchored_native_identifier':True,**item['request']}
        altered=None
        if mutate:=item.get('synthetic'):
            if mutate!='second_verified_cik_uuid':raise ValueError('unknown hard-negative fixture')
            altered=deepcopy(bindings)
            k=req['namespace']+'|'+req['value']
            conflict=next(iter(altered['organizations']['CIK|0001689958']))['registry_uuid']
            first=altered['organizations'][k][0]
            assert first['registry_uuid']!=conflict
            altered['organizations'][k].append({**first,'registry_uuid':conflict})
        execute(item['id'],item['group'],lookup[item.get('clock','as_now')],req,item['expected'],altered)
    n=len(rs);fail=[r['test_case'] for r in rs if not r['passed']]
    counts=Counter(r['group'] for r in rs)
    graph_nodes={q['key']:q for q in graph['nodes']}
    knownat=r2.utc(known);clock_history=max(r2.utc(a['archive_as_of_utc']) for a in s['native'])
    eligible_edges=sum(r2.utc(e['known_at'])<=clock_history for e in graph['edges'])
    registered={r['entity_id'] for a in s['rds']['identifiers'].values() for r in a}
    assert all(not r['actual_uuid'] or r['actual_uuid'] in registered for r in rs)
    assert all(not p['registry_uuid'] or p['registry_uuid'] in registered for p in graph['nodes'])
    assert all(not q['registry_uuid'] for q in graph['nodes'] if q['type'] in {'financial_listing','financial_instrument'})
    assert eligible_edges==0
    assert sum(r['type']=='financial_listing' for r in graph['nodes'])==2
    assert {r['relation'] for r in graph['edges']}=={'listed_instrument','represents_underlying_security','issued_by','underlying_issuer'}
    csv_out(root/'case-results.csv',rs,list(rs[0]))
    out(root/'typed-evidence-graph.json',graph);out(root/'sandbox-bindings.json',bindings)
    summary={'worker':WORKER,'version':VERSION,'review_known_at':known,'cases':n,'passed':n-len(fail),'failures':fail,'cases_by_group':dict(counts),
        'distinct_originals':len(s['native']),'historical_original_uuid_links':sum(bool(r['actual_uuid']) for r in rs if r['group']=='originals_historical'),
        'post_review_original_uuid_links':sum(bool(r['actual_uuid']) for r in rs if r['group']=='originals_reviewed'),
        'post_review_original_uei_only':sum(r['actual_status']=='verified_external_identifier_only' for r in rs if r['group']=='originals_reviewed'),
        'typed_graph_nodes':len(graph['nodes']),'typed_graph_edges':len(graph['edges']),'typed_graph_edges_at_original_archive_cutoffs':eligible_edges,
        'uuid_created':0,'uuid_merged':0,'rds_writes':0,'athena_writes':0,'larger_test_started':False}
    out(root/'test-summary.json',summary)
    rep=['# Sandbox identity-resolution test','',
         f"m7i checked {n} frozen cases and passed {summary['passed']}. The cases cover exact source IDs, reviewed listing chains and targeted boundary checks. This is an integration test on known controls, not a population accuracy estimate.",'',
         f"- Re-read {len(s['native'])} exact committed originals. At their archive cutoffs there were no links from the new review. At the review cutoff, {summary['post_review_original_uuid_links']} linked to existing issuer UUIDs and one remained UEI-only.",
         '- The expanded live RDS search covered five authoritative Sanofi names plus UEI, CAGE and West Virginia registration. None returned a matching Sanofi Pasteur / Sanofi Vaccines US UUID in the searched namespaces. The parent search did return registry rows, and the resolver did not use them as a substitute.',
         '- Ascendis Pharma and Canon resolve by CIK to their existing issuer UUIDs. B3 A1SN34 and BMV CAJ N resolve to different, exchange-scoped listing keys. The instruments are separate ISIN keys. The legacy EODHD organization UUIDs were not reused as listing UUIDs.',
         '- The typed graph contains the reviewed listing-to-instrument relations and source-backed underlying issuer relations. It does not assert current trading status. All of its new edges are excluded from the historical cutoffs.',
         '- Hard negatives cover both same-name issuer/listing collisions, adjacent fund series, a wrong venue, missing venue, conflicting verified UUIDs, wrong entity type and identifier scope, the parent-company name, missing time and unanchored identifiers.',
         '- No UUIDs were made or merged. RDS and Athena were not written, and the larger sandbox job was not started.',
         '',
         '[Case results](case-results.csv) · [Typed graph](typed-evidence-graph.json) · [Sandbox bindings](sandbox-bindings.json)']
    (root/'README.md').write_text('\n'.join(rep)+'\n')
    print(json.dumps(summary),flush=True)
    if fail:raise SystemExit('identity test failed: '+','.join(fail))
def main():
    p=argparse.ArgumentParser();p.add_argument('step',choices=('collect','freeze','run'));p.add_argument('root',type=Path)
    a=p.parse_args()
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('not m7i')
    globals()[a.step](a.root)
if __name__=='__main__':main()
