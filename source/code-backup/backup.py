#!/usr/bin/env python3
"""Snapshot local source files and push them to the EC2 backup branch."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from datetime import datetime, timezone

ROOT = Path('/home/ec2-user')
STATE = Path(os.environ.get('CODE_BACKUP_STATE_DIR', '/dev/shm/optima-s3/work/tmp/code-backup'))
REPO = STATE / 'repository'
REMOTE = 'git@github.com:rmalc5150/semaphore.git'
BRANCH = 'ec2-code-backup'
SSH_KEY = ROOT / '.ssh/semaphore_backup_20261113'
EXTENSIONS = {'.py', '.sh', '.bash', '.sql', '.md', '.txt', '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.service', '.timer', '.socket', '.js', '.ts', '.tsx', '.jsx', '.html', '.css', '.scss', '.rs', '.go', '.java', '.c', '.h', '.cpp', '.ipynb', '.r', '.tf', '.hcl'}
NAMES = {'Dockerfile', 'Makefile', 'Procfile', 'LICENSE', 'Pipfile', 'poetry.lock', 'uv.lock', 'package-lock.json', '.gitignore', '.dockerignore'}
SKIP = {'node_modules', '__pycache__', 'venv', 'env', 'dist', 'build', 'target', 'reports', 'certs', 'site-packages', 'mlperf-evidence-cache', 'ted-package-cache'}
# Generated or downloaded artifacts; the source that recreates them is backed up.
SEMIOTIC = Path('data-collection-processing/sandbox/semiotic')
PROFILE_SAMPLE = SEMIOTIC / 'profile-sample-50-2026-12-05'
GENERATED = {Path('data-collection-processing/constellation/expansion/public-status.json'),
             Path('data-collection-processing/constellation/status/current-source-evidence.json'),
             Path('data-collection-processing/state/s3-rollout-followup-2026-11-27.json'),
             # Downloaded by hybrid-assets/stage.py.
             Path('data-collection-processing/sandbox/semiotic/hybrid-assets/assets/e5/tokenizer.json')}
GENERATED_DIRS = {Path('data-collection-processing/constellation/status'),
                  # Local pip install targets, not project source.
                  Path('data-collection-processing/sandbox/semiotic/hybrid-assets/nlp'),
                  Path('data-collection-processing/sandbox/semiotic/hybrid-assets/packages'),
                  # Generated research handoffs and downloaded originals contain data, not source.
                  SEMIOTIC / 'news-agent-paragraph-2026-12-08/new-handoffs',
                  SEMIOTIC / 'news-agent-paragraph-2026-12-08/refreshed-handoffs',
                  SEMIOTIC / 'eodhd-industry-recovery-2026-12-10/source-originals'} | {
    PROFILE_SAMPLE / subdir / 'handoffs'
    for subdir in ('', 'supplement', 'sample50-recovery-a', 'wider-frame', 'sample50-resumed',
                   'sample50-recovery-b', 'sample50-resumed-pdf-fast', 'sample50-resumed-doi',
                   'sample50-archive-retry')
}
SECRET = re.compile(r'-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{24,}|(?i:(?:password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token)\s*[=:]\s*[\"\x27])[^\"\x27\n]{12,}[\"\x27]')

def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)

def read_local_source(path, relative):
    """Read the local source file, not its namesake in the worker's S3 workspace."""
    limit = 10 * 1024 * 1024
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None  # A disposable file can disappear after the directory scan.
    with os.fdopen(fd, 'rb') as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode):
            return None
        if before.st_size > limit:
            raise RuntimeError(f'Source file exceeds 10 MiB; review selection: {relative}')
        data = handle.read(limit + 1)
        after = os.fstat(handle.fileno())
        if (len(data) != before.st_size or after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns or after.st_ctime_ns != before.st_ctime_ns):
            raise RuntimeError(f'Source file changed during backup: {relative}')
        return data, before.st_mode & 0o111

def collect():
    files = []
    for directory, dirs, names in os.walk(ROOT, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in SKIP and not d.endswith('-build') and not os.path.islink(Path(directory) / d) and (Path(directory)/d).relative_to(ROOT) not in GENERATED_DIRS)
        for name in sorted(names):
            path = Path(directory) / name
            relative=path.relative_to(ROOT)
            # Repair captures are retained as evidence in S3. Source backup
            # keeps repair scripts/docs, not copied provider responses.
            if relative.parts[:2]==('data-collection-processing','repair-notes') and path.suffix.lower() in {'.json','.jsonl','.xml','.csv','.html'}:
                continue
            if relative.parts[0]=='product-web-rebuild' and path.suffix.lower() in {'.json','.jsonl','.txt','.xml','.csv','.html'} and name not in {'package.json','package-lock.json','tsconfig.json','requirements.txt','index.html'}:
                continue
            if relative in GENERATED:
                continue
            if name.startswith(('company-universe.v', 'company-id-registry.', 'company-admission-ledger.')) or name in {'bls-release-vintages.json', 'bls-release-bootstrap.json', 'source-schedule-inventory.json', 'patent_pilot_companies.json', 'china-verification-status.json'}:
                continue
            if os.path.islink(path) or (name.startswith('.') and name not in NAMES):
                continue
            if name not in NAMES and path.suffix.lower() not in EXTENSIONS:
                continue
            if any(x in name.lower() for x in ('credentials', 'secrets', '.env', 'token.json')):
                continue
            local = read_local_source(path, relative)
            if local is None:
                continue
            data, executable = local
            matches = SECRET.finditer(data.decode('utf-8', errors='replace'))
            if any(m.group() != 'api_key="secret-test-value"' for m in matches):
                raise RuntimeError(f'Possible embedded credential; move it to an excluded environment file first: {path.relative_to(ROOT)}')
            files.append((relative, data, executable))
    return files

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='check and list selected files without Git or network access')
    parser.add_argument('--auth-config', type=Path, help='GitHub App configuration (defaults to github-app.json when present)')
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / 'lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        files = collect()
        if args.dry_run:
            for path, _, _ in files:
                print(path)
            print(f'{len(files)} files; {sum(len(data) for _, data, _ in files):,} bytes')
            return
        os.environ.setdefault('GIT_SSH_COMMAND', f'ssh -F /dev/null -i {SSH_KEY} -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15')
        config_path = args.auth_config or Path(__file__).with_name('github-app.json')
        app = None
        if args.auth_config or config_path.exists():
            from github_app_auth import GitHubApp
            app = GitHubApp(json.loads(config_path.read_text()))
            if app.repository != 'rmalc5150/semaphore':
                raise RuntimeError('App backup target differs from the authorized repository')
            app.token()  # Validate installation and scope before touching the Git snapshot.
        remote = app.remote if app else REMOTE
        if not (REPO / '.git').exists():
            REPO.mkdir(parents=True, exist_ok=True)
            run('git', 'init', '-b', BRANCH, str(REPO))
            run('git', '-C', str(REPO), 'remote', 'add', 'origin', remote)
        def git(*commands, **kwargs):
            if app:
                kwargs['env'] = app.environment()
                return run('git', '-c', 'credential.helper=', '-c', 'http.extraHeader=', '-C', str(REPO), *commands, **kwargs)
            return run('git', '-C', str(REPO), *commands, **kwargs)
        git('remote', 'set-url', 'origin', remote)
        git('config', 'user.name', 'EC2 Code Backup')
        git('config', 'user.email', 'ec2-backup@localhost')
        # Check remote access before modifying the local snapshot.
        refs = git('ls-remote', '--heads', 'origin', f'refs/heads/{BRANCH}', stdout=subprocess.PIPE, text=True).stdout
        if refs:
            git('fetch', 'origin', BRANCH)
            git('merge', '--ff-only', 'FETCH_HEAD')
        snapshot = REPO / 'source'
        if snapshot.exists():
            shutil.rmtree(snapshot)
        manifest = []
        for path, data, executable in files:
            destination = snapshot / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            destination.chmod(0o755 if executable else 0o644)
            manifest.append({'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()})
        (REPO / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        git('add', '--all')
        changed = subprocess.run(['git', '-C', str(REPO), 'diff', '--cached', '--quiet']).returncode
        if changed == 1:
            git('commit', '-m', 'EC2 source snapshot ' + datetime.now(timezone.utc).isoformat())
        elif changed != 0:
            raise RuntimeError('Cannot inspect staged changes')
        git('push', 'origin', f'HEAD:refs/heads/{BRANCH}')
        local = git('rev-parse', 'HEAD', stdout=subprocess.PIPE, text=True).stdout.strip()
        refs = git('ls-remote', '--heads', 'origin', f'refs/heads/{BRANCH}', stdout=subprocess.PIPE, text=True).stdout.split()
        if len(refs) != 2 or refs[0] != local or refs[1] != 'refs/heads/' + BRANCH:
            raise RuntimeError('Remote backup branch does not match the local committed snapshot')
        receipt = {'checked_at': datetime.now(timezone.utc).isoformat(), 'status': 'verified',
                   'repository': 'rmalc5150/semaphore', 'branch': BRANCH, 'commit': local,
                   'files': len(files), 'source_bytes': sum(len(data) for _, data, _ in files),
                   'authentication': 'github_app' if app else 'ssh',
                   'app_id': app.app_id if app else None,
                   'installation_id': app.installation_id if app else None}
        (STATE / 'last-success.json').write_text(json.dumps(receipt, indent=2) + '\n')
        print(json.dumps(receipt), flush=True)
        print(f'Backup verified and pushed: {len(files)} files on {BRANCH}')

if __name__ == '__main__':
    main()
