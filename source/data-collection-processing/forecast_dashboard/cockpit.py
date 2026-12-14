"""Local, durable job queue for the private dashboard."""
from datetime import datetime, timezone
import json
from pathlib import Path
from queue import Queue
import re
import signal
import subprocess
from threading import Lock, Thread
from uuid import uuid4
import os
from configuration_store import read_store, snapshot_with_revisions, update

JOB_ID = re.compile(r'[a-f0-9]{32}\Z')
TEST_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z')
FIELD = re.compile(r'[A-Za-z0-9_.\[\]-]{1,110}\Z')
SHA256 = re.compile(r'[a-f0-9]{64}\Z')
PROFILE_FAMILY = re.compile(r'ME-(0[1-9]|1[0-9]|2[0-7])(?:@[0-9.]+)?\Z')
ACTIVE = {'queued', 'running', 'cancelling'}


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def write(path, data):
    partial = path.with_name(f'.{path.name}.{uuid4().hex}.tmp')
    try:
        partial.write_text(json.dumps(data, allow_nan=False) + '\n')
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{label} must be an integer from {low} to {high}')
    return value


def number(value, low, high, label):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f'{label} must be from {low} to {high}')
    return value


def instant(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('Enter a UTC cutoff')
    moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError('The cutoff requires a timezone')
    return moment.astimezone(timezone.utc).isoformat()


def metadata_batch_request(request, feed):
    items=request.get('items')
    if not isinstance(items,list) or not 1<=len(items)<=24:
        raise ValueError('Select 1 to 24 stored datapoints.')
    title=request.get('name','')
    if not isinstance(title,str) or len(title.strip())>80:
        raise ValueError('Use a batch name of up to 80 characters.')
    sources={source['id']:source for source in feed.get('sources',[])}
    archive=(feed.get('datapoints') or {}).get('sources',{})
    normalized=[]
    seen=set()
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get('catalogue_id'),str):
            raise ValueError('Select a registered catalogue route.')
        source=sources.get(item['catalogue_id'])
        if not source:
            raise ValueError('The selected source is no longer registered.')
        key=source['key']
        dataset,digest,row_sha=(item.get(field) for field in ('dataset','digest','row_sha256'))
        if not any(part['dataset']==dataset and part['sha256']==digest for part in archive.get(key,[])):
            raise ValueError('Select datapoints from a currently verified archive partition.')
        audit=source.get('audit') or {}
        if sum(route['key']==key for route in sources.values())>1 and dataset not in audit.get('datasets',[]):
            raise ValueError('This dataset is not bound to the selected catalogue route.')
        options=[source.get('profile'),audit.get('configured_profile'),*audit.get('secondary_profiles',[]),
                 *audit.get('profiles_executed',{})]
        allowed={f'ME-{match[1]}@1.1.0' for value in options if (match:=PROFILE_FAMILY.fullmatch(value or ''))}
        profiles=item.get('profiles')
        if not isinstance(profiles,list) or not profiles or any(not isinstance(p,str) or p not in allowed for p in profiles):
            raise ValueError('Choose registered engine profiles for every selected datapoint.')
        profiles=list(dict.fromkeys(profiles))
        record_id=item.get('record_id')
        if not isinstance(record_id,str) or len(record_id)>300 or not isinstance(row_sha,str) or not SHA256.fullmatch(row_sha):
            raise ValueError('The selected datapoint locator is incomplete.')
        batch=integer(item.get('batch'),1,10000000,'Stored batch number')
        offset=integer(item.get('offset'),0,2**53-1,'Record offset')
        identity=(key,dataset,digest,batch,offset)
        if identity in seen:
            raise ValueError('Each saved datapoint can appear only once in a batch.')
        seen.add(identity)
        normalized.append({'catalogue_id':source['id'],'source_key':key,'dataset':dataset,'digest':digest,
                           'batch':batch,'offset':offset,'row_sha256':row_sha,'record_id':record_id,'profiles':profiles})
    if sum(len(row['profiles']) for row in normalized)>24:
        raise ValueError('Select up to 24 datapoint and engine combinations per batch.')
    return {'action':'metadata_batch','label':title.strip() or 'Metadata batch','items':normalized}


def validate(request, feed):
    if not isinstance(request, dict):
        raise ValueError('Expected a JSON request object')
    kind = request.get('action')
    if kind == 'metadata_batch':
        return metadata_batch_request(request,feed)
    if kind in {'experiment_sample', 'experiment_run'}:
        config = next((c for c in feed.get('workflow_configurations', []) if c['key'] == request.get('configuration')), None)
        if not config or config.get('archived') or config['runtime'] != '1@1' or not {'A', 'B'} <= set(config['runnable']):
            raise ValueError('Choose a configuration with both evidence adapters enabled')
        result = {'action':kind, 'configuration':config['key'], 'fingerprint':config['fingerprint']}
        if kind == 'experiment_run':
            test, sample_job = request.get('test'), request.get('sample_job')
            if not isinstance(test, str) or not TEST_ID.fullmatch(test):
                raise ValueError('Enter a test ID using letters, numbers, underscores or hyphens')
            if not isinstance(sample_job, str) or not JOB_ID.fullmatch(sample_job):
                raise ValueError('Assign a sample before launching the test')
            stage = request.get('stage')
            if stage not in ('B', 'R') or stage not in config['workflow']['stages']:
                raise ValueError('Choose an available experiment target')
            return {**result, 'test':test, 'sample_job':sample_job, 'stage':stage,
                    'label': 'Sampled evidence check' if stage == 'B' else 'Sampled full workflow'}
        known = {s['key'] for s in feed.get('sources', []) if s.get('key')}
        exclude, weights = request.get('exclude', []), request.get('weights', {})
        if not isinstance(exclude, list) or any(not isinstance(key, str) or key not in known for key in exclude):
            raise ValueError('Exclusions must use registered source keys')
        if not isinstance(weights, dict) or weights.keys() - known or weights.keys() & set(exclude):
            raise ValueError('Weights must use registered, non-excluded source keys')
        return {**result, 'label':'Random evidence assignment', 'cutoff':instant(request.get('cutoff')),
                'size':integer(request.get('size'), 1, 100000, 'Sample size'),
                'seed':integer(request.get('seed'), 0, 2**32 - 1, 'Seed'), 'exclude':sorted(set(exclude)),
                'weights':{key:number(value, 0.1, 100, 'Source weight') for key,value in weights.items()}}
    if kind == 'stage_plan':
        config = next((c for c in feed.get('workflow_configurations', []) if c['key'] == request.get('configuration')), None)
        if not config or config.get('archived') or request.get('stage') not in config['workflow']['stages']:
            raise ValueError('Unknown configuration or stage')
        note = request.get('note')
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= 1200:
            raise ValueError('Enter a calibration note between 1 and 1,200 characters')
        return {'action':kind,'configuration':config['key'],'fingerprint':config['fingerprint'],'stage':request['stage'],
                'label':config['workflow']['stages'][request['stage']]['name'],'note':note.strip()}
    if kind == 'workflow':
        config = next((c for c in feed.get('workflow_configurations', []) if c['key'] == request.get('configuration')), None)
        if not config or request.get('stage') not in config['workflow']['stages']:
            raise ValueError('Unknown configuration or stage')
        stage = request['stage']
        if stage not in config.get('runnable', []):
            raise ValueError('This stage is waiting for an operational adapter')
        test = request.get('test')
        if not isinstance(test, str) or not TEST_ID.fullmatch(test):
            raise ValueError('Enter a test ID using letters, numbers, underscores or hyphens')
        result = {'action':kind, 'configuration':config['key'], 'fingerprint':config['fingerprint'], 'stage':stage,
                  'test':test, 'label':config['workflow']['stages'][stage]['name']}
        if config['runtime'] == '1@1':
            result['cutoff'] = instant(request.get('cutoff'))
            if stage == 'K':
                hub = request.get('hub')
                if hub not in ('TH_NP15_GEN-APND','TH_SP15_GEN-APND'):
                    raise ValueError('Choose an audited CAISO hub')
                result['hub'] = hub
                result['states'] = integer(request.get('states'), 2, 3, 'Regimes')
                result['iterations'] = integer(request.get('iterations'), 5, 40, 'Fit iterations')
            if stage == 'N':
                value = request.get('input')
                if not isinstance(value, dict) or value.get('kind') not in {'observed','hypothetical'}:
                    raise ValueError('Supply an observed or hypothetical input object')
                if not isinstance(value.get('input_id'), str) or not value['input_id'] or 'payload' not in value:
                    raise ValueError('Conditional input requires an input ID and payload')
                if value['kind'] == 'observed' and instant(value.get('known_at')) > result['cutoff']:
                    raise ValueError('Observed input was unavailable at the cutoff')
                if value['kind'] == 'hypothetical' and not value.get('scenario_id'):
                    raise ValueError('Hypothetical input requires a scenario ID')
                result['input'] = value
        else:
            result['epochs'] = integer(request.get('epochs'), 1, 20, 'Epochs')
            result['learning_rate'] = number(request.get('learning_rate'), 0.0001, 0.03, 'Learning rate')
            result['ridge_alpha'] = number(request.get('ridge_alpha'), 0.01, 100, 'Ridge penalty')
        return result
    if kind in {'source_replay', 'source_review'}:
        source = next((s for s in feed.get('sources', []) if s['id'] == request.get('source')), None)
        if not source or not source.get('audit'):
            raise ValueError('This source has no audit route')
        audit = source['audit']
        field = request.get('field') or ''
        if field and (not isinstance(field, str) or not FIELD.fullmatch(field)):
            raise ValueError('Invalid metadata field path')
        result = {'action':kind, 'source':source['id'], 'source_key':source['key'], 'field':field, 'label':source['name']}
        if kind == 'source_review':
            note = request.get('note')
            if not isinstance(note, str) or not 1 <= len(note.strip()) <= 1200:
                raise ValueError('Enter a repair note between 1 and 1,200 characters')
            result['note'] = note.strip()
        else:
            profiles = {audit.get('configured_profile'), *audit.get('secondary_profiles', []), *audit.get('profiles_executed', {})}
            profile = request.get('profile')
            if profile not in profiles or not re.fullmatch(r'ME-\d{2}@\d+\.\d+\.\d+', profile or ''):
                raise ValueError('Choose an approved profile for this route')
            result['profile'] = profile
            result['limit'] = integer(request.get('limit'), 1, 10, 'Replay sample size')
        return result
    raise ValueError('Unknown cockpit action')


class Cockpit:
    def __init__(self, directory, feed):
        self.directory = directory
        self.feed = feed
        self.lock = Lock()
        self.queue = Queue()
        self.process = None
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in sorted(directory.glob('*/request.json')):
            status = json.loads(path.read_bytes())
            if status['state'] == 'queued':
                self.queue.put(status['id'])
            elif status['state'] in {'running','cancelling'}:
                self.update(status, state='interrupted', message='The dashboard service restarted during this job.')
        Thread(target=self.work, name='cockpit-runner', daemon=True).start()

    def file(self, identifier):
        if not isinstance(identifier, str) or not JOB_ID.fullmatch(identifier):
            raise ValueError('Invalid job ID')
        return self.directory / identifier / 'request.json'

    def update(self, status, **fields):
        status.update(updated_at=stamp(), **fields)
        write(self.file(status['id']), status)

    def jobs(self):
        files = sorted(self.directory.glob('*/request.json'), key=lambda p:p.stat().st_mtime, reverse=True)[:80]
        jobs = []
        for path in files:
            record = json.loads(path.read_bytes())
            for name in ('progress', 'result'):
                extra = path.with_name(name+'.json')
                if extra.is_file() and extra.stat().st_size < 512 * 1024:
                    record[name] = json.loads(extra.read_bytes())
            if record['state'] in ACTIVE and record['request']['action'] == 'experiment_run':
                progress = path.parent / 'execution' / 'status.json'
                if progress.is_file():
                    record['stages'] = json.loads(progress.read_bytes())['jobs']
            jobs.append(record)
        return jobs

    def snapshot(self, feed):
        return snapshot_with_revisions(feed, read_store(self.directory))

    def configure(self, request):
        if not isinstance(request, dict):
            raise ValueError('Expected a configuration request')
        with self.lock:
            return update(self.directory, json.loads(self.feed.read_bytes()), request)

    def submit(self, request):
        with self.lock:
            normalized = validate(request, self.snapshot(json.loads(self.feed.read_bytes())))
            if normalized['action'] == 'experiment_run':
                source = self.file(normalized['sample_job'])
                if not source.is_file():
                    raise ValueError('Sample assignment is missing')
                sample = json.loads(source.read_bytes())
                selection = sample['request']
                if (sample['state'] != 'complete' or selection['action'] != 'experiment_sample'
                        or any(selection[k] != normalized[k] for k in ('configuration', 'fingerprint'))):
                    raise ValueError('Assign a completed sample for this configuration revision')
                result = source.with_name('result.json')
                if not result.is_file() or not source.with_name('sample.json').is_file():
                    raise ValueError('Sample receipt is missing')
                normalized.update(cutoff=selection['cutoff'], sample_sha256=json.loads(result.read_bytes())['sample_sha256'])
            if sum(j['state'] in ACTIVE for j in self.jobs()) >= 10:
                raise ValueError('The worker queue is full')
            identifier = uuid4().hex
            self.file(identifier).parent.mkdir(mode=0o700)
            status = {'id':identifier,'request':normalized,'created_at':stamp(),
                      'state':'recorded' if normalized['action'] in {'source_review','stage_plan'} else 'queued'}
            self.update(status)
            if status['state'] == 'queued':
                self.queue.put(identifier)
            return status

    def cancel(self, identifier):
        with self.lock:
            path = self.file(identifier)
            if not path.is_file():
                raise ValueError('Job not found')
            status = json.loads(path.read_bytes())
            if status['state'] == 'queued':
                self.update(status,state='cancelled')
            elif status['state'] == 'running' and self.process and self.process[0] == identifier:
                self.update(status,state='cancelling')
                self.signal(self.process[1], signal.SIGTERM)
            else:
                raise ValueError('This job is no longer cancellable')
            return status

    @staticmethod
    def signal(process, sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass

    def work(self):
        while True:
            identifier = self.queue.get()
            path = self.file(identifier)
            with self.lock:
                status = json.loads(path.read_bytes())
                if status['state'] != 'queued':
                    continue
                output = None
                try:
                    output = path.with_name('worker.log').open('wb')
                    script = Path(__file__).resolve().parent / 'control_job.py'
                    command = [str(script.parent.parent / 'runtime/bin/python3.12'), str(script), str(path.parent)]
                    child = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
                                             env={**os.environ,'OMP_NUM_THREADS':'1','MKL_NUM_THREADS':'1',
                                                  'LD_LIBRARY_PATH':str(script.parent.parent/'runtime/lib64')})
                    self.process = (identifier,child)
                    self.update(status,state='running')
                except OSError:
                    if output:
                        output.close()
                    self.update(status,state='failed',message='The worker runtime could not start.')
                    continue
            try:
                while True:
                    try:
                        child.wait(timeout=2)
                        break
                    except subprocess.TimeoutExpired:
                        current = json.loads(path.read_bytes())
                        if current['state'] == 'cancelling':
                            self.signal(child, signal.SIGKILL)
                        elif (datetime.now(timezone.utc) - datetime.fromisoformat(status['updated_at'])).total_seconds() > (
                                1800 if status['request']['action']=='metadata_batch' else 900):
                            self.signal(child, signal.SIGKILL)
                            break
                child.wait()
            finally:
                output.close()
            with self.lock:
                status = json.loads(path.read_bytes())
                self.process = None
                complete = path.with_name('result.json').is_file() and child.returncode == 0
                result = json.loads(path.with_name('result.json').read_bytes()) if complete else {}
                terminal = 'cancelled' if status['state'] == 'cancelling' else result.get('state','failed')
                self.update(status,state=terminal, message=None if terminal != 'failed' else 'The worker exited before publishing a result.')
