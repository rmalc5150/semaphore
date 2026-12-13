"""Build source route inputs for the m7i metadata audit from controller inventories."""
from collections import defaultdict
from pathlib import Path
import re

from forecast_workflow import now, read, sha256, write
from metadata_profile_inventory import HEAD, load_inventory
from metadata_profile_runner import ALLOWED, NAMES, PROFILES, VERSION as PROFILE_VERSION
from semiotic_sectors import ISIC

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT.parent / 'key.registry.json'
OVERVIEW = ROOT.parent / 'data-source-overview.txt'
RAW_CACHE = ROOT / 'state/collection-health/health-verified-batches.json'
CACHE_KEY = re.compile(r'^raw/source=([^/]+)/dataset=([^/]+)/ingestion_date=(\d{4}-\d{2}-\d{2})/')


def health_inventory():
    """Summarize the cached, independently verified raw batches by source and dataset."""
    grouped = defaultdict(dict)
    cache = read(RAW_CACHE) if RAW_CACHE.is_file() else {}
    for name, value in cache.items():
        match = CACHE_KEY.match(name)
        if not match:
            continue
        source, dataset, day = match.groups()
        summary = grouped[source].setdefault(dataset, {'batches': 0, 'rows': 0, 'first': day, 'last': day})
        summary['batches'] += 1
        summary['rows'] += value['records']
        summary['first'] = min(day, summary['first'])
        summary['last'] = max(day, summary['last'])
    return grouped


def overview_entries():
    raw = OVERVIEW.read_text()
    headings = list(HEAD.finditer(raw))
    entries = {}
    for i, heading in enumerate(headings):
        limit = headings[i + 1].start() if i + 1 < len(headings) else len(raw)
        lines = raw[heading.end():limit].splitlines()
        fields = {}
        for line in lines:
            if match := re.match(r'^    (Athena grouped|Athena|Labelled|Metadata|Daily|Historical|Monthly|First raw publication|Latest raw publication|Raw file description)\s{2,}([^\n]+)$', line):
                fields[match[1]] = match[2].strip()
        entries[heading[1]] = (heading[3], fields)
    return entries


def count(text, token):
    match = re.search(rf'(?<!\w)([\d,]+) {token}\b', text or '')
    return int(match[1].replace(',', '')) if match else None


def profile_entry(number):
    groups, fields = PROFILES[number]
    return {'label': NAMES[number], 'formats': ALLOWED[number].split(), 'groups': groups,
            'native_fields': [f'{group}.{field.removesuffix("[]")}' for group, items in fields.items() for field in items]}


def build():
    registry = read(REGISTRY)
    bindings, _ = load_inventory(OVERVIEW)
    overview = overview_entries()
    health = health_inventory()
    key_counts = defaultdict(int)
    for item in registry['sources_by_id'].values():
        key_counts[item['source_key']] += 1
    sources = {}
    for cid, item in registry['sources_by_id'].items():
        key = item['source_key']
        overview_key, text = overview.get(cid, (None, {}))
        if overview_key and overview_key != key:
            raise ValueError(f'Overview key differs from the registry for {cid}')
        binding = bindings.get(cid)
        raw = item['raw_format_parser']
        adapter = raw.get('configured_ingest_adapter') or {}
        version = item['metadata_version']
        publication = item['athena_publication']
        collection = item['collection']
        datasets = item['registered_datasets']
        cache = {ds: v for ds, v in health.get(key, {}).items() if ds in datasets}
        sources[cid] = {
            'source_key': key, 'name': item['name'], 'datasets': datasets, 'shared_source_key': key_counts[key] > 1,
            'daily_route': text.get('Daily') or collection.get('daily_route'),
            'historical_route': text.get('Historical') or collection.get('historical_route'),
            'monthly_route': text.get('Monthly') or collection.get('monthly_route'),
            'raw_description': text.get('Raw file description') or raw.get('sample_description'),
            'sample_formats': raw.get('sample_formats_mentioned') or [],
            'verified_raw_examples': len(raw.get('verified_raw_examples') or []),
            'adapter': {k: adapter.get(k) for k in ('adapter', 'adapter_version', 'contract_version', 'record_kind', 'state')},
            'configured_profile': version.get('target_profile_id'), 'secondary_profiles': version.get('secondary_profile_ids') or [],
            'routing_rule': registry['metadata_profiles_by_id'].get(version.get('target_profile_id'), {}).get('routing_rule'),
            'supported_profile': binding.primary_profile if binding else None,
            'source_isic': binding.code if binding else None, 'source_isic_basis': binding.basis if binding else None,
            'source_isic_version': binding.version if binding else None,
            'first_raw_publication': text.get('First raw publication') or item['first_raw_publication'].get('inventory_value'),
            'latest_raw_publication': text.get('Latest raw publication'),
            'raw_cache_by_dataset': cache,
            'inventory': {'athena_status': publication.get('status'),
                          'athena_committed_rows': count(text.get('Athena'), 'committed rows'),
                          'athena_registry_snapshot_rows': publication.get('committed_rows'),
                          'verified_metadata_rows': count(text.get('Labelled'), 'rows'),
                          'verified_metadata_releases': count(text.get('Labelled'), 'verified metadata releases'),
                          'athena_grouped_rows': publication.get('grouped_metadata_rows'),
                          'registered_archive_objects': publication.get('artifact_inventory_rows'),
                          'queue_status': text.get('Metadata')},
        }
    return {'built_at': now(), 'registry_sha256': sha256(REGISTRY), 'overview_sha256': sha256(OVERVIEW),
            'inventory_provenance': {k: registry['provenance'].get(k) for k in (
                'athena_committed_inventory_as_of', 'athena_grouped_readback_as_of', 'metadata_receipts_as_of', 'athena_status_scope')},
            'sources': sources, 'profile_version': PROFILE_VERSION,
            'profiles': {str(n): profile_entry(n) for n in PROFILES},
            'isic_codes': {k: (k if v['level'] == 'section' else v.get('section')) for k, v in ISIC.items()}}


if __name__ == '__main__':
    import sys
    write(Path(sys.argv[1]), build())
