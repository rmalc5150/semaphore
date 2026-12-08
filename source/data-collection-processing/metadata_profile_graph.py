"""Evidence graph linkage for pre-reviewed original spans and parsed measurements."""
from collections import defaultdict
import re

from metadata_profile_native import cell

VERSION = 'metadata-evidence-graph@1.1.0'
EVENT_TYPE = re.compile(r'[a-z][a-z_]*(?:\.[a-z][a-z_]*)+')
CLAIM_TYPES = {'source_claim', 'documented_relation'}


def link(env, spec, prose, stable, valid_time):
    out = env.out
    review = spec.get('reviewed_graph') or {}
    if review and review.get('artifact_sha256') != env.artifact['sha256']:
        out['coverage_flags'].append('graph_review_artifact_mismatch')
        review = {}
    assertions, events, memberships, lineage = [], [], [], []
    observation_id = out['observation_id']
    version_id = out['observation_version_id']
    for m in out.get('measurements', []):
        aid = stable('assertion', version_id, 'reports_measurement', m['measurement_id'])
        assertions.append(dict(assertion_id=aid, subject_entity_id=None, predicate='reports_measurement',
            object_entity_id=None,literal_value=m['original_value'],measurement_id=m['measurement_id'],
            assertion_class='source_claim',known_at=out['available_at'],valid_from=None,valid_to=None,
            evidence_ids=m.get('evidence_ids') or [m['evidence_id']]))
    for rule in review.get('annotations', []):
        quote = rule.get('quote')
        if not isinstance(quote,str) or not quote:
            continue
        hits = [p for p in prose if p[0].count(quote)==1]
        if len(hits)!=1 or sum(p[0].count(quote) for p in prose)!=1:
            out['coverage_flags'].append('graph_review_quote_missing_or_ambiguous')
            continue
        text, kind, loc = hits[0]
        start = text.index(quote)
        eid = env.evidence(cell(None,kind,**{**loc,'extracted_char_start':start,'extracted_char_end':start+len(quote)}))
        evid = [eid]
        aid = None
        if predicate := rule.get('predicate'):
            value = rule.get('literal_value')
            classification = rule.get('assertion_class','source_claim')
            # This path records verbatim, attributable claims, not independent verification.
            # A documented entity-to-entity relation requires two exact verified links.
            verified = {l['entity_id'] for l in out['entity_links'] if l['registry_status']=='verified'}
            subject, obj = rule.get('subject_entity_id'), rule.get('object_entity_id')
            if classification in CLAIM_TYPES and isinstance(value,str) and value and value in quote and (
                    classification!='documented_relation' or subject in verified and obj in verified):
                aid = stable('assertion',version_id,predicate,eid)
                assertions.append(dict(assertion_id=aid,subject_entity_id=subject if subject in verified else None,
                    predicate=predicate,object_entity_id=obj if obj in verified else None,literal_value=value,
                    assertion_class=classification,known_at=out['available_at'],valid_from=None,valid_to=None,
                    evidence_ids=evid,quote_original=quote))
        event = rule.get('event')
        if isinstance(event,dict):
            typ, key, anchors = (event.get(k) for k in ('event_type','canonical_key','identity_anchors'))
            timing = valid_time(event.get('effective_at'))
            if typ and EVENT_TYPE.fullmatch(typ) and isinstance(key,list) and key and timing and (
                    isinstance(anchors,list) and len(anchors)>=2 and all(
                        isinstance(x,str) and x and x in quote for x in anchors)):
                event_id = stable('event',typ,key,timing)
                root = rule.get('provenance_root') or observation_id
                group = stable('corroboration_group',root)
                event_version = stable('event-observation-version',event_id,version_id,eid)
                events.append(dict(event_id=event_id,event_version_id=event_version,event_type=typ,
                    status='source_reported',occurred_at=None,effective_at=timing,participant_roles=[],
                    object_entity_id=None,evidence_ids=evid,observation_id=observation_id,
                    observation_version_id=version_id,corroboration_group_id=group,
                    known_at=out['available_at'],historically_eligible=bool(out['available_at'])))
                memberships.append(dict(event_id=event_id,relation_type='supported_by_observation',
                    target_event_id=None,observation_id=observation_id,corroboration_group_id=group,evidence_ids=evid))
                if aid:
                    lineage.append(dict(assertion_id=aid,corroboration_group_id=group,evidence_ids=evid))
    # Edges reference only emitted objects. A shared corroboration root says nothing
    # about whether the remaining reports are independently verified.
    for name,values in (('assertions',assertions),('events',events),('event_links',memberships)):
        ids = list(dict.fromkeys(e for x in values for e in x['evidence_ids']))
        env.assign(name,values,evidence=ids,method=VERSION,reason=None if values else 'no_reviewed_graph_assignment')
    if lineage:
        out['reviewed_assertion_event_lineage'] = lineage


def aggregate(rows, stable):
    observations, assertions, events, edges = {},{},defaultdict(dict),{}
    def visit(row):
        oid, vid = row['observation_id'],row['observation_version_id']
        refs = {r['evidence_id'] for r in row['evidence']}
        for child in row['child_observations']:
            visit(child)
        if row['processing_status'] not in ('processed_partial','intake_only'):
            return
        observations[vid] = {'observation_id':oid,'observation_version_id':vid,
                             'source_key':row['source_key'],'available_at':row['available_at']}
        for name,id_field,predicate in (('assertions','assertion_id','supports_assertion'),
                     ('events','event_id','supports_event'),('tables','table_id','contains_table'),
                     ('measurements','measurement_id','reports_measurement')):
            for item in row.get(name,[]):
                eid = item.get('evidence_id')
                eids = item.get('evidence_ids') or [eid]
                if not eids or not set(eids) <= refs:
                    raise ValueError('graph edge references nonexistent evidence in observation')
                target = item[id_field]
                edge_id = stable('evidence-edge',vid,predicate,target,eids)
                edges[edge_id] = dict(edge_id=edge_id,subject_id=vid,predicate=predicate,object_id=target,
                    observation_id=oid,evidence_ids=eids,known_at=row['available_at'])
                if name=='assertions':
                    assertions[target] = item
                if name=='events':
                    events[target][item['event_version_id']] = item
    for row in rows:
        visit(row)
    result = []
    for eid,version_map in sorted(events.items()):
        versions = [version_map[key] for key in sorted(version_map)]
        roots = sorted({v['corroboration_group_id'] for v in versions})
        result.append(dict(event_id=eid,event_type=versions[0]['event_type'],event_version_ids=sorted(version_map),
                           observations=versions,corroboration_group_ids=roots,independence_status='undetermined'))
    return dict(observation_versions=[observations[k] for k in sorted(observations)],
                assertions=[assertions[k] for k in sorted(assertions)],events=result,
                evidence_edges=[edges[k] for k in sorted(edges)])
