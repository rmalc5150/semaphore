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

JOB_ID = re.compile(r'[a-f0-9]{32}\Z')
TEST_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z')
FIELD = re.compile(r'[A-Za-z0-9_.\[\]-]{1,110}\Z')
ACTIVE = {'queued', 'running', 'cancelling'}
RUNNABLE = {'1@1': {'A', 'B', 'K', 'N'},
            '2@1': {'PRICES', 'WINDOWS', 'SPLIT', 'ZERO', 'RIDGE', 'TFT', 'R'},
            '3@1': {'PANEL', 'SPLIT', 'BASE', 'MARKET', 'FUSED', 'R'}}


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


def validate(request, feed):
    if not isinstance(request, dict):
        raise ValueError('Expected a JSON request object')
    kind = request.get('action')
    if kind == 'stage_plan':
        config = next((c for c in feed.get('workflow_configurations', []) if c['key'] == request.get('configuration')), None)
        if not config or request.get('stage') not in config['workflow']['stages']:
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
        if stage not in RUNNABLE.get(config['key'], set()):
            raise ValueError('This stage is waiting for an operational adapter')
        test = request.get('test')
        if not isinstance(test, str) or not TEST_ID.fullmatch(test):
            raise ValueError('Enter a test ID using letters, numbers, underscores or hyphens')
        result = {'action':kind, 'configuration':config['key'], 'fingerprint':config['fingerprint'], 'stage':stage,
                  'test':test, 'label':config['workflow']['stages'][stage]['name']}
        if config['key'] == '1@1':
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
            jobs.append(record)
        return jobs

    def submit(self, request):
        normalized = validate(request, json.loads(self.feed.read_bytes()))
        with self.lock:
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
                        elif (datetime.now(timezone.utc) - datetime.fromisoformat(status['updated_at'])).total_seconds() > 900:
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
