#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Export reviewed macOS OTA client sources or verify a detached source directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = 'sheng-ota-client.json'
MAX_FILE = 512 * 1024
LAUNCHERS = {'tools/sheng-ota/Sheng Update.command', 'tools/sheng-ota/Sheng Kernel.command'}
CLIENT = {
    'activate.py', 'apps.py', 'channel.py', 'desk.py', 'geometry.py', 'journal.py',
    'kernel_menu.py', 'kernel_update.py', 'ota_package.py', 'ota_state.py', 'transport.py',
    'updater.py', 'requirements.txt', 'requirements-kernel.txt', 'desktop.zh-CN.md',
}
# slots imports its read-only Linux evidence reader and both maintenance readers
# at module load. The macOS activation path uses only their snapshot parsers.
MEMBERS = sorted(LAUNCHERS | {'tools/sheng-ota/' + name for name in CLIENT} | {
    'LICENSE', 'board.toml', 'package/WifiFirmware.h',
    'firmware/fingerprint/manifest.json', 'firmware/wcn7850/manifest.json',
    'scripts/maintenance-boot.py', 'scripts/maintenance-slots.py',
    'scripts/maintenance-verify.sh', 'scripts/maintenance-requirements.txt',
    'tools/sheng-recovery/recovery.py', 'tools/sheng-slots/slots.py',
    'tools/sheng-slots/sheng_gpt.py', 'tools/sheng-slots/linux_capture.py',
})
FOLDERS = sorted({str(parent) for name in MEMBERS for parent in PurePosixPath(name).parents
                  if parent.parts})
PRIVATE = re.compile(rb'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|AGE-SECRET-KEY-(?:PQ-)?1[A-Z0-9]{40,}'
                     rb'|(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]{24,}')


def require(value, reason):
    if not value:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_commit(commit):
    require(type(commit) is str and re.fullmatch('[0-9a-f]{40}', commit) and commit != '0' * 40,
            'Expected a full trusted commit')


def regular(path):
    entry = path.lstat()
    require(not (getattr(entry, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and not stat.S_ISLNK(entry.st_mode), 'Linked source or directory')
    return entry


def directory(path):
    require(stat.S_ISDIR(regular(path).st_mode) and path.resolve(strict=True) == path,
            'Expected an unlinked directory')


def read(path, limit=MAX_FILE):
    before = regular(path)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 < before.st_size <= limit,
            'Invalid source type, length or link count')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags), 'rb') as handle:
        require(os.path.samestat(before, os.fstat(handle.fileno())), 'File changed during open')
        data = handle.read(limit + 1)
        after = os.fstat(handle.fileno())
    require(len(data) == before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
            and os.path.samestat(after, regular(path)), 'Unstable source file')
    return data


def mode(name, data):
    data.decode('utf-8')
    require(not any(c in data for c in (b'\0', b'\r')) and not PRIVATE.search(data),
            'Expected public UTF-8 source with LF line endings')
    if name in LAUNCHERS:
        require(data.startswith(b'#!/bin/sh\n'), 'Incorrect desktop launcher')
        return 0o755
    if name == 'scripts/maintenance-verify.sh':
        require(data.startswith(b'#!/bin/bash\n'), 'Incorrect installed-file verifier')
        return 0o755
    return 0o755 if name.endswith('.py') and data.startswith(b'#!/usr/bin/env python3\n') else 0o644


def git(root, *args):
    # No credential helper, lazy fetch, external fsmonitor or index refresh.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_LAZY_FETCH='1', GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='')
    return subprocess.run(['git', '--no-optional-locks', '--no-replace-objects', '--literal-pathspecs',
                           '-c', 'core.fsmonitor=false', '-C', str(root), *args],
                          env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=120, check=True).stdout


def clean(root, commit):
    directory(root)
    top = Path(os.fsdecode(git(root, 'rev-parse', '--show-toplevel').rstrip(b'\r\n')))
    require(top.resolve(strict=True) == root and git(root, 'rev-parse', '--verify', 'HEAD').strip() == commit.encode(),
            'Wrong checkout or commit')
    require(not git(root, 'status', '--porcelain=v1', '-z', '--untracked-files=normal', '--ignore-submodules=none'),
            'Use a clean checkout including the index and submodules')


def collect(root, commit):
    check_commit(commit)
    clean(root, commit)
    for folder in FOLDERS:
        directory(root / folder)
    listing = git(root, 'ls-tree', '-rz', '--full-tree', '--long', commit, '--', *MEMBERS)
    objects = {}
    for row in listing.split(b'\0'):
        if not row:
            continue
        head, name = row.split(b'\t', 1)
        permissions, kind, oid, size = head.split()
        name = name.decode('ascii')
        require(name in MEMBERS and name not in objects and permissions in (b'100644', b'100755')
                and kind == b'blob' and re.fullmatch(rb'[0-9a-f]{40}', oid)
                and 0 < int(size) <= MAX_FILE, 'Unexpected or non-regular Git entry')
        objects[name] = (oid.decode('ascii'), int(size))
    require(objects.keys() == set(MEMBERS), 'Incomplete tracked OTA client')
    files = {}
    for name in MEMBERS:
        oid, size = objects[name]
        data = read(root / name)
        require(len(data) == size and data == git(root, 'cat-file', 'blob', oid),
                'Working source differs from the selected Git blob')
        mode(name, data)
        files[name] = data
    clean(root, commit)
    return files


def manifest(commit, files):
    require(files.keys() == set(MEMBERS), 'Incorrect client inventory')
    entries = {name: dict(bytes=len(data), sha256=digest(data), mode=format(mode(name, data), '04o'))
               for name, data in files.items()}
    document = dict(schema=1, product='sheng-ota-client', target='sheng/26C5035r/8gb/16k',
                    commit=commit, files=entries)
    return (json.dumps(document, sort_keys=True, indent=2) + '\n').encode('ascii')


def verify(folder, commit, expected):
    """Verify from a trusted external copy of this script. No Git or client imports."""
    check_commit(commit)
    require(type(expected) is str and re.fullmatch('[0-9a-f]{64}', expected), 'Invalid manifest SHA-256')
    require(folder.is_absolute(), 'Use an absolute client path')
    directory(folder)
    raw = read(folder / MANIFEST, 65536)
    require(digest(raw) == expected, 'Manifest fingerprint mismatch')
    files = {}
    for rel in ['', *FOLDERS]:
        base = folder / rel
        directory(base)
        if os.name == 'posix':
            require(not base.lstat().st_mode & 0o022, 'Writable client directory')
        for path in base.iterdir():
            name = path.relative_to(folder).as_posix()
            if name in FOLDERS:
                continue
            if name == MANIFEST:
                permissions = 0o644
            else:
                require(name in MEMBERS, 'Unexpected file in the client')
                files[name] = read(path)
                permissions = mode(name, files[name])
            if os.name == 'posix':
                require(stat.S_IMODE(regular(path).st_mode) == permissions, 'Incorrect client permissions')
    require(manifest(commit, files) == raw == read(folder / MANIFEST, 65536),
            'Client contents, version or permissions changed')
    return expected


def write(path, data, permissions):
    with path.open('xb') as stream:
        require(stream.write(data) == len(data), 'Short client write')
        stream.flush()
        path.chmod(permissions)
        os.fsync(stream.fileno())
    require(read(path) == data, 'Client readback failed')


def export(root, folder, commit):
    require(folder.is_absolute() and not folder.is_relative_to(root) and not os.path.lexists(folder)
            and folder.name not in ('.', '..', '.git'), 'Select a new directory outside the checkout')
    directory(folder.parent)
    for ancestor in folder.parents:
        require(not os.path.lexists(ancestor / '.git'), 'Destination lies inside a checkout')
    files = collect(root, commit)
    raw = manifest(commit, files)
    # Exclusive mkdir reserves the name. A failed transfer must not overwrite
    # an existing directory or publish a valid fingerprint for a partial copy.
    folder.mkdir(mode=0o700)
    for name in FOLDERS:
        destination = folder / name
        destination.mkdir(mode=0o755)
        directory(destination)
    for name, data in files.items():
        path = folder / name
        directory(path.parent)
        write(path, data, mode(name, data))
    write(folder / MANIFEST, raw, 0o644)
    return verify(folder, commit, digest(raw))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='action', required=True)
    for name in ('export', 'verify'):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument('directory', type=Path)
        command.add_argument('--commit', required=True)
        if name == 'verify':
            command.add_argument('--manifest-sha256', required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == 'export':
            result = export(ROOT, args.directory, args.commit)
        else:
            result = verify(args.directory, args.commit, args.manifest_sha256)
    except (OSError, ValueError, subprocess.SubprocessError):
        print('Client verification failed. Check the revision, source tree, destination and file integrity.',
              file=sys.stderr)
        return 2
    print(f'Verified {len(MEMBERS)} source files at {args.commit}')
    print('Manifest SHA-256', result)
    return 0


if __name__ == '__main__':
    sys.exit(main())
