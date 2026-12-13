"""Versioned workflow definitions and archived experiment assignments."""
from hashlib import sha256
import json
from pathlib import Path
import re

REGISTRY = Path(__file__).with_suffix('.json')
ID = re.compile(r'[1-9]\d{0,5}\Z')
STAGE = re.compile(r'[A-Z][A-Z0-9_]{0,23}\Z')
TEST = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z')


def digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return sha256(canonical.encode()).hexdigest()


def load_configurations(path=REGISTRY):
    registry = json.loads(path.read_bytes())
    configurations = {}
    for source in registry['configurations']:
        configuration = dict(source)
        identifier, revision = configuration['id'], configuration['revision']
        if not ID.fullmatch(identifier) or type(revision) is not int or not 1 <= revision <= 999999:
            raise ValueError('Invalid configuration ID or revision')
        key = f'{identifier}@{revision}'
        if key in configurations:
            raise ValueError(f'Duplicate configuration {key}')
        if file := configuration.pop('workflow_file', None):
            if Path(file).name != file or 'workflow' in configuration:
                raise ValueError(f'Invalid workflow definition for {key}')
            configuration['workflow'] = json.loads((path.parent / file).read_bytes())
        stages = configuration['workflow']['stages']
        if not stages or not all(STAGE.fullmatch(stage) for stage in stages):
            raise ValueError(f'Invalid stage IDs for {key}')
        grouped = [stage for group in configuration['workflow']['groups'] for stage in group['stages']]
        if len(grouped) != len(stages) or set(grouped) != stages.keys():
            raise ValueError(f'Stage groups do not match the workflow for {key}')
        plan = configuration.get('model_plan', {})
        if any(stage not in stages or not isinstance(models, list) or not all(isinstance(m, str) and m for m in models)
               for stage, models in plan.items()):
            raise ValueError(f'Invalid model plan for {key}')
        configuration.update(key=key, fingerprint=digest({'key': key, 'workflow': configuration['workflow'], 'models': plan}))
        configurations[key] = configuration
    if registry['default'] not in configurations:
        raise ValueError('Default configuration is missing')
    return registry['default'], configurations


def select_configuration(key, path=REGISTRY):
    default, all_configurations = load_configurations(path)
    if key is None:
        return all_configurations[default]
    if key in all_configurations:
        return all_configurations[key]
    versions = [c for c in all_configurations.values() if c['id'] == key]
    if versions:
        return max(versions, key=lambda c: c['revision'])
    raise ValueError(f'Unknown configuration {key}')
