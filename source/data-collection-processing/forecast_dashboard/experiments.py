"""Bind workflow execution receipts and evaluation artifacts to their configurations and tests."""
from hashlib import sha256
import json
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
from forecast_configurations import TEST, load_configurations


def read_json(path):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def checked_read(root, relative, expected):
    try:
        candidate = (root / relative).resolve(strict=True)
        if not candidate.is_relative_to(root.resolve()) or candidate.stat().st_size > 512 * 1024:
            return None
        body = candidate.read_bytes()
        if sha256(body).hexdigest() == expected:
            return json.loads(body)
    except (OSError, ValueError):
        pass
    return None


def scores(data, field):
    allowed = ('mae_by_horizon', 'pinball', 'interval_coverage', 'mean_gate_activation')
    return {name:{key:value[key] for key in allowed if key in value}
            for name,value in data.get(field, {}).items() if isinstance(value,dict)}


def archived_metrics(data, format_):
    if format_ == 'eodhd':
        return {'id':'eodhd','label':'EODHD price-only','scope':'retrospective','version':data.get('version'),
                'holdout_rows':data.get('holdout_rows'),'horizons':data.get('horizons_observed_bars',[]),
                'train_rows':data.get('train_rows'),'validation_rows':data.get('validation_rows'),
                'holdout_start':data.get('holdout_starts'),'inputs':data.get('rows_archived'),
                'methods':scores(data,'scores'),'holdout_listings':len(data.get('holdout_listing_symbols',[]))}
    if format_ == 'synthetic':
        return {'id':'synthetic','label':'Factor-fusion smoke test','scope':'synthetic','version':data.get('version'),
                'holdout_rows':data.get('test_rows'),'horizons':data.get('horizons_trading_sessions',[]),
                'train_rows':data.get('train_rows'),'validation_rows':data.get('validation_rows'),'methods':scores(data,'methods')}
    raise ValueError(f'Unknown archived evaluation format {format_}')


def workflow_metrics(data):
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('methods'), dict):
        return None
    if data.get('scope') not in {'point_in_time','retrospective','synthetic'}:
        return None
    horizons = data.get('horizons')
    if not isinstance(horizons,list) or not horizons or any(type(h) is not int or h <= 0 for h in horizons):
        return None
    if type(data.get('holdout_rows')) is not int or data['holdout_rows'] <= 0:
        return None
    methods = scores(data,'methods')
    if not methods or any(not isinstance(m.get('mae_by_horizon'), dict) for m in methods.values()):
        return None
    keys = ('scope','version','horizons','train_rows','validation_rows','holdout_rows','holdout_start','holdout_listings')
    return {**{key:data[key] for key in keys if key in data},'methods':methods}


def get_execution(directory, status, configuration, test, title):
    manifest = status['manifest']
    jobs = {stage:{k:job[k] for k in ('state','updated_at','reason','metrics','earlier_inputs') if k in job}
            for stage,job in status.get('jobs', {}).items() if stage in configuration['workflow']['stages']}
    evaluation = status.get('jobs', {}).get('R', {})
    reported = evaluation.get('artifacts', {}).get('evaluation', {})
    metrics = None
    if evaluation.get('state') == 'succeeded' and reported.get('path') == 'R/evaluation.json':
        artifact = checked_read(directory, reported['path'], reported.get('sha256'))
        metrics = workflow_metrics(artifact)
    state = ('complete' if metrics else 'running' if any(j.get('state')=='running' for j in jobs.values())
             else 'failed' if any(j.get('state')=='failed' for j in jobs.values())
             else 'blocked' if evaluation.get('state')=='blocked' or any(j.get('state')=='blocked' for j in jobs.values())
             else 'awaiting_evaluation')
    return {'test':test,'title':title,'execution':manifest['execution'],'cutoff':manifest.get('cutoff'),
            'state':state,'jobs':jobs,'metrics':metrics}


def collect(root):
    default, definitions = load_configurations()
    statuses = {}
    for path in (root / 'workflow-executions').glob('*/status.json'):
        status = read_json(path) or {}
        manifest = status.get('manifest', {})
        if manifest.get('run_id') == root.name and manifest.get('execution') == path.parent.name:
            statuses[path.parent.name] = (path.parent,status,path.stat().st_mtime)
    configs, models = [], []
    for key,config in definitions.items():
        tests = []
        for archived in config.get('archived_tests', []):
            if archived.get('configuration_sha256') != config['fingerprint']:
                continue
            if 'result' in archived:
                data = checked_read(root, archived['result'], archived['sha256'])
                metrics = archived_metrics(data, archived['format']) if data else None
                if metrics:
                    models.append({**metrics,'configuration':key,'test':archived['test']})
                tests.append({'test':archived['test'],'title':archived['title'],'execution':archived['execution'],
                              'state':'complete' if metrics else 'awaiting_evaluation','metrics':metrics,'jobs':{}})
            elif archived['execution'] in statuses:
                directory,status,_ = statuses[archived['execution']]
                manifest = status['manifest']
                if not manifest.get('configuration') and manifest['workflow_sha256'] == archived['workflow_sha256']:
                    tests.append(get_execution(directory,status,config,archived['test'],archived['title']))
        for directory,status,_ in sorted(statuses.values(),key=lambda entry:entry[2],reverse=True):
            manifest = status['manifest']
            test = manifest.get('test','')
            if manifest.get('configuration') == key and manifest.get('configuration_sha256') == config['fingerprint'] and TEST.fullmatch(test):
                tests.append(get_execution(directory,status,config,test,f'Test {test}'))
        stem = f'{config["id"]}-r{config["revision"]}-{config["fingerprint"][:12]}'
        svg = BASE / 'diagrams' / f'{stem}.svg'
        definition = BASE / 'diagrams' / f'{stem}.mmd'
        nodes = read_json(BASE / 'diagrams' / f'{stem}.nodes.json') or []
        diagram = {'image':f'/diagrams/{stem}.svg','source':definition.read_text(),'nodes':nodes} if svg.is_file() and definition.is_file() else None
        executed = [t for t in tests if t['jobs']]
        current = max(executed, key=lambda t: (t['state']=='running',statuses[t['execution']][2]),default=None)
        configs.append({**{k:config[k] for k in ('id','revision','key','name','scope','model_plan','fingerprint')},
                        'diagram':diagram,'workflow':config['workflow'],'tests':tests,
                        'execution':current['execution'] if current else None,'cutoff':current.get('cutoff') if current else None,
                        'jobs':current['jobs'] if current else {}})
    return default, configs, models
