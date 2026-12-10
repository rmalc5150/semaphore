"""Contract v1.1.0 sandbox runner for committed inputs and archived provider originals."""
from argparse import ArgumentParser
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import uuid5, NAMESPACE_URL

from metadata_original_review import (append_outbox, archive_check_item, blocked_reason, evidence_replacement_reason,
                                      original_refs, preferred_original_refs, review_item)
from metadata_profile_native import Blocked, MAX_BYTES, archive_kind, cell, detect, read, zip_members, zip_manifest
from semiotic_sectors import native_industry_pair
from metadata_profile_tables import extract_tables
from metadata_profile_graph import aggregate, link as link_graph
from metadata_profile_inventory import resolve
from metadata_profile_source_fields import (VERSION as SOURCE_MAP_VERSION, add_native_fields, bis_csv_header,
                                          csv_adapter, ilostat_rds, json_adapter, mlperf_blob, survey_header, unwrap)

ROOT = Path(__file__).resolve().parent
CONTRACT = ROOT / 'docs/metadata-processing-profile-contract.md'
VERSION = '1.1.0'
DEFAULT_VERSION = 'metadata-fallbacks@1.1.0'
PROFILE = re.compile(r'ME-(\d{2})@1\.1\.0')
ALLOWED = {
    1:'html', 2:'html pdf', 3:'xml', 4:'json xml delimited', 5:'sec_submission',
    6:'xml json', 7:'xml json pdf html delimited', 8:'pdf', 9:'html',
    10:'xml json html pdf', 11:'xml json', 12:'json delimited xml', 13:'xml delimited json',
    14:'json xml', 15:'delimited', 16:'xlsx', 17:'zip', 18:'json',
    19:'json xml delimited', 20:'json xml delimited xlsx', 21:'json xml pdf html',
    22:'json html', 23:'json xml html', 24:'delimited json', 25:'json xml delimited',
    26:'warc', 27:'zip xlsx xml json pdf html delimited sec_submission warc',
}
STRICT_ORIGINAL = {1, 2, 3, 5, 8, 9, 22}
DISCOVERY_ONLY = {4, 19}
CONTAINERS = {17, 26, 27}
DISPATCH = {'pdf':8, 'html':9, 'json':14, 'delimited':15, 'xlsx':16, 'zip':17, 'warc':26}
FULL_CONTEXT = {1, 2, 3, 5, 7, 8, 9, 10, 11, 14, 15, 16, 20, 22, 23, 24, 25}
NATIVE_CONTEXT = {6:'QP', 12:'QPF', 13:'QPF', 18:'QPF', 21:'PR', 4:'PR', 19:'PR'}
CONTEXT = dict(A='activity_stages', C='action_conditions', F='expectations',
               S='expressed_positions', R='relationship_details', Q='measurement_comparisons',
               P='claim_lineage')
CONTEXT_REQUIRED = {
    'activity_stages': ('stage_original', 'activity_text'),
    'action_conditions': ('factor_text', 'affected_action_text', 'direction'),
    'expectations': ('expectation_kind', 'forecast_text'),
    'expressed_positions': ('position_kind', 'target_text'),
    'relationship_details': ('assertion_id', 'relationship_status'),
    'measurement_comparisons': ('measurement_id', 'comparison_type'),
    'claim_lineage': ('assertion_id', 'lineage_type'),
    'commitments': ('action_text', 'commitment_kind', 'commitment_status'),
    'setbacks': ('affected_object_text', 'reference_text', 'setback_kind', 'setback_status'),
}
CHOICES = {
    'stage_code': 'research evaluation pilot deployment expansion retirement',
    'direction': 'enabling inhibiting',
    'condition_status': 'required available unavailable conditional',
    'resolution_status': 'unresolved partially_resolved resolved',
    'expectation_kind': 'guidance forecast consensus qualitative_expectation',
    'position_kind': 'stance preference',
    'stance': 'support oppose neutral mixed',
    'relationship_status': 'proposed announced active suspended terminated expired',
    'comparison_type': 'year_over_year period_over_period versus_guidance versus_consensus versus_target other',
    'comparability_status': 'source_reported_comparable deterministically_checked not_comparable undetermined',
    'lineage_type': 'direct_statement attributed_statement republication quotation aggregation deterministic_derivation',
    'independence_status': 'documented_common_origin documented_separate_basis undetermined',
    'commitment_kind': 'pledge adopted_plan binding_obligation',
    'commitment_status': 'announced conditional reaffirmed revised withdrawn reported_fulfilled',
    'setback_kind': 'delay cancellation missed_target reduced_scope rejection failure disruption',
    'setback_status': 'reported ongoing resolved',
}
CONTEXT_CORE = ('context_record_id context_record_version_id record_kind observation_id assertion_ids[] '
                'known_at valid_from valid_to vocabulary_version evidence_ids[]').split()
DATES = ('source_published_at source_updated_at event_at effective_at period_start period_end '
         'collected_at available_at release_vintage_at').split()
REGISTRY_TYPES = {'CIK': ('organization', 'company'), 'LEI': ('organization', None),
                  'ClinicalTrials.gov': ('study', 'clinical_trial'), 'IMO': ('physical_asset', 'vessel')}
NATIVE_BUILTINS = {
    1: {'article_id':'article:id', 'byline_original':'author', 'publisher_section':'article:section'},
    2: {'release_id':'release:id'}, 8: {'page_count':'page_count'},
    9: {'canonical_url':'canonical'}, 15: {key:f'@{key}' for key in
         ('delimiter','column_names','header_row','logical_row_number')},
    16: {key:f'@{key}' for key in ('sheet_name','sheet_index','cell_refs')},
}


def json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return sha256(value).hexdigest()


def stable(kind, *parts):
    return str(uuid5(NAMESPACE_URL, 'optima:metadata-profile:' + kind + ':' + json_bytes(parts).decode()))


def fields(value):
    return tuple(t.strip() for t in value.split(', ') if t.strip())


def load_contract():
    doc = CONTRACT.read_text()
    rows, names = {}, {}
    for line in doc.splitlines():
        if m := re.match(r'^\| \*\*(ME-\d{2}@1\.1\.0)\*\* ([^|]+) \|[^|]+\| ([^|]+) \| (.*) \|$', line):
            number = int(PROFILE.fullmatch(m[1])[1])
            names[number] = m[2].strip()
            rows[number] = (m[3].strip(), {k: fields(v) for k, v in re.findall(r'`(\w+)\.\{([^}]+)\}`', m[4])})
    if set(rows) != set(ALLOWED):
        raise ValueError('contract profile list changed')
    cfields = {}
    for name in CONTEXT.values():
        m = re.search(rf'`{name}\[\]\.\{{([^}}]+)\}}`', doc)
        if not m:
            raise ValueError(f'contract missing {name}')
        cfields[name] = fields(m[1]) + tuple(k for k in CONTEXT_CORE if k not in fields(m[1]))
    for key in ('commitments', 'setbacks'):
        row = next(line for line in doc.splitlines() if line.startswith(f'| `{key}[]` |'))
        cfields[key] = tuple(re.findall(r'`([^\x60]+)`', row.split('|')[2]))
    return rows, names, cfields


PROFILES, NAMES, CONTEXT_FIELDS = load_contract()


def canonical(token):
    return token.removesuffix('[]')


def absent(token):
    return [] if token.endswith('[]') else None


def present(value):
    return value is not None and value != '' and value != [] and value != {}


def valid_time(value):
    if not isinstance(value, str):
        return None
    try:
        if re.fullmatch(r'\d{4}(?:-\d{2})?(?:-\d{2})?', value):
            datetime.fromisoformat((value + '-01-01')[:10] if len(value) == 4 else
                                   (value + '-01')[:10] if len(value) == 7 else value)
            return value
        dt = datetime.fromisoformat(value)
        return value if dt.tzinfo is not None else None
    except ValueError:
        return None


def earlier(value, cutoff):
    if not valid_time(value) or not valid_time(cutoff):
        return False
    if len(value) > 10 and len(cutoff) > 10:
        return datetime.fromisoformat(value) < datetime.fromisoformat(cutoff)
    return value[:10] < cutoff[:10]


class Envelope:
    def __init__(self, metadata, profile_id, raw, uri, role, fmt, *, parent=None, member=None):
        actual = digest(raw)
        self.artifact = {'artifact_id': stable('artifact', actual, member, parent), 'sha256': actual,
                         'uri': uri, 'media_type': fmt, 'byte_size': len(raw), 'role': role,
                         'parent_artifact_id': parent, 'member_path': member, 'completeness_status': 'unknown'}
        required = ('catalog_id', 'source_key', 'dataset_key', 'provider_record_id', 'committed_job_id', 'input_manifest_sha256')
        if any(not isinstance(metadata.get(k), str) or not metadata[k] for k in required):
            raise ValueError('missing committed observation identity or provenance')
        if not re.fullmatch(r'[0-9a-f]{64}', metadata['input_manifest_sha256']):
            raise ValueError('invalid input manifest checksum')
        identity = metadata.get('observation_id') or stable('observation', *(metadata[key] for key in required[0:4]))
        version = stable('version', identity, actual, profile_id)
        self.out = {'observation_id': identity, 'observation_version_id': version,
                    'artifacts':[self.artifact], 'evidence':[], 'field_records':[],
                    'child_observations':[], 'coverage_flags':[]}
        self.keys = {}
        manifest = self.evidence(cell(None, 'committed_manifest', path='/'))
        whole = self.evidence(cell(None, 'artifact', path='/'))
        for key in (*required, 'source_type', 'source_url', 'publisher_name', 'input_manifest_uri', *DATES):
            value = metadata.get(key)
            if key in DATES:
                value = valid_time(value)
            self.assign(key, value, evidence=[manifest] if present(value) else [],
                        method='committed_metadata', reason='not_reported' if value is None else None)
        for key, value in {'metadata_profile_id':profile_id, 'parser_id':fmt, 'parser_version':VERSION,
                           'evidence_type':role, 'observation_id':identity, 'observation_version_id':version}.items():
            self.assign(key, value, status='deterministically_derived', evidence=[whole], method='runner')

    def evidence(self, item):
        _, kind, locator = item
        if kind not in {'artifact','committed_manifest','source_registry','source_routing_policy','entity_registry','verified_source_profile'}:
            locator={**getattr(self,'member_locator',{}),**locator}
        aid = self.artifact['artifact_id']
        if kind in {'source_registry','entity_registry','source_routing_policy'}:
            uri=locator.get('reference') or locator.get('version')
            checksum=locator.get('inventory_sha256')
            aid=stable('reference_artifact',kind,uri,checksum)
            if not any(a['artifact_id']==aid for a in self.out['artifacts']):
                self.out['artifacts'].append({'artifact_id':aid,'sha256':checksum,'uri':uri,'media_type':kind,
                    'byte_size':None,'role':'classification_reference',
                    'parent_artifact_id':None,'member_path':None,'completeness_status':'reference_only'})
        eid = stable('evidence', aid, kind, locator)
        if eid not in self.keys:
            self.keys[eid] = 1
            self.out['evidence'].append({'evidence_id':eid, 'artifact_id':aid,
                                         'locator_type':kind, 'locator':locator})
        return eid

    def assign(self, path, value, *, status=None, method='native_parser', evidence=(), reason=None):
        status = status or ('source_reported' if present(value) else 'missing')
        if status in {'source_reported', 'deterministically_derived', 'model_candidate'} and not evidence:
            raise ValueError(f'assignment without evidence: {path}')
        if '.' in path:
            group, key = path.rsplit('.', 1)
            self.out.setdefault(group, {})[key] = value
        else:
            self.out[path] = value
        self.out['field_records'].append({'observation_id':self.out['observation_id'], 'field_path':path,
            'value':value, 'status':status, 'method':method, 'method_version':VERSION,
            'confidence':None, 'confidence_basis':None, 'evidence_ids':list(evidence), 'reason_code':reason})

    def finish(self, status, reason=None):
        flags = self.out['coverage_flags']
        if reason and reason not in flags:
            flags.append(reason)
        if status in {'processed_partial', 'intake_only'}:
            self.assign('processed_at', datetime.now(timezone.utc).isoformat(),
                        status='deterministically_derived', evidence=[self.evidence(cell(None,'artifact',path='/'))],
                        method='runner')
        self.out['processing_status'] = status
        self.out['publication'] = {'status':'not_published', 'release_id':None,
                                   'manifest_uri':None, 'committed_at':None, 'athena_verification_id':None}
        for name in ('missing', 'failed'):
            self.out[name + '_field_paths'] = sorted({r['field_path'] for r in self.out['field_records']
                                                       if r['status'] == name})
        return self.out


def mapped(env, group, tokens, source, selectors):
    for token in tokens:
        key = canonical(token)
        item = source.get(selectors[key]) if key in selectors else None
        value = item[0] if item else None
        if isinstance(value, (date, datetime)):
            value = value.isoformat()
        if present(value) and (not token.endswith('[]') or isinstance(value, list)):
            env.assign(f'{group}.{key}', value, evidence=[env.evidence(item)])
        else:
            env.assign(f'{group}.{key}', absent(token),
                       reason='not_reported' if not present(value) else 'native_value_shape_mismatch')


def geography(env, source, spec):
    loc = spec.get('verified_publisher_geography')
    if loc and loc.get('reference') and re.fullmatch('[A-Z]{2}', loc.get('country_code', '')):
        eid = env.evidence(cell(None, 'verified_source_profile', reference=loc['reference']))
        value = {k:loc.get(k) for k in ('country_code','region_code')}
        value.update(basis='verified_source_profile', evidence_id=eid)
        env.assign('publisher_geography', value, evidence=[eid])
    else:
        env.assign('publisher_geography', None, reason='publisher_location_unverified')
    for key in ('geographic_coverage', 'population_coverage'):
        vals, evidence = [], []
        for rule in spec.get(key, []):
            item = source.get(rule.get('pointer'))
            if item and isinstance(item[0], str) and item[0].strip() and rule.get('role'):
                eid = env.evidence(item)
                entry = {'role':rule['role'], 'name' if key == 'geographic_coverage' else 'label':item[0],
                         'evidence_id':eid}
                vals.append(entry)
                evidence.append(eid)
        env.assign(key, vals, evidence=evidence, reason=None if vals else 'not_reported')


def identifiers(env, source, spec, registry):
    ids, mentions, links = [], [], []
    for rule in spec.get('identifiers', []):
        item = source.get(rule.get('pointer'))
        ns = rule.get('namespace')
        if not item or ns not in REGISTRY_TYPES or not isinstance(item[0], str):
            continue
        value = item[0].strip()
        pattern = {'CIK':r'[0-9]{1,10}', 'LEI':r'[A-Z0-9]{20}',
                   'ClinicalTrials.gov':r'NCT[0-9]{8}', 'IMO':r'[0-9]{7}'}[ns]
        if not re.fullmatch(pattern, value) or value.isdigit() and int(value) == 0:
            continue
        if ns == 'CIK':
            value = value.zfill(10)
        eid = env.evidence(item)
        typ, subtype = REGISTRY_TYPES[ns]
        kind = rule.get('role', 'identified_entity')
        ids.append(dict(namespace=ns, value=value, role=kind, evidence_id=eid))
        mid = stable('mention', env.out['observation_id'], ns, value, kind)
        mentions.append(dict(mention_id=mid, surface_text=item[0], entity_type=typ,
                             entity_subtype=subtype, role=kind, evidence_id=eid))
        entity = registry.get(ns + ':' + value, {})
        verified = (entity.get('verified') is True and entity.get('entity_type') == typ and entity.get('entity_id'))
        if verified:
            from uuid import UUID
            try:
                verified = str(UUID(verified))
            except (ValueError, TypeError, AttributeError):
                verified = False
        links.append(dict(mention_id=mid, entity_id=verified or stable('candidate', ns, value),
                          registry_status='verified' if verified else 'candidate',
                          resolution_method='exact_verified_registry' if verified else 'normalized_identifier_candidate',
                          confidence=None, evidence_id=eid))
    for name, values in (('provider_identifiers', ids), ('entity_mentions', mentions), ('entity_links', links)):
        env.assign(name, values, evidence=list(dict.fromkeys(x['evidence_id'] for x in values)),
                   status='deterministically_derived' if values else 'missing', reason=None if values else 'not_reported')


def isic(env, source, spec, registry, binding=None, prose=()):
    matches = []

    def candidate(scope, code, item, kind, basis, *, entity=None, version=DEFAULT_VERSION, **extra):
        matches.append((scope,code,item,kind,basis,entity,version,extra))

    for scope in ('object', 'actor'):
        item = source.get(spec.get(scope + '_isic_pointer'))
        if item:
            candidate(scope,item[0],item,'native_field','native_activity_code',
                      reference=item[2])
        reviewed = spec.get(scope + '_reviewed_isic_text') or {}
        quote = reviewed.get('quote')
        if reviewed.get('artifact_sha256') == env.artifact['sha256'] and isinstance(quote,str) and quote:
            hits = [(text,kind,loc) for text,kind,loc in prose if quote in text]
            if len(hits)==1 and hits[0][0].count(quote)==1 and reviewed.get('mapping_version'):
                text,kind,loc = hits[0]
                start = text.index(quote)
                locator = {**loc,'extracted_char_start':start,'extracted_char_end':start+len(quote),'quote_original':quote}
                candidate(scope,reviewed.get('code'),cell(None,kind,**locator),'document_text',
                          'reviewed_activity_mapping',reference=locator,version=reviewed['mapping_version'])
        article=spec.get('_news_object_assignment') if scope=='object' else None
        if article:
            item=article['item']
            candidate(scope,article['code'],item,'document_text','explicit_article_activity_rule',
                      reference=item[2],version=article['version'],rule_id=article['rule'])

        # Actor attribution needs an explicit role. An incidental issuer, publisher
        # or third party must not silently stand in for the actor in an observation.
        roles = set(spec.get(scope + '_isic_roles') or ([] if scope=='object' else
                    ['actor','subject_actor','registrant','issuer','reported_organization']))
        mentions = {r['mention_id']:r for r in env.out.get('entity_mentions',[])}
        eligible = {r['entity_id'] for r in env.out.get('entity_links',[]) if r['registry_status']=='verified'
                    and mentions.get(r['mention_id'],{}).get('role') in roles}
        options = {}
        for entity in registry.values():
            uid = entity.get('entity_id')
            assertion_id = entity.get('isic_assertion_id') or entity.get('assertion_id')
            ref = entity.get('isic_reference') or entity.get('evidence_uri')
            known,available = entity.get('known_at'),env.out['available_at']
            same = valid_time(known) and valid_time(available) and len(known)>10 and len(available)>10 and (
                datetime.fromisoformat(known)==datetime.fromisoformat(available))
            if (uid not in eligible or not assertion_id or not ref or not (earlier(known,available) or same)
                or entity.get('isic_revision')!=5 or entity.get('isic_basis')!='self_reported'
                or entity.get('isic_status')!='verified'
                or (entity.get('valid_from') and not earlier(entity['valid_from'],available))
                or (entity.get('valid_to') and not earlier(available,entity['valid_to']))):
                continue
            try:
                native_industry_pair(entity.get('isic_code'))
            except ValueError:
                continue
            options[(uid,assertion_id)] = (entity,ref)
        if len(options)==1:
            (uid,assertion_id),(entity,ref) = next(iter(options.items()))
            loc = dict(entity_uuid=uid,registry_assertion_id=assertion_id,reference=ref,known_at=entity['known_at'],
                       valid_from=entity.get('valid_from'),valid_to=entity.get('valid_to'))
            candidate(scope,entity['isic_code'],cell(None,'entity_registry',**loc),'entity_registry',
                      'point_in_time_registry',entity=uid,**loc)
        elif options:
            env.out['coverage_flags'].append('ambiguous_'+scope+'_isic_registry_evidence')

    fallback = spec.get('source_isic_fallback') or {}
    if binding:
        loc = dict(reference=binding.reference,catalog_id=binding.catalog_id,source_key=binding.source_key,
                   mapping_basis=binding.basis,inventory_sha256=binding.inventory_sha256,section=binding.code)
        candidate('source',binding.code,cell(None,'source_registry',**loc),'source_registry',
                  'configured_source_fallback',version=binding.version,**loc)
    elif fallback.get('reference') and re.fullmatch('[A-V]',str(fallback.get('code',''))):
        loc = dict(reference=fallback['reference'],catalog_id=env.out['catalog_id'],source_key=env.out['source_key'],
                   section=fallback['code'],mapping_basis='explicit_source_configuration')
        candidate('source',fallback['code'],cell(None,'source_registry',**loc),'source_registry',
                  'configured_source_fallback',version=fallback.get('version',DEFAULT_VERSION),**loc)
    reason = 'no_usable_source_mapping'
    candidate('source','K',cell(None,'source_routing_policy',version=DEFAULT_VERSION,reason=reason),
              'routing_policy','provisional_source_routing_default',reference=DEFAULT_VERSION,reason=reason)
    for scope,code,item,kind,basis,entity_id,version,extra in matches:
        try:
            sector, division = native_industry_pair(code)
        except ValueError:
            continue
        eid = env.evidence(item)
        record = dict(kind=kind,is_primary=True,reference=None,evidence_ids=[eid],entity_uuid=entity_id,
                      registry_assertion_id=None,catalog_id=None,source_key=None,known_at=None,
                      valid_from=None,valid_to=None,mapping_version=version)
        record.update(extra)
        values = dict(isic_revision=5,isic_section=sector.removeprefix('isic_'),
                      isic_division=division.removeprefix('isic_') if division and scope!='source' else None,
                      isic_scope=scope,isic_assignment_basis=basis,isic_subject_entity_id=entity_id,
                      isic_evidence_ids=[eid],isic_assignment_evidence=[record],isic_mapping_version=version,
                      isic_confidence=None,isic_fallback_reason=(
                          reason if kind=='routing_policy' else 'no_supported_object_or_actor_code'
                          if scope=='source' else None))
        for key,value in values.items():
            env.assign(key,value,status='deterministically_derived' if present(value) else 'not_applicable',
                       evidence=[eid] if present(value) else [],method=version)
        if kind=='routing_policy':
            env.out['coverage_flags'].append('provisional_source_isic')
        return


def native_context(env, source, spec, number, language_ok, prose):
    allowed = set(CONTEXT.values()) if number in FULL_CONTEXT else {
        CONTEXT[g] for g in NATIVE_CONTEXT.get(number, '')}
    if language_ok:
        allowed.update(('commitments', 'setbacks'))
    for group, keys in CONTEXT_FIELDS.items():
        if group not in allowed:
            env.assign(group, [], status='not_applicable', reason='not_admitted_in_profile')
            continue
        records = []
        is_l = group in {'commitments', 'setbacks'}
        for mapping in spec.get('context_fields', {}).get(group, ()):
            vals = {canonical(k): absent(k) for k in keys}
            evidence = []
            for key, selector in mapping.items():
                item = source.get(selector)
                if key not in vals or not item or not present(item[0]):
                    continue
                value = item[0]
                if key in CHOICES and value not in CHOICES[key].split():
                    continue
                if isinstance(vals[key], list) and not isinstance(value, list):
                    continue
                vals[key] = value
                evidence.append(env.evidence(item))
            if not all(present(vals[key]) for key in CONTEXT_REQUIRED[group]):
                continue
            # Links supplied only as native strings are not resolved assertion/measurement IDs.
            if group in {'claim_lineage', 'relationship_details', 'measurement_comparisons'}:
                env.out['coverage_flags'].append('context_links_require_assertion_or_measurement_adapter')
                continue
            if group in ('commitments', 'setbacks', 'expectations', 'expressed_positions'):
                actor = {'commitments':'actor_mention_id', 'setbacks':'affected_actor_mention_id',
                         'expectations':'forecaster_mention_id','expressed_positions':'actor_mention_id'}[group]
                selector = mapping.get(actor)
                use = source.get(selector)
                actual = [m for m in env.out['entity_mentions']
                          if use and (m['surface_text'] == use[0] or m['mention_id'] == use[0])]
                if len(actual) != 1:
                    continue
                vals[actor] = actual[0]['mention_id']
                entity_key = actor.replace('mention_id', 'entity_id')
                link = next((x for x in env.out['entity_links'] if x['mention_id'] == vals[actor]
                             and x['registry_status'] == 'verified'), None)
                vals[entity_key] = link['entity_id'] if link else None
                if group == 'expressed_positions':
                    if vals['position_kind'] == 'stance' and not vals.get('stance'):
                        continue
                    if vals['position_kind'] == 'preference' and not vals.get('preferred_alternative_text'):
                        continue
            if group == 'activity_stages' and vals.get('stage_code'):
                if vals['stage_code'] != vals['stage_original']:
                    vals['stage_code'] = None
                else:
                    vals.update(stage_basis='source_reported', stage_vocabulary='activity-stage@1.1.0',
                                stage_mapping_version=DEFAULT_VERSION)
            if group == 'expectations':
                p = vals.get('forecast_probability')
                if p is not None and (isinstance(p, bool) or not isinstance(p, (float, int)) or not 0 <= p <= 1):
                    vals['forecast_probability'] = None
            quote = vals.get('quote_original')
            if quote:
                hits = [t for t in prose if isinstance(quote, str) and t[0].count(quote) == 1]
                if len(hits) == 1:
                    value, locator_type, loc = hits[0]
                    start = value.index(quote)
                    evidence.append(env.evidence(cell(None, locator_type, **{**loc,
                        'extracted_char_start':start, 'extracted_char_end':start+len(quote)})))
                else:
                    vals['quote_original'] = None
            if is_l and not vals.get('quote_original'):
                continue
            if is_l:
                key = 'commitment_id' if group == 'commitments' else 'setback_id'
                vals[key] = stable(group, env.out['observation_id'], evidence)
            else:
                known = env.out['available_at']
                if not known:
                    continue
                rid = stable(group, env.out['observation_id'], evidence)
                vals.update(context_record_id=rid, record_kind=group, known_at=known,
                            context_record_version_id=stable(group+'-version', rid, env.out['observation_version_id']),
                            observation_id=env.out['observation_id'], vocabulary_version=DEFAULT_VERSION)
            vals['evidence_ids'] = list(dict.fromkeys(evidence))
            records.append(vals)
        env.assign(group, records, evidence=list(dict.fromkeys(e for r in records for e in r['evidence_ids'])),
                   reason=None if records else 'no_admissible_native_assignment')


def language(env, source, prose, language_ok):
    labels = ('language_segments', 'english_thesis', 'defining_quote', 'token_counts', 'role_counts', 'svo',
              'tone', 'language_pipeline')
    if not language_ok:
        for label in labels:
            env.assign(label, [] if label in {'language_segments','token_counts','role_counts','svo'} else None,
                       status='not_applicable', reason='no_admissible_prose')
        return
    item = source.get('lang')
    if not item or not re.fullmatch(r'[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*', item[0]):
        for label in labels:
            env.assign(label, [] if label in {'language_segments','token_counts','role_counts','svo'} else None,
                       reason='language_detection_adapter_required')
        return
    lang = item[0].lower()
    lid = env.evidence(item)
    evidence = [env.evidence(p) for p in prose]
    env.assign('language_segments', [dict(segment_id=stable('segment', eid), original_language=lang,
                 detection_method='source_declared', detection_model_version=None,
                 detection_confidence=None, evidence_id=eid) for eid in evidence], evidence=[lid, *evidence])
    if lang.split('-')[0] == 'en':
        counts = Counter(w.casefold() for p in prose for w in re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", p[0]))
        env.assign('token_counts', [dict(language='en', normalized_token=k, count=v) for k,v in sorted(counts.items())],
                   status='deterministically_derived', evidence=evidence, method='english_word_count')
    else:
        env.assign('token_counts', [], reason='language_tokenizer_and_translation_adapter_required')
    for label in ('english_thesis','defining_quote','role_counts','svo','tone','language_pipeline'):
        env.assign(label, [] if label in {'role_counts','svo'} else None, reason='language_enrichment_adapter_required')


def supporting_groups(env, source, prose, spec, number, groups, raw, fmt):
    if 'D' in groups and prose and number not in DISCOVERY_ONLY:
        mapped(env, 'document', ('title_original','subtitle_original','document_type','edition',
               'revision_label','document_identifiers[]','creator_names[]','section_count','page_count',
               'attachment_ids[]','canonical_url'), source, {'title_original':'title','page_count':'page_count',
               'canonical_url':'canonical', **spec.get('document_paths', {})})
    for name, group in (('sections','D'),('embeddings','B')):
        eligible = group in groups and (group not in ('D','B') or bool(prose)) and (
            number not in DISCOVERY_ONLY or group == 'E' and number == 19)
        env.assign(name, [], status='missing' if eligible else 'not_applicable',
                   reason='downstream_adapter_required' if eligible else 'not_admitted_in_profile')
    observations, eids = [], []
    if 'V' in groups and number not in DISCOVERY_ONLY:
        for rule in spec.get('measurement_fields', []):
            item = source.get(rule.get('value_pointer'))
            if not item or not present(item[0]):
                continue
            value = item[0]
            if isinstance(value, bool) or not isinstance(value, (str, float, int)):
                continue
            eid = env.evidence(item)
            label = source.get(rule.get('label_pointer'))
            unit = source.get(rule.get('unit_pointer'))
            if not rule.get('metric_key'):
                continue
            start_doc, end_doc = (source.get(rule.get(k)) for k in ('period_start_pointer','period_end_pointer'))
            start, end = (valid_time(d[0]) if d else None for d in (start_doc, end_doc))
            if start and end and earlier(end,start):
                start = end = None
            add = [env.evidence(x) for x in (label,unit) if x and present(x[0])]
            add.extend(env.evidence(doc) for doc,val in ((start_doc,start),(end_doc,end)) if val)
            eids.extend([eid, *add])
            # No unit or currency conversion and no parsing of locale-ambiguous numbers.
            numeric = value if isinstance(value, (int, float)) else None
            if isinstance(value, str) and re.fullmatch(r'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?', value):
                try:
                    numeric = json.loads(value)
                    if isinstance(numeric, float) and not __import__('math').isfinite(numeric):
                        numeric = None
                except ValueError:
                    numeric = None
            measurement_id = stable('measurement', env.out['observation_id'], eid, rule['metric_key'])
            observations.append(dict(measurement_id=measurement_id, metric_key=rule['metric_key'],
                original_value=value, numeric_value=numeric, label=label[0] if label else None,
                original_unit=unit[0] if unit else None, normalized_unit=None, scale=None, currency=None,
                dimensions=None, period_start=start, period_end=end, denominator=None, methodology_id=None,
                quality_flags=['unit_not_reported'] if not unit else [], evidence_id=eid, evidence_ids=[eid,*add]))
    env.assign('measurements', observations, evidence=list(dict.fromkeys(eids)),
               reason=None if observations else 'not_reported_or_not_mapped')
    if 'V' in groups and number not in DISCOVERY_ONLY:
        if fmt=='pdf' and spec.get('pdf_table_page_budget'):
            if 'pdf_tables' not in spec:
                pages=source.get('page_count',(0,))[0]
                cap=spec['pdf_table_page_budget']
                if pages>cap:
                    env.out['coverage_flags'].append('partial_table_page_budget')
                spec={**spec,'pdf_tables':{'pages':list(range(1,min(pages,cap)+1))}}
        tables,evidence,status,why = extract_tables(env, raw, fmt, {**spec,'_admitted_prose':prose}, stable)
        env.assign('tables',tables,evidence=evidence,status=status,reason=why,method='metadata-tables@1.1.0')
    else:
        env.assign('tables',[],status='not_applicable',reason='not_admitted_in_profile')
    if ('E' in groups and number not in DISCOVERY_ONLY) or number in (12,13,18,19,24):
        link_graph(env, spec if (number not in DISCOVERY_ONLY) else {}, prose, stable, valid_time)
    else:
        for field in ('assertions','events','event_links'):
            env.assign(field,[],status='not_applicable',reason='not_admitted_in_profile')
    if 'X' in groups:
        mapped(env, 'discovery', ('entry_id','target_url','target_identifier','retrieval_status','checked_at',
               'resolved_artifact_id','block_reason'), source, spec.get('discovery_paths', {}))
        env.assign('related_observation_ids', [], reason='target_not_linked')
        if number in DISCOVERY_ONLY:
            env.out['coverage_flags'].append('original_retrieval_not_attempted')


def process(metadata, raw, spec, *, uri=None, role='original', expected_sha=None, registry=None,
            parent=None, member=None, depth=0, nlp=None, multipass=None):
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES or depth > 2:
        raise ValueError('sandbox input budget exceeded')
    if not expected_sha or expected_sha != digest(raw):
        raise ValueError('archived evidence checksum mismatch')
    binding = resolve(metadata.get('catalog_id'),metadata.get('source_key'))
    profile_id = spec.get('profile_id') or (f'ME-{binding.primary_profile:02d}@1.1.0' if binding else '')
    m = PROFILE.fullmatch(profile_id)
    if not m or not (number := int(m[1])) in PROFILES:
        raise ValueError('expected an explicit ME-xx@1.1.0 profile')
    fmt = detect(raw)
    env = Envelope(metadata, profile_id, raw, uri, role, fmt, parent=parent, member=member)
    registry = registry or {}
    spec = {**spec}
    # Internal proposals may only be produced from the admitted original by this run.
    spec.pop('_news_object_assignment',None)
    news_plan=None
    if multipass and binding and number==1:
        from metadata_multipass import source_plan
        news_plan=source_plan(metadata['catalog_id'],metadata['source_key'],number)
    if uri and not spec.get('raw_source_url'):
        spec['raw_source_url'] = uri
    if metadata['source_key'] in {'nist_robotics_documents','nist_robotics_methods'} and fmt=='html':
        from urllib.parse import urlsplit
        host = urlsplit(spec.get('raw_source_url') or '').hostname or ''
        if host=='nist.gov' or host.endswith('.nist.gov'):
            spec['content_xpath']=('//section[contains(concat(" ",normalize-space(@class)," "),'
                                   '" nist-page__content ")] | //main | //*[@role="main"]')
            spec['read_multiple_content_regions']=True
    if metadata['source_key']=='people_rss' and fmt=='html':
        from urllib.parse import urlsplit
        host=urlsplit(spec.get('raw_source_url') or '').hostname or ''
        if host in {'www.energy-storage.news','energy-storage.news'}:
            spec['content_xpath']=('//*[contains(concat(" ",normalize-space(@class)," "),'
                                   '" elementor-widget-theme-post-content ")] | //article | //main')
    try:
        if fmt == 'zip':
            fmt = archive_kind(raw)
        outer_fmt = fmt
        # Allow only reviewed, format-specific secondary routes declared in the inventory.
        alternate=None
        route_reason=None
        if binding and role=='original':
            if (number==6 and 7 in binding.secondary_profiles and fmt=='pdf'
                and metadata['source_key']=='edinet_filings' and spec.get('original_attested')):
                alternate,route_reason=7,'routed_as_non_xbrl_filing_original'
            if (number==25 and 12 in binding.secondary_profiles and fmt=='json'
                and metadata['source_key']=='taiwan_twse_mops_issuer_and_revenue_archives'
                and metadata['dataset_key']=='twse_monthly_revenue'):
                alternate,route_reason=12,'routed_as_native_revenue_series'
            if number==15 and fmt=='json' and metadata['source_key']=='trade_screening':
                alternate,route_reason=14,'routed_as_native_consolidated_registry'
            if number==9 and fmt=='pdf' and spec.get('original_attested') and metadata['source_key'] in {
                'nist_robotics_methods','nist_robotics_documents'}:
                alternate,route_reason=8,'routed_as_native_nist_pdf'
            if number==16 and fmt=='pdf' and 10 in binding.secondary_profiles and spec.get('original_attested') and (
                metadata['source_key']=='uk_mhra'):
                alternate,route_reason=10,'routed_as_native_regulatory_document'
        if alternate:
            number=alternate
            env.assign('requested_metadata_profile_id',profile_id,
                       status='deterministically_derived',evidence=[env.evidence(cell(None,'artifact',path='/'))],
                       method='inventory_secondary_profile')
            profile_id=f'ME-{number:02d}@1.1.0'
            env.out['metadata_profile_id']=profile_id
            rec=next(rec for rec in env.out['field_records'] if rec['field_path']=='metadata_profile_id')
            rec['value']=profile_id
            rec['method']='inventory_secondary_profile'
            env.out['coverage_flags'].append(route_reason)
        fmt,reader_raw,member_loc = unwrap(raw,fmt,metadata,number)
        hkex_workbook=number==2 and fmt=='xlsx' and metadata['source_key']=='hkex_news' and spec.get('original_attested')
        bis_header=number==13 and fmt=='delimited' and metadata['source_key']=='bis_sdmx_api'
        mlperf_direct=number==19 and fmt in {'unsupported','delimited'} and metadata['source_key']=='mlperf_results'
        ilostat_dataset=number==24 and fmt=='ilostat_rds_gzip'
        accepted_adapter = (fmt=='openalex_gzip' and number==4 or fmt=='mhra_delimited' and number==16
                            or fmt=='sas_xpt' and number==24 or hkex_workbook or mlperf_direct or ilostat_dataset)
        if number==16 and fmt=='xlsx' and metadata['source_key']=='eia_battery_generators':
            sheet=(spec.get('record_context') or {}).get('sheet')
            if not sheet:
                raise Blocked('committed_workbook_sheet_missing')
            spec.update(eia_bound_workbook=True,sheet=sheet)
        if fmt not in ALLOWED[number].split() and not accepted_adapter:
            raise Blocked('unsupported_format')
        env.member_locator = member_loc
        if number in STRICT_ORIGINAL and (role != 'original' or not spec.get('original_attested')):
            raise Blocked('original_unavailable')
        if number not in DISCOVERY_ONLY and role in ('discovery', 'snippet', 'derived'):
            raise Blocked('index_only')
        parser_id = f'{outer_fmt}/{fmt}' if outer_fmt!=fmt else fmt
        env.out['parser_id'] = parser_id
        next(rec for rec in env.out['field_records'] if rec['field_path'] == 'parser_id')['value'] = parser_id
        env.artifact.update(media_type=outer_fmt, completeness_status='original_attested' if spec.get('original_attested')
                            and role == 'original' else 'native_record_only')
        native_fields = {}
        adapter = None if number in {17,27} else (
            survey_header(reader_raw) if fmt=='sas_xpt' else bis_csv_header(reader_raw,spec) if bis_header else
            ilostat_rds(reader_raw) if ilostat_dataset else mlperf_blob(reader_raw,spec) if mlperf_direct else
            json_adapter(reader_raw,fmt,metadata,spec) or csv_adapter(reader_raw,fmt,metadata,spec))
        if adapter:
            source,prose,native_fields,measurements = adapter
            declared = [x for x in spec.get('measurement_fields',[]) if x.get('value_pointer') in source]
            spec['measurement_fields'] = [*declared,*measurements]
            env.assign('source_field_mapping_version',SOURCE_MAP_VERSION,status='deterministically_derived',
                       evidence=[env.evidence(cell(None,'artifact',path='/'))],method=SOURCE_MAP_VERSION)
        elif news_plan and fmt=='html':
            source,prose=multipass.read_news(reader_raw,spec,news_plan)
        else:
            source, prose = ({}, []) if number in {17,27} else read(fmt, reader_raw, spec)
        if source.get('@pdf_text_engine'):
            parser_id += '/'+source['@pdf_text_engine'][0]
            env.out['parser_id']=parser_id
            next(rec for rec in env.out['field_records'] if rec['field_path']=='parser_id')['value']=parser_id
        native_fields.update(add_native_fields(metadata['source_key'],number,source,spec,metadata))
        if fmt=='pdf' and source.get('page_count') and spec.get('max_pdf_text_pages',2000)<source['page_count'][0]:
            env.out['coverage_flags'].append('partial_document_text_page_budget')
        if spec.get('eia_bound_workbook'):
            native_fields['row_key']='@native_row_key'
            spec['measurement_fields']=[dict(metric_key=k.removeprefix('@eia:'),value_pointer=k) for k in source if k.startswith('@eia:')]
        if number in {1,2,3,5,9,22} and not prose and not hkex_workbook:
            raise Blocked('no_admissible_full_text')
        if number == 3 and not any(item[1] == 'xml_path' for item in prose):
            raise Blocked('jats_body_required')
        if number == 8 and not prose:
            env.out['coverage_flags'].append('ocr_required')
        if number == 18 and '/geometry/type' not in source and 'geometry_type' not in native_fields:
            raise Blocked('native_geospatial_feature_required')
        if number == 6 and not (spec.get('xml_root') == 'xbrl' if fmt == 'xml' else
                                any(k.startswith('/facts/') for k in source) or 'concept_qname' in native_fields):
            raise Blocked('native_xbrl_fact_required')
        registry = registry or {}
        if number == 5:
            spec = {**spec, 'identifiers':[{'pointer':'cik','namespace':'CIK','role':'registrant'}, *spec.get('identifiers', [])]}
        selectors = {**NATIVE_BUILTINS.get(number, {}), **native_fields, **spec.get('field_paths', {})}
        for group, keys in PROFILES[number][1].items():
            if group in ('package','routing'):
                continue
            selection = selectors.get(group, {})
            selection = selection if isinstance(selection, dict) else {}
            defaults = {k:v for k,v in selectors.items() if isinstance(v,str)}
            if number in (5,26):
                defaults.update({k:k for k in source})
            mapped(env, group, keys, source, {**defaults, **selection})
        if number not in CONTAINERS:
            geography(env, source, spec)
            identifiers(env, source, spec, registry)
            if not news_plan:
                isic(env, source, spec, registry, binding, prose)
            groups = PROFILES[number][0]
            language_ok = 'L' in groups and bool(prose) and number not in DISCOVERY_ONLY and (
                number not in {6,21,25} or spec.get('original_attested') and role == 'original')
            news_language=multipass.language_route(source,prose,nlp) if news_plan else None
            if language_ok and nlp is not None:
                model=nlp.model if news_plan else None
                if news_plan:
                    nlp.model=None  # News has a single article-level candidate pass below.
                try:
                    nlp.enrich(env,source,prose,stable,limit=spec.get('nlp_max_passages'),
                               review_focus=spec.get('nlp_review_focus'),review_span=spec.get('nlp_review_span'),
                               news_language=news_language,
                               news_translation_limit=news_plan.get('english_translation_passages') if news_plan else None)
                finally:
                    if news_plan:
                        nlp.model=model
            else:
                language(env, source, prose, language_ok)
            if news_plan:
                multipass.enrich(env,source,prose,spec,news_plan,nlp,stable,valid_time,news_language)
                isic(env,source,spec,registry,binding,prose)
            supporting_groups(env, source, prose, spec, number, groups, reader_raw, fmt)
            native_context(env, source, spec, number, language_ok, prose)
        else:
            geography(env, {}, spec)
            identifiers(env, {}, spec, {})
            isic(env, {}, spec, {}, binding)
        if number in {17,27}:
            dispatch(env, metadata, fmt, raw, spec, registry, depth, nlp)
        if fmt=='sas_xpt' or bis_header:
            env.out['coverage_flags'].append('dataset_header_only_native_rows_not_decoded')
        if ilostat_dataset:
            env.out['coverage_flags'].append('native_dataset_decoded_no_single_observation_binding')
        if hkex_workbook:
            env.out['coverage_flags'].append('native_announcement_workbook_no_prose')
        return env.finish('intake_only' if number in DISCOVERY_ONLY | CONTAINERS or fmt=='sas_xpt' or bis_header or ilostat_dataset else 'processed_partial')
    except Blocked as exc:
        return env.finish('blocked', str(exc))
    except (ValueError, KeyError, OSError, TypeError, EOFError, StopIteration, OverflowError) as exc:
        # A malformed provider file is an observation-level failure, not a successful partial extraction.
        return env.finish('failed', 'unreadable_' + fmt + ':' + type(exc).__name__)
    except Exception as exc:
        if isinstance(exc, ImportError):
            return env.finish('blocked', 'parser_dependency_missing')
        if type(exc).__module__.startswith(('lxml.', 'pypdf.', 'pdfplumber.', 'pdfminer.', 'zipfile', 'csv', 'openpyxl')):
            return env.finish('failed', 'unreadable_' + fmt + ':' + type(exc).__name__)
        raise


def dispatch(env, metadata, fmt, raw, spec, registry, depth, nlp):
    group = 'package' if fmt == 'zip' and env.out['metadata_profile_id'].startswith('ME-17') else 'routing'
    evidence = env.evidence(cell(None, 'artifact', path='/'))
    info = {}
    if group == 'package':
        records = []
        if metadata['source_key']=='european_commission_cordis' and not spec.get('members'):
            for name,size,error in zip_manifest(raw):
                records.append(dict(member_path=name,member_sha256=None,uncompressed_bytes=size,
                    validation_status='rejected' if error else 'listed_not_member_verified',
                    reason_code=error or 'native_archive_header_only',child_profile_id=None,child_observation_ids=[]))
            env.out['coverage_flags'].append('archive_members_listed_not_decoded')
        for name, body, error in (() if records else zip_members(raw)):
            child = None
            childspec = spec.get('members', {}).get(name)
            if body is not None and childspec:
                child = route_child(env, metadata, body, childspec, registry, depth, name, nlp=nlp)
            loaded = child and child['processing_status'] in ('processed_partial','intake_only')
            records.append(dict(member_path=name, member_sha256=digest(body) if body else None,
                media_type=child.get('parser_id') if child else (detect(body) if body else None),
                validation_status='validated' if loaded else ('rejected' if error or child else 'unrouted'),
                reason_code=error or (None if loaded else 'child_processing_blocked' if child else 'member_profile_unconfigured'),
                child_profile_id=child.get('metadata_profile_id') if child else None,
                child_observation_ids=[child['observation_id']] if loaded else []))
        info.update(container_type='zip', member_count=len(records),
                    valid_member_count=sum(r['validation_status']=='validated' for r in records),
                    rejected_member_count=sum(r['validation_status']=='rejected' for r in records),
                    member_records=records)
    else:
        childspec = spec.get('child_profile')
        default = DISPATCH.get(fmt)
        if not childspec and not default:
            raise Blocked('native_child_profile_required')
        child = route_child(env, metadata, raw, childspec or {'profile_id':f'ME-{default:02d}@1.1.0'},
                            registry, depth, nlp=nlp)
        loaded = child['processing_status'] in ('processed_partial', 'intake_only')
        info.update(detected_media_type=fmt, detector_version=VERSION, format_signature=fmt,
                    selected_profile_id=child['metadata_profile_id'], routing_rule_id='explicit_child' if childspec else 'format_signature',
                    routing_status='routed' if loaded else 'blocked',
                    block_reason=None if loaded else 'child_processing_blocked',
                    child_observation_ids=[child['observation_id']] if loaded else [])
    number = int(PROFILE.fullmatch(env.out['metadata_profile_id'])[1])
    for key in PROFILES[number][1][group]:
        name = canonical(key)
        value = info.get(name, absent(key))
        env.assign(f'{group}.{name}', value, status='deterministically_derived' if present(value) else 'missing',
                   method='native_dispatch', evidence=[evidence] if present(value) else [],
                   reason=None if present(value) else 'not_reported')


def route_child(env, metadata, raw, spec, registry, depth, member=None, *, nlp=None):
    derived = {k:v for k,v in metadata.items() if k != 'observation_id'}
    derived['provider_record_id'] += '#' + (member or spec['profile_id'])
    child = process(derived, raw, spec, parent=env.artifact['artifact_id'], member=member,
                    registry=registry, expected_sha=digest(raw), depth=depth+1, nlp=nlp)
    env.out['child_observations'].append(child)
    return child


def run_manifest(manifest, directory, *, nlp=None):
    if manifest.get('environment') != 'sandbox' or manifest.get('contract_version') != VERSION:
        raise ValueError('expected a sandbox v1.1.0 manifest')
    if len(manifest['records']) > 100:
        raise ValueError('sandbox batch record limit exceeded')
    remaining = 64 * 1024 * 1024
    root = directory.resolve()
    rows = []
    for rec in manifest['records']:
        path = (root / rec['artifact_path']).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > min(remaining, MAX_BYTES):
            raise ValueError('artifact outside staging root or byte budget')
        with path.open('rb') as stream:
            raw = stream.read(min(remaining, MAX_BYTES)+1)
        if len(raw) > min(remaining, MAX_BYTES):
            raise ValueError('sandbox batch byte limit exceeded')
        remaining -= len(raw)
        rows.append(process(rec['metadata'], raw, rec['source_profile'], uri=rec.get('artifact_uri'),
                            role=rec.get('artifact_role', 'original'), expected_sha=rec['artifact_sha256'],
                            registry=manifest.get('registry_snapshot'), nlp=nlp))
    return {'contract_version':VERSION, 'fallback_policy_version':DEFAULT_VERSION, 'environment':'sandbox',
            'contract_sha256':digest(CONTRACT.read_bytes()), 'observations':rows,
            'evidence_graph':aggregate(rows, stable)}


def run_committed_handoff(handoff, directory, source_profiles, *, nlp=None, on_review=None):
    """Replay verified committed job receipts against content-addressed originals, without a prior graph."""
    from semiotic_sandbox import encoded, sha
    frozen = handoff['frozen']
    receipts = {row['job_id']:row for row in frozen['files']}
    directory = directory.resolve()
    rows = []
    skipped = []
    reviewed = 0
    remaining = 64 * 1024 * 1024
    def timestamp(value):
        if isinstance(value, dict):
            value = value.get('value')
        return valid_time(value)
    for batch in frozen['batches']:
        if batch.get('environment') != 'sandbox' or sha(encoded(batch['observations'])) != batch['observations_sha256']:
            raise ValueError('committed observation snapshot checksum or environment mismatch')
        if len(batch['jobs']) != 1 or batch['jobs'][0] not in receipts:
            raise ValueError('committed observations require an exact verified job receipt')
        receipt = receipts[batch['jobs'][0]]
        for obs in batch['observations']:
            source = obs['source_key']
            spec = source_profiles.get(source)
            if not spec:
                continue
            reviewed += 1
            if reviewed > 100:
                raise ValueError('sandbox batch record limit exceeded')
            profile_id = spec.get('profile_id')
            if not profile_id:
                binding = resolve(spec['catalog_id'], source)
                profile_id = f'ME-{binding.primary_profile:02d}@1.1.0' if binding else ''
            profile_match = PROFILE.fullmatch(profile_id)
            if not profile_match or (number := int(profile_match[1])) not in PROFILES:
                raise ValueError('expected an explicit ME-xx@1.1.0 profile')
            def skip(detail, owner_reason=None):
                if owner_reason:
                    item = review_item(obs, catalog_id=spec['catalog_id'], profile_id=profile_id,
                                       job_id=receipt['job_id'], reason=owner_reason, detail=detail)
                    if on_review:
                        on_review(item)
                else:
                    item = dict(observation_id=obs['observation_id'], source_key=source,
                                processing_status='not_run', reason=detail)
                skipped.append(item)
            options = []
            refs = original_refs(obs)
            candidates = []
            eligible = []
            for artifact in refs:
                dg = (artifact.get('sha256') or '').removeprefix('sha256:')
                if not re.fullmatch('[a-f0-9]{64}', dg):
                    continue
                if dg != spec.get('artifact_sha256', dg):
                    continue
                eligible.append(artifact)
            candidates = preferred_original_refs(eligible, number)
            for artifact in candidates:
                dg = artifact['sha256'].removeprefix('sha256:')
                path = (directory / dg).resolve()
                if path.is_relative_to(directory) and path.is_file():
                    options.append((artifact, dg, path))
            if not refs:
                skip('no_committed_first_party_original_reference', 'original_not_linked')
                continue
            if not candidates:
                skip('no_valid_committed_original_matching_expected_digest', 'original_identity_unverified')
                continue
            if not options:
                skip('linked_original_not_staged')
                item = archive_check_item(obs, refs=candidates, catalog_id=spec['catalog_id'],
                                          profile_id=profile_id, job_id=receipt['job_id'])
                if item and on_review:
                    on_review(item)
                continue
            if len(candidates) != 1:
                skip('multiple_committed_original_candidates', 'ambiguous_original_binding')
                continue
            artifact, dg, path = options[0]
            if path.stat().st_size > min(remaining, MAX_BYTES):
                skip('original_exceeds_sandbox_byte_budget')
                continue
            with path.open('rb') as stream:
                raw = stream.read(min(remaining, MAX_BYTES)+1)
            if len(raw) > min(remaining, MAX_BYTES):
                skip('original_exceeds_sandbox_byte_budget')
                continue
            remaining -= len(raw)
            if digest(raw) != dg:
                skip('staged_archive_checksum_mismatch', 'original_checksum_conflict')
                continue
            reason = evidence_replacement_reason(source, number, raw, detect(raw), artifact)
            if reason:
                skip(reason, reason)
                continue
            meta = {'source_key':source, 'catalog_id':spec['catalog_id'], 'dataset_key':obs['dataset'],
                    'provider_record_id':obs['source_record_id'], 'observation_id':obs['observation_id'],
                    'source_url':obs.get('original_url') or obs.get('source_url'),
                    'committed_job_id':receipt['job_id'], 'input_manifest_uri':receipt.get('publication_receipt_uri'),
                    'input_manifest_sha256':receipt['receipt_sha256'].removeprefix('sha256:'),
                    'collected_at':timestamp(obs.get('ingested_at'))}
            meta.update({key:timestamp(obs.get(key)) for key in DATES if key != 'collected_at'})
            scoped_spec = {**spec,'record_context':(obs.get('payload') or {}).get('data'),
                           'raw_source_url':artifact.get('source_url')}
            out = process(meta, raw, scoped_spec, expected_sha=dg, uri=artifact.get('s3_uri'),
                          role=spec.get('artifact_role', 'original'), nlp=nlp)
            owner_block = blocked_reason(out['coverage_flags']) if out['processing_status']=='blocked' else None
            if owner_block:
                reason, detail = owner_block
                skip(detail, reason)
            else:
                rows.append(out)
    return {'contract_version':VERSION, 'fallback_policy_version':DEFAULT_VERSION, 'environment':'sandbox',
            'contract_sha256':digest(CONTRACT.read_bytes()), 'observations':rows, 'skipped_observations':skipped,
            'evidence_graph':aggregate(rows, stable)}


def main():
    p = ArgumentParser(description=__doc__)
    inputs = p.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--manifest', type=Path)
    inputs.add_argument('--committed-handoff', type=Path)
    p.add_argument('--source-profiles', type=Path)
    p.add_argument('--artifact-root', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--original-review-outbox', type=Path,
                   help='New JSONL file for controller import. Defaults to OUTPUT.original-review.jsonl for a committed handoff.')
    p.add_argument('--nlp-assets', type=Path)
    p.add_argument('--nlp-max-passages', default=8, type=int)
    p.add_argument('--local-model')
    p.add_argument('--local-model-port', default=18080, type=int)
    p.add_argument('--local-completion', type=Path)
    p.add_argument('--local-gguf', type=Path)
    a = p.parse_args()
    nlp = None
    if a.nlp_assets:
        from metadata_profile_nlp import LocalNLP
        if not 1 <= a.nlp_max_passages <= 30:
            p.error('--nlp-max-passages must be 1 to 30')
        nlp = LocalNLP(a.nlp_assets,model=a.local_model,port=a.local_model_port,max_passages=a.nlp_max_passages,
                       completion=a.local_completion,gguf=a.local_gguf)
    if a.manifest:
        result = run_manifest(json.loads(a.manifest.read_bytes()), a.artifact_root,nlp=nlp)
    elif not a.source_profiles:
        p.error('--committed-handoff requires --source-profiles')
    else:
        outbox = a.original_review_outbox or a.output.with_name(a.output.name+'.original-review.jsonl')
        if a.output.exists() or outbox.resolve()==a.output.resolve():
            p.error('output and owner-review outbox must be separate new files')
        outbox.touch(exist_ok=False)
        result = run_committed_handoff(json.loads(a.committed_handoff.read_bytes()), a.artifact_root,
                                       json.loads(a.source_profiles.read_bytes()),nlp=nlp,
                                       on_review=lambda item: append_outbox(outbox,item))
    with a.output.open('x') as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')
    statuses = (*result['observations'], *result.get('skipped_observations', []))
    print(json.dumps(dict(sorted(Counter(r['processing_status'] for r in statuses).items()))))


if __name__ == '__main__':
    main()
