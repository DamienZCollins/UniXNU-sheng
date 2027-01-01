#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the external OTA source cache offline. Only --fetch requests missing public files."""
import argparse
from contextlib import closing
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'tools/sheng-ota'))
import transport

LOCK = ROOT / 'ota/sources.json'
HOST = 'raw.githubusercontent.com'
# A change to a revision, length or digest needs explicit source review.
# Hash the parsed lock so checkout line endings do not affect this pin.
LOCK_SHA = '56e4d41153add20480e465bc9cfa43ff0b26605528024f33a5d17e88a8db5ad9'
INVENTORY = {
    'LoupVaillant/Monocypher': {'src/monocypher.c', 'src/monocypher.h', 'src/optional/monocypher-ed25519.c',
                                'src/optional/monocypher-ed25519.h', 'LICENCE.md'},
    'amosnier/sha-2': {'sha-256.c', 'sha-256.h', 'LICENSE.md'},
}


class SourceError(ValueError):
    """Only predetermined diagnostics and public source names may be displayed."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'Invalid arguments. Specify a local cache and optionally --fetch.\n')


def require(ok, reason):
    if not ok:
        raise SourceError(reason)


def _regular(path, limit):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit
            and not getattr(info, 'st_file_attributes', 0) & 0x400, 'Unsafe or oversized source file.')
    with transport._local(path) as (stream, size):
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    require(os.path.samestat(info, after) and os.path.samestat(info, path.lstat()) and
            after.st_nlink == 1 and len(data) == size == info.st_size == after.st_size and
            info.st_mtime_ns == after.st_mtime_ns, 'Source changed while checking it.')
    return data


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), 'Duplicate source lock field.')
    return result


def locked_sources():
    parent = LOCK.parent.lstat()
    require(stat.S_ISDIR(parent.st_mode) and not getattr(parent, 'st_file_attributes', 0) & 0x400,
            'Use the checked-in source lock.')
    rows = json.loads(_regular(LOCK, 16384).decode('ascii'), object_pairs_hook=_unique)
    require(type(rows) is list and len(rows) == 8, 'Unexpected OTA source inventory.')
    pending = {(repo, name) for repo, files in INVENTORY.items() for name in files}
    for item in rows:
        require(type(item) is dict and item.keys() == {'repository', 'revision', 'path', 'sha256', 'bytes'} and
                all(type(item[k]) is str for k in ('repository', 'revision', 'path', 'sha256')) and
                (item['repository'], item['path']) in pending and re.fullmatch('[0-9a-f]{40}', item['revision'])
                and re.fullmatch('[0-9a-f]{64}', item['sha256']) and type(item['bytes']) is int and
                0 < item['bytes'] <= 128*1024, 'Unknown, duplicate or unsafe OTA source entry.')
        pending.remove((item['repository'], item['path']))
    canonical = json.dumps(rows, sort_keys=True, separators=(',', ':')).encode('ascii')
    require(not pending and hashlib.sha256(canonical).hexdigest() == LOCK_SHA, 'Unreviewed OTA source lock.')
    return rows


def _cache(path):
    require(isinstance(path, Path) and not path.drive.startswith('\\') and
            not str(path).startswith(('//', '\\')) and ':' not in str(path)[len(path.drive):]
            and not any(ord(c) < 32 for c in str(path)), 'Use a local cache directory.')
    if os.name == 'nt':
        require((not path.drive or path.is_absolute()) and all(
            part == '..' or (part == part.rstrip(' .') and not Path(part).is_reserved()) for part in path.parts),
            'Use a regular local Windows directory.')
    path = Path(os.path.abspath(path))
    require(path.parent != path and not path.is_relative_to(ROOT) and
            path.parts[1:2] not in [('sys',), ('dev',), ('proc',)], 'Keep the cache outside the checkout.')
    return path


def _directories(cache, parent, *, create=False):
    # Walk top down so an existing symlink, junction or nested checkout is
    # rejected before any descendant is opened or created.
    repository = ROOT.stat()
    for path in (*reversed(parent.parents), parent):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if not create:
                return False
            require(path.is_relative_to(cache), 'The cache parent directory must already exist.')
            path.mkdir(mode=0o700)
            info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400
                and not os.path.samestat(info, repository) and not os.path.lexists(path/'.git'),
                'Refusing a linked, non-directory or repository cache path.')
        if create and path.is_relative_to(cache) and os.name == 'posix':
            require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, 'Use an owner-controlled cache.')
    return True


def _verify(item, data):
    require(len(data) == item['bytes'] and hashlib.sha256(data).hexdigest() == item['sha256']
            and b'\r' not in data and b'\0' not in data, 'Source mismatch for ' + item['path'])


def _scan(cache, rows):
    missing = []
    for item in rows:
        path = cache / item['repository'] / item['revision'] / item['path']
        if not _directories(cache, path.parent) or not os.path.lexists(path):
            missing.append((item, path))
        else:
            _verify(item, _regular(path, item['bytes']))
    return missing


def _download(item):
    # No URL input, proxy credentials, cookies, redirects or keys. A direct
    # HTTPSConnection has no redirect handler and no netrc integration.
    target = '/' + '/'.join(item[k] for k in ('repository', 'revision', 'path'))
    size = item['bytes']
    with transport._redact(), closing(http.client.HTTPSConnection(HOST, context=transport._tls(), timeout=20)) as conn:
        conn.request('GET', target, headers={'Accept-Encoding':'identity', 'Connection':'close'})
        with conn.getresponse() as response:
            require(response.status == 200 and not response.headers.defects and
                    transport._header(response, 'Location') is None and
                    transport._header(response, 'Content-Range') is None and
                    transport._header(response, 'Content-Encoding') in (None, 'identity'),
                    'Expected a direct unencoded source response.')
            length = transport._header(response, 'Content-Length')
            transfer = transport._header(response, 'Transfer-Encoding')
            require(length in (None, str(size)) and (transfer is None or
                    (transfer == 'chunked' and length is None)), 'Unexpected source response length or framing.')
            out = io.BytesIO()
            transport._copy(response, out, size, size)
            data = out.getvalue()
    _verify(item, data)
    return data


def check(cache: Path, *, fetch=False):
    require(type(fetch) is bool, 'Invalid source mode.')
    cache, rows = _cache(cache), locked_sources()
    missing = _scan(cache, rows)
    if missing and not fetch:
        raise SourceError(f'Missing {len(missing)} of 8 locked files. First missing file is {missing[0][0]["path"]}.')
    for item, path in missing:
        _directories(cache, path.parent, create=True)
        data = _download(item)
        _directories(cache, path.parent, create=True)
        with transport._stage(path, item['sha256'], item['bytes'], False) as output:
            require(output.write(data) == len(data), 'Short source cache write.')
    if missing:
        require(not _scan(cache, rows), 'Incomplete OTA source cache.')
    return len(rows), sum(row['bytes'] for row in rows), len(missing)


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument('cache', type=Path, help='External cache root for the OTA source overlay')
    parser.add_argument('--fetch', action='store_true', help='Download only missing, locked public files over HTTPS')
    args = parser.parse_args(argv)
    try:
        count, size, fetched = check(args.cache, fetch=args.fetch)
    except SourceError as error:
        print(str(error), file=sys.stderr)
        return 2
    except (ValueError, OSError, RecursionError):
        print('Source cache check failed. Verify the lock, cache directory and permitted HTTPS access.', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('Interrupted. Completed files will be checked again on the next run.', file=sys.stderr)
        return 130
    print(f'Verified {count} OTA source and license files ({size} bytes). Downloaded {fetched}.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
