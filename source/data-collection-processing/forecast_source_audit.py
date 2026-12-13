"""Audit source processing and tag provenance against the m7i forecast releases."""
import argparse
from collections import Counter
import csv
from datetime import date
import json
from pathlib import Path
import re
import unicodedata

from forecast_workflow import WORKER, clock, now, read, sha256, write

ASSIGNED = {'source_reported', 'deterministically_derived', 'model_candidate'}
HEX = re.compile(r'[a-f0-9]{64}\Z')
TAG_HEADERS = ('catalogue_id', 'source_key', 'family', 'tag', 'audited_rows', 'rows_with_value',
               'rows_with_point_in_time_value', 'values_with_evidence_reference', 'missing', 'not_applicable',
               'failed', 'source_reported', 'derived', 'model_candidate', 'methods')
FAMILY_KEYS = ('purpose', 'isic_verified', 'isic_associated', 'isic_source_group', 'entity_mention', 'free_text_mentions',
               'isic_associated_check_passed', 'isic_actor_object_candidate', 'isic_product_context', 'registry_uuid',
               'native_profile_fields', 'measurements', 'dated_measurements', 'dated_numeric_measurements',
               'measurements_with_unit', 'relationship_assertions')


def filled(value):
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and value != [] and value != {}


def dated(value):
    if isinstance(value, dict):
        value = value.get('value')
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            pass
    return None


def evidence_bound(value, row):
    return isinstance(value, dict) and bool(value.get('evidence_id') and value.get('locator')) and (
        value.get('original_sha256') == row['original_sha256'] and value.get('uri') == row['original_uri'])


def receipt_artifact(execution, stage, name):
    receipt = read(execution / stage / 'receipt.json')
    artifact = receipt['artifacts'][name]
    path = (execution / artifact['path']).resolve(strict=True)
    if (receipt['state'] != 'succeeded' or not path.is_relative_to(execution / stage)
            or sha256(path) != artifact['sha256']):
        raise ValueError(f'Invalid workflow {stage} artifact')
    return path


class RouteAudit:
    def __init__(self, info):
        self.info = info
        self.counts = Counter()
        self.flags = Counter()
        self.actual_profiles = Counter()
        self.parsers = Counter()
        self.clocks = Counter()
        self.datasets = Counter()
        self.versions = Counter()
        self.date_ranges = {}
        self.tags = {}
        self.samples = {}
        self.isic_findings = Counter()

    def add_date(self, key, value):
        day = dated(value)
        if not day:
            return
        current = self.date_ranges.setdefault(key, [day, day, 0])
        current[0] = min(current[0], day)
        current[1] = max(current[1], day)
        current[2] += 1

    def add_tag(self, family, path, status, value, evidence, method, eligible):
        store = self.tags.setdefault((family, path), (Counter(), Counter()))
        counts, methods = store
        if status in ASSIGNED and filled(value):
            counts['rows_with_value'] += 1
            counts['rows_with_point_in_time_value'] += bool(eligible)
            counts['values_with_evidence_reference'] += bool(evidence)
            names = {'source_reported': 'source_reported', 'deterministically_derived': 'derived', 'model_candidate': 'model_candidate'}
            counts[names[status]] += 1
            if method:
                methods[method] += 1
        else:
            bucket = status if status in {'not_applicable', 'failed'} else 'missing'
            counts[bucket] += 1

    def inspect(self, row, eligible, codes):
        observation = row['observation_id']
        cid = self.info['catalogue_id']
        self.counts['audited'] += 1
        self.counts['point_in_time'] += eligible
        self.counts['missing_availability'] += not bool(row['evidence_known_at_utc'])
        self.actual_profiles[row['profile_version']] += 1
        versions = json.loads(row['versions_json'])
        if versions.get('catalogue_id') is None:
            self.counts['legacy_unique_source_route'] += 1
        if (versions.get('catalogue_id', cid) != cid or
                versions.get('profile', row['profile_version']) != row['profile_version']):
            self.flags['version_or_catalogue_binding'] += 1
        for label in ('producer', 'parser', 'input_lane', 'entity_extractor', 'isic_policy', 'free_text_extractor'):
            if versions.get(label):
                self.versions[(label, versions[label])] += 1
        if versions.get('parser'):
            self.parsers[versions['parser']] += 1
        if row['clock_basis']:
            self.clocks[row['clock_basis']] += 1
        self.add_date('evidence_availability', row['evidence_known_at_utc'])
        if not (HEX.fullmatch(row['original_sha256'] or '') and row['original_uri'] and row['original_committed_receipt']):
            self.flags['missing_original_lineage'] += 1
        values = {}
        for family, value in json.loads(row['output_json']):
            values.setdefault(family, []).append(value)
        self.inspect_native(values.get('native_profile_fields', [[]])[0], row, eligible)
        coverage = values.get('processing_coverage', [{}])[0]
        if isinstance(coverage.get('free_text_coverage'), dict) and 'free_text_extractor' in versions:
            self.counts['free_text_pass'] += 1
        attestation = coverage.get('timestamp_evidence') or {}
        if (attestation.get('as_of_utc') != row['evidence_known_at_utc'] or
                attestation.get('clock_basis') != row['clock_basis']):
            self.flags['conflicting_availability_attestation'] += 1
        if coverage.get('tone') == 'not_run':
            self.counts['tone_not_run'] += 1
        self.add_date('published_from_attestation', attestation.get('source_published_at'))
        self.add_date('publisher_or_archive_retrieval', attestation.get('source_retrieved_at'))
        purpose = values.get('purpose', [None])[0]
        if purpose:
            method = purpose.get('method')
            self.counts['source_function_purpose'] += method == 'profile_publication_function'
            bound = evidence_bound(purpose.get('evidence'), row)
            self.add_tag('semantic', 'purpose', purpose.get('state'), purpose.get('value'), bound, method, eligible)
            if not bound:
                self.flags['purpose_evidence_mismatch'] += 1
        self.inspect_isic(values, row, eligible, codes)
        entity_refs = []
        local = values.get('entity_mention', [])
        free = values.get('free_text_mentions', [[]])[0]
        if local:
            entity_refs = [item.get('evidence') for item in local]
            self.add_tag('semantic', 'entity_mention', 'deterministically_derived', True,
                         all(evidence_bound(e, row) for e in entity_refs), 'versioned_entity_extractor', eligible)
            if len(local) != row['entity_mention_count'] or not all(evidence_bound(e, row) for e in entity_refs):
                self.flags['entity_count_or_evidence_mismatch'] += 1
        links = [m for m in local if (m.get('point_in_time_resolution') or {}).get('registry_uuid')]
        if len(links) != row['resolved_uuid_count']:
            self.flags['registry_link_count_mismatch'] += 1
        if links:
            self.add_tag('semantic', 'registry_uuid', 'deterministically_derived', True,
                         all(evidence_bound(m.get('identity_evidence'), row) for m in links),
                         'point_in_time_identity_resolver', eligible)
        if free:
            bound = all(bool(m.get('locator')) for m in free)
            self.add_tag('semantic', 'free_text_mentions', 'model_candidate', True, bound, 'free_text_extractor', eligible)
        checkpoints = entity_refs + ([purpose.get('evidence')] if purpose else [])
        for association in values.get('isic_associated', [[]])[0]:
            checkpoints.extend(association.get('evidence', []))
        checks = [e for e in checkpoints if evidence_bound(e, row) and e['locator'].get('type') == 'json_pointer'
                  and isinstance(e.get('text'), str) and e['text'].strip()]
        sample = self.samples
        if len(sample) < 4 or observation < max(sample):
            sample[observation] = (row['original_sha256'], checks[:12])
            if len(sample) > 4:
                del sample[max(sample)]

    def inspect_native(self, fields, row, eligible):
        self.counts['native_field_rows'] += bool(fields)
        final = {field['field_path']: field for field in fields}
        self.counts['native_field_updates'] += len(fields) - len(final)
        for path, field in final.items():
            status, value = field['status'], field['value']
            if field.get('observation_id') != row['observation_id']:
                self.flags['native_observation_binding'] += 1
            evidence = bool(field['evidence_ids'])
            if status in ASSIGNED and (not filled(value) or not evidence):
                self.flags['assigned_native_field_without_value_or_evidence'] += 1
            self.add_tag('native', path, status, value, evidence, field.get('method'), eligible)
            if status not in ASSIGNED or not filled(value):
                continue
            if path == 'dataset_key' and isinstance(value, str):
                self.datasets[value] += 1
            if path in {'event_at', 'source_published_at', 'period_start', 'period_end', 'effective_at', 'release_vintage_at'}:
                self.add_date(path, value)
            if path == 'measurements' and isinstance(value, list):
                self.add_tag('semantic', 'measurements', status, True, evidence, field.get('method'), eligible)
                dated_items = [item for item in value if isinstance(item, dict) and any(dated(item.get(k)) for k in (
                    'event_at', 'period_start', 'period_end', 'observation_at', 'observed_at', 'reference_time'))]
                if dated_items:
                    self.add_tag('semantic', 'dated_measurements', status, True, evidence, field.get('method'), eligible)
                if any(type(item.get('numeric_value')) in (int, float) for item in dated_items):
                    self.add_tag('semantic', 'dated_numeric_measurements', status, True, evidence, field.get('method'), eligible)
                if any(isinstance(item, dict) and (item.get('original_unit') or item.get('currency')) for item in value):
                    self.add_tag('semantic', 'measurements_with_unit', status, True, evidence, field.get('method'), eligible)
            if path == 'assertions' and isinstance(value, list):
                relationships = [item for item in value if item.get('assertion_class') == 'documented_relation']
                if relationships:
                    self.add_tag('semantic', 'relationship_assertions', status, True,
                                 all(item.get('evidence_ids') for item in relationships), field.get('method'), eligible)

    def inspect_isic(self, values, row, eligible, codes):
        group = values.get('isic_source_group', [None])[0]
        if group:
            ref = group.get('source_registry_evidence', {})
            bound = evidence_bound(group.get('evidence'), row) and (
                ref.get('catalog_id') == self.info['catalogue_id'] and ref.get('source_key') == row['source_key'])
            self.add_tag('semantic', 'isic_source_group', 'deterministically_derived', group.get('value'), bound,
                         group.get('method'), eligible)
            if (not bound or group.get('scope') != 'source' or
                    group.get('value') != self.info.get('source_isic') or ref.get('mapping_version') != self.info.get('source_isic_version')):
                self.flags['isic_source_group_disagrees_with_inventory'] += 1
        for family in ('isic_verified', 'isic_associated'):
            raw = values.get(family, [None])[0]
            if not raw:
                continue
            records = raw if isinstance(raw, list) else [raw]
            bound = all(r.get('evidence') and all(evidence_bound(e, row) for e in r['evidence']) for r in records)
            finding_codes = set()
            for record in records:
                code = record.get('code')
                scope = record.get('scope')
                product_context = (family == 'isic_associated' and scope == 'product_context'
                                   and record.get('association_kind') == 'product_category_candidate'
                                   and record.get('verification_status') == 'candidate')
                checks = {
                    'revision': record.get('revision') == 5,
                    'code': code in codes,
                    'section': code not in codes or codes[code] == record.get('section'),
                    'scope': scope in {'actor', 'object'} or product_context,
                    'evidence': bool(record.get('evidence')) and all(evidence_bound(e, row) for e in record.get('evidence', [])),
                }
                if family == 'isic_verified':
                    checks['review'] = bool(record.get('verification_id')) and record.get('verification_status') == 'verified'
                for check, passed in checks.items():
                    if not passed:
                        finding_codes.add((family, check, code, record.get('section'), record.get('assignment_method')))
            if finding_codes:
                self.flags[f'{family}_classification_or_evidence_mismatch'] += 1
                self.isic_findings.update(finding_codes)
            elif family == 'isic_associated':
                self.add_tag('semantic', 'isic_associated_check_passed', 'model_candidate', True, True,
                             'taxonomy_and_provenance_checks', eligible)
                scopes = {r['scope'] for r in records}
                if scopes & {'actor', 'object'}:
                    self.add_tag('semantic', 'isic_actor_object_candidate', 'model_candidate', True, True,
                                 'actor_or_object_scoped_candidate', eligible)
                if 'product_context' in scopes:
                    self.add_tag('semantic', 'isic_product_context', 'model_candidate', True, True,
                                 'product_category_candidate', eligible)
            self.add_tag('semantic', family, 'model_candidate' if family == 'isic_associated' else 'deterministically_derived',
                         True, bound, 'associated_candidate' if family == 'isic_associated' else 'reviewed_classification', eligible)

    def output(self, originals):
        samples = check_originals(self.samples, originals)
        stats = {path: self.tags.get(('semantic', path), (Counter(), Counter()))[0]['rows_with_value'] for path in FAMILY_KEYS}
        stats['native_profile_fields'] = self.counts['native_field_rows']
        inventory = self.info['inventory']
        return {**self.info, 'audited': self.counts['audited'], 'point_in_time': self.counts['point_in_time'],
                'availability_unverified': self.counts['missing_availability'], 'tag_rows': stats,
                'other_counts': dict(self.counts), 'profiles_executed': dict(self.actual_profiles), 'parsers_executed': dict(self.parsers),
                'methods_executed': {name: {v: n for (key, v), n in self.versions.items() if key == name}
                                     for name in sorted({key for key, _ in self.versions})},
                'clock_bases': dict(self.clocks), 'datasets_observed': dict(self.datasets), 'date_ranges': self.date_ranges,
                'issues': dict(self.flags), 'sample_checks': dict(samples),
                'isic_findings': [{'family': family, 'check': check, 'code': code, 'section': section,
                                   'method': method, 'rows': rows}
                                  for (family, check, code, section, method), rows in self.isic_findings.most_common()],
                'verified_metadata_rows': inventory['verified_metadata_rows']}

    def tag_rows(self):
        for (family, tag), (counts, methods) in sorted(self.tags.items()):
            result = {'catalogue_id': self.info['catalogue_id'], 'source_key': self.info['source_key'], 'family': family,
                      'tag': tag, 'audited_rows': self.counts['audited'], 'methods': json.dumps(methods, sort_keys=True)}
            for key in TAG_HEADERS[5:-1]:
                result[key] = counts[key]
            yield result


def norm(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value)).split())


def resolve_pointer(original, pointer):
    if not isinstance(pointer, str) or not pointer.startswith('/'):
        raise ValueError('Unsupported JSON pointer')
    for token in pointer[1:].split('/'):
        key = token.replace('~1', '/').replace('~0', '~')
        original = original[int(key)] if isinstance(original, list) else original[key]
    return original


def check_originals(samples, originals):
    counts = Counter(sampled_observations=len(samples))
    for digest, evidence in samples.values():
        original = originals.get(digest)
        if original is None or not original.is_file():
            counts['original_not_in_worker_cache'] += 1
            continue
        if sha256(original) != digest:
            counts['original_checksum_mismatch'] += 1
            continue
        counts['original_checksum_verified'] += 1
        if not evidence or original.stat().st_size > 32 * 1024 * 1024:
            continue
        try:
            data = read(original)
        except (ValueError, UnicodeDecodeError):
            counts['unsupported_original_for_pointer_check'] += 1
            continue
        for cited in evidence:
            try:
                raw = resolve_pointer(data, cited['locator'].get('pointer'))
                if not isinstance(raw, (str, int, float, bool)):
                    raise ValueError('Pointer does not identify a scalar')
            except (IndexError, KeyError, TypeError, ValueError):
                counts['pointer_unresolved'] += 1
                continue
            counts['literal_checks'] += 1
            if norm(cited['text']) != norm(raw):
                # Derived claims use source spans. The literal can be embedded in the native value.
                counts['literal_mismatch'] += norm(cited['text']) not in norm(raw)
    return counts


def csv_write(path, rows, headers):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def run(root, workflow, inventory_path, output):
    from pyarrow import parquet as pq
    from forecast30_worker import depth

    manifest = read(workflow / 'manifest.json')
    source_manifest = read(receipt_artifact(workflow, 'A', 'source_manifest'))
    b = pq.read_table(receipt_artifact(workflow, 'B', 'evidence'), columns=['observation_id'])
    point_in_time = set(b['observation_id'].to_pylist())
    if b.num_rows != len(point_in_time):
        raise ValueError('Duplicate observations in point-in-time snapshot')
    inventory = read(inventory_path)
    routes = {cid: RouteAudit({**info, 'catalogue_id': cid}) for cid, info in inventory['sources'].items()}
    route_ids = {}
    for cid, route in routes.items():
        route_ids.setdefault(route.info['source_key'], []).append(cid)
    codes = inventory['isic_codes']
    seen = set()
    cutoff = clock(manifest['cutoff'])
    for release in source_manifest['releases']:
        file = root / 'publication' / f"{release['batch_id']}.parquet"
        if sha256(file) != release['parquet_sha256']:
            raise ValueError(f'Batch checksum mismatch for {release["batch_id"]}')
        parquet = pq.ParquetFile(file)
        if parquet.metadata.num_rows != release['observations']:
            raise ValueError(f'Unexpected row count for {release["batch_id"]}')
        for batch in parquet.iter_batches(batch_size=1024):
            for row in batch.to_pylist():
                obs = row['observation_id']
                if obs in seen or row['batch_id'] != release['batch_id']:
                    raise ValueError(f'Invalid or duplicate observation in {release["batch_id"]}')
                seen.add(obs)
                cid = json.loads(row['versions_json']).get('catalogue_id')
                if not cid:
                    matches = route_ids.get(row['source_key'], [])
                    if len(matches) != 1:
                        raise ValueError(f'Legacy batch {release["batch_id"]} lacks an unambiguous catalogue route')
                    cid = matches[0]
                route = routes[cid]
                if route.info['source_key'] != row['source_key']:
                    raise ValueError(f'Unbound catalogue route {cid}')
                available = row['evidence_known_at_utc']
                expected = bool(row['as_of_projection_eligible'] and available and row['clock_basis'] and clock(available) <= cutoff)
                eligible = obs in point_in_time
                if eligible != expected:
                    raise ValueError('Stage B eligibility does not reconcile to the observation clock')
                route.inspect(row, eligible, codes)
    if not point_in_time <= seen:
        raise ValueError('Point-in-time snapshot includes observations outside the verified releases')
    output.mkdir(parents=True, exist_ok=True)
    originals = depth.cached_paths(root)
    sources = {cid: route.output(originals) for cid, route in routes.items()}
    issues, tag_totals, sample_totals, other = Counter(), Counter(), Counter(), Counter()
    for item in sources.values():
        issues.update(item['issues'])
        tag_totals.update(item['tag_rows'])
        sample_totals.update(item['sample_checks'])
        other.update(item['other_counts'])
    summary = {'audited_rows': len(seen), 'point_in_time_rows': len(point_in_time), 'batches': len(source_manifest['releases']),
               'catalogue_routes': len(routes), 'audited_routes': sum(bool(s['audited']) for s in sources.values()),
               'tag_rows': dict(tag_totals), 'other_counts': dict(other), 'issues': dict(issues), 'sample_checks': dict(sample_totals)}
    report = {'audited_at': now(), 'run_id': root.name, 'execution': manifest['execution'], 'cutoff': manifest['cutoff'],
              'source_manifest_sha256': sha256(workflow / 'A/source-manifest.json'), 'registry_sha256': inventory['registry_sha256'],
              'overview_sha256': inventory['overview_sha256'], 'inventory_provenance': inventory['inventory_provenance'],
              'profile_version': inventory['profile_version'], 'profiles': inventory['profiles'], 'summary': summary, 'sources': sources}
    write(output / 'report.json', report)
    csv_write(output / 'tags-by-source.csv', (tag for r in routes.values() for tag in r.tag_rows()), TAG_HEADERS)
    headings = ('catalogue_id', 'source_key', 'name', 'configured_profile', 'adapter', 'datasets', 'first_raw_publication',
                'latest_raw_publication', 'inventory_athena_rows', 'verified_metadata_rows', 'audited', 'point_in_time',
                'availability_unverified', *FAMILY_KEYS, 'actual_parsers', 'issues')
    rows = ({**{k: item.get(k) for k in headings}, **item['tag_rows'], 'adapter': item['adapter'].get('adapter'),
             'datasets': ' '.join(item['datasets']), 'inventory_athena_rows': item['inventory']['athena_committed_rows'],
             'actual_parsers': json.dumps(item['parsers_executed'], sort_keys=True), 'issues': json.dumps(item['issues'], sort_keys=True)}
            for item in sources.values())
    csv_write(output / 'sources.csv', rows, headings)
    print(json.dumps(summary, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('inventory', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip() != WORKER:
        raise SystemExit('Run the source audit on m7i')
    run(args.root.resolve(), args.workflow.resolve(), args.inventory, args.output)


if __name__ == '__main__':
    main()
