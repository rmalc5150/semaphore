#!/usr/bin/python3
"""Remove expired, re-downloadable caches and old archived system journals."""

import argparse
import json
import os
from pathlib import Path
import pwd
import stat
import subprocess
import time


ACCOUNT = 'ec2-user'
USER_CACHE_DIRS = (
    '.cache/pip/http',
    '.cache/pip/http-v2',
    '.cache/pip/wheels',
    '.vscode-server/data/CachedExtensionVSIXs',
)
FILE_CACHE_DAYS = 7
JOURNAL_DAYS = 14


def prune(base, cutoff, dry_run):
    if not base.is_dir() or base.resolve() != base:
        return 0, 0
    dev = base.stat().st_dev
    count = bytes_allocated = 0
    def onerror(error):
        if not isinstance(error, FileNotFoundError):
            raise error

    for _, directories, files, fd in os.fwalk(base, follow_symlinks=False, onerror=onerror):
        for name in directories[:]:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if info.st_dev == dev and stat.S_ISDIR(info.st_mode):
                    continue
            except FileNotFoundError:
                pass
            directories.remove(name)
        for name in files:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (info.st_dev != dev or not stat.S_ISREG(info.st_mode)
                        or max(info.st_mtime, info.st_ctime, info.st_atime) >= cutoff):
                    continue
                if not dry_run:
                    os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                continue  # A cache writer or another maintenance tool won the race.
            count += 1
            bytes_allocated += info.st_blocks * 512
    return count, bytes_allocated


def root_available():
    fs = os.statvfs('/')
    return fs.f_bavail * fs.f_frsize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--user-caches', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    account = pwd.getpwnam(ACCOUNT)
    if args.user_caches or os.geteuid() != 0:
        if os.geteuid() != account.pw_uid:
            parser.error(f'cache cleanup must run as {ACCOUNT}')
        cutoff = time.time() - FILE_CACHE_DAYS * 86400
        for relative in USER_CACHE_DIRS:
            count, size = prune(Path(account.pw_dir) / relative, cutoff, args.dry_run)
            print(json.dumps({'cache': relative, 'files': count, 'allocated_bytes': size,
                              'dry_run': args.dry_run}), flush=True)
        return

    before = root_available()
    subprocess.run(['/usr/bin/journalctl', '--disk-usage'], check=True)
    if not args.dry_run:
        subprocess.run(['/usr/bin/journalctl', f'--vacuum-time={JOURNAL_DAYS}d'], check=True)
        subprocess.run(['/usr/bin/dnf', '-q', 'clean', 'packages'], check=True)
    command = ['/usr/sbin/runuser', '-u', ACCOUNT, '--', '/usr/bin/python3',
               str(Path(__file__).resolve()), '--user-caches']
    if args.dry_run:
        command.append('--dry-run')
    subprocess.run(command, check=True)
    print(json.dumps({'root_available_bytes_before': before,
                      'root_available_bytes_after': root_available(),
                      'dry_run': args.dry_run}))


if __name__ == '__main__':
    main()
