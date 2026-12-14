"""Durable workflow revisions and approved node implementations for the m7i cockpit."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

STORE = 'workflow-configurations.json'
ADAPTERS = {
    '1@1': {
        'A': 'forecast_workflow.admit_sources@1',
        'B': 'forecast_workflow.store_point_in_time_evidence@1',
        'K': 'forecast_regime_diagnostic.regime_stage@1',
        'N': 'forecast_workflow.next_input@1',
    },
    '2@1': dict.fromkeys(('PRICES','WINDOWS','SPLIT','ZERO','RIDGE','TFT','R'), 'forecast_eodhd_baseline.benchmark@1'),
    '3@1': dict.fromkeys(('PANEL','SPLIT','BASE','MARKET','FUSED','R'), 'forecast_signal_lab.benchmark@1'),
}


def read_store(directory):
    path = directory / STORE
    if not path.exists():
        return {'revisions': {}, 'archived': []}
    return json.loads(path.read_bytes())


def runtime(config):
    return config.get('runtime', config['key'])


def bindings(config):
    return config.get('adapter_bindings', ADAPTERS.get(runtime(config), {}))


def runnable(config, base):
    allowed = ADAPTERS.get(runtime(config), {})
    if not base or config.get('archived'):
        return set()
    if config['key'] == base['key']:
        return set(allowed)
    matched = {stage for stage, adapter in allowed.items() if bindings(config).get(stage) == adapter
               and config['model_plan'].get(stage, []) == base['model_plan'].get(stage, [])}
    # The existing holdout implementations run the entire benchmark.
    return set() if runtime(config) != '1@1' and matched != allowed.keys() else matched


def snapshot_with_revisions(feed, store):
    configs = {config['key']: dict(config) for config in feed['workflow_configurations']}
    base = dict(configs)
    for key, revision in store['revisions'].items():
        template = base.get(runtime(revision), {})
        diagram = template.get('diagram') if template.get('workflow') == revision['workflow'] else None
        configs[key] = {**revision, 'diagram': diagram, 'tests': [], 'jobs': {}, 'execution': None, 'cutoff': None}
    for config in configs.values():
        config['archived'] = config['id'] in store['archived']
        config['runtime'] = runtime(config)
        config['adapter_options'] = ADAPTERS.get(config['runtime'], {})
        config['adapter_bindings'] = bindings(config)
        config['runnable'] = sorted(runnable(config, base.get(config['runtime'])))
    return {**feed, 'workflow_configurations': list(configs.values())}


def update(directory, feed, request):
    store = read_store(directory)
    configs = {config['key']: config for config in snapshot_with_revisions(feed, store)['workflow_configurations']}
    config = configs.get(request.get('configuration'))
    if config is None:
        raise ValueError('Choose a workflow configuration')
    action = request.get('action')
    target = config['key']
    if action == 'archive':
        store['archived'] = sorted(set(store['archived']) | {config['id']})
    elif action == 'restore':
        store['archived'] = [identifier for identifier in store['archived'] if identifier != config['id']]
    elif action in {'create', 'edit_node'}:
        if len(store['revisions']) >= 200:
            raise ValueError('The workflow registry has reached its revision limit')
        record = {field: config[field] for field in ('id','name','scope','workflow','runtime')}
        record['parent_revision'] = config['key']
        record['model_plan'] = dict(config['model_plan'])
        record['adapter_bindings'] = dict(config['adapter_bindings'])
        if action == 'create':
            name = request.get('name')
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
                raise ValueError('Enter a configuration name of up to 100 characters')
            record.update(id=str(max(int(entry['id']) for entry in configs.values())+1),
                          name=name.strip(), revision=1)
        else:
            if config['archived']:
                raise ValueError('Restore the configuration before editing it')
            stage = request.get('stage')
            adapter = request.get('adapter')
            model = request.get('model')
            if stage not in record['workflow']['stages'] or not isinstance(model, str) or len(model)>700:
                raise ValueError('Choose a stage and enter a model plan of up to 700 characters')
            if adapter and adapter != config['adapter_options'].get(stage):
                raise ValueError('Choose an approved implementation for this stage')
            record['revision'] = max(entry['revision'] for entry in configs.values() if entry['id']==record['id'])+1
            record['model_plan'][stage] = [line.strip() for line in model.splitlines() if line.strip()]
            if adapter:
                record['adapter_bindings'][stage] = adapter
            else:
                record['adapter_bindings'].pop(stage, None)
        target = f"{record['id']}@{record['revision']}"
        record['key'] = target
        record['fingerprint'] = sha256(json.dumps(record,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        store['revisions'][target] = record
    else:
        raise ValueError('Unknown configuration action')
    with NamedTemporaryFile(mode='w',dir=directory,delete=False) as temp:
        path = Path(temp.name)
        json.dump(store,temp)
    try:
        path.replace(directory / STORE)
    finally:
        path.unlink(missing_ok=True)
    return {'configuration': target, 'action': action}
