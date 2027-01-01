# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Bounded, anonymous OTA reads. Only explicit Path inputs are local files.

Callers authenticate the envelope and choose a private staging directory.
Neither network responses nor their names select a local path.
"""
from contextlib import closing, contextmanager
import hashlib
import http.client
import io
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time


class TransportError(ValueError):
    """A diagnostic safe to display without URLs, paths or response contents."""


class _Interrupted(Exception):
    pass


_HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')
_PROXY = 'Network policy requires offline import.'
_DARWIN_PROXY = sys.platform == 'darwin'
_TRANSIENT = (_Interrupted, TimeoutError, ConnectionError, socket.gaierror,
              ssl.SSLEOFError, http.client.IncompleteRead)


def _route(url, hosts, *, redirect=False):
    # Parse a narrow ASCII subset before any library can strip whitespace,
    # reinterpret an authority or normalize a path.
    if (not isinstance(url, str) or len(url) > 8192 or not url.startswith('https://')
            or not url.isascii() or not url.isprintable() or re.search(r'[ #\\<>"]', url)
            or ('?' in url and not redirect) or re.search(r'%(?![0-9a-fA-F]{2})', url)):
        raise TransportError('Invalid public HTTPS URL.')
    host, slash, path = url[8:].partition('/')
    if (not slash or not path or path.startswith('/') or len(host) > 253
            or host.endswith(('.localhost', '.local')) or not _HOST.fullmatch(host)
            or not isinstance(hosts, (tuple, list, frozenset))
            or host not in hosts):
        raise TransportError('Unapproved HTTPS destination.')
    return host, '/' + path


def validate_url(url: str, allowed_hosts: tuple[str, ...]) -> str:
    """Accept only public URLs on explicitly allowed, exact lower-case DNS names."""
    _route(url, allowed_hosts)
    return url


def _tls():
    # Direct connections only. Do not bypass managed routing or custom trust,
    # follow a PAC URL, or write TLS session secrets.
    overrides = {'http_proxy', 'https_proxy', 'all_proxy', 'socks_proxy', 'ssl_cert_dir',
                 'ssl_cert_file', 'requests_ca_bundle', 'curl_ca_bundle', 'sslkeylogfile'}
    if any(name.lower() in overrides and os.environ[name] for name in os.environ):
        raise TransportError(_PROXY)
    if _DARWIN_PROXY:
        try:
            settings = subprocess.check_output(['/usr/sbin/scutil', '--proxy'], timeout=5,
                                               stderr=subprocess.DEVNULL, env={'LC_ALL': 'C'})
        except (OSError, subprocess.SubprocessError):
            raise TransportError(_PROXY) from None
        if b'<dictionary>' not in settings or re.search(rb'Enable\s*:\s*(?!0\b)\S', settings):
            raise TransportError(_PROXY)
    return ssl.create_default_context()


def _header(response, name):
    values = response.headers.get_all(name, [])
    if len(values) > 1:
        raise TransportError('Ambiguous HTTP headers.')
    return values[0] if values else None


@contextmanager
def _get(url, hosts, offset=0):
    headers = {'User-Agent': 'sheng-ota/1', 'Accept-Encoding': 'identity', 'Connection': 'close'}
    if offset:
        headers['Range'] = f'bytes={offset}-'
    context = _tls()
    for hop in range(4):
        host, target = _route(url, hosts, redirect=hop > 0)
        with closing(http.client.HTTPSConnection(host, timeout=20, context=context)) as connection:
            connection.request('GET', target, headers=headers)
            with connection.getresponse() as response:
                if response.headers.defects:
                    raise TransportError('Malformed HTTP headers.')
                if response.status in (301, 302, 303, 307, 308):
                    url = _header(response, 'Location') or ''
                    if url.startswith('/') and not url.startswith('//'):
                        url = 'https://' + host + url
                    continue
                if response.status in (408, 429, 500, 502, 503, 504):
                    if _header(response, 'Retry-After') is not None:
                        raise TransportError('Server requested a later retry.')
                    raise _Interrupted
                if response.status != 200 and not (offset and response.status == 206):
                    raise TransportError('Unexpected HTTP status.')
                encoding = _header(response, 'Content-Encoding')
                transfer = _header(response, 'Transfer-Encoding')
                length = _header(response, 'Content-Length')
                extent = _header(response, 'Content-Range')
                if (encoding not in (None, 'identity') or transfer not in (None, 'chunked')
                        or (transfer and length is not None) or (response.status == 200 and extent is not None)
                        or (length is not None and not re.fullmatch('[0-9]{1,12}', length))):
                    raise TransportError('Unsupported HTTP framing.')
                yield response, int(length) if length is not None else None, extent
                return
    raise TransportError('Too many HTTPS redirects.')


@contextmanager
def _redact():
    try:
        yield
    except TransportError:
        raise
    except _TRANSIENT:
        raise TransportError('Transfer interrupted. Retry the same import.') from None
    except ssl.SSLError:
        raise TransportError('TLS verification or connection failed. Try offline import.') from None
    except (OSError, ValueError, OverflowError, http.client.HTTPException):
        raise TransportError('Local file or HTTPS transfer failed.') from None


def _copy(stream, output, limit, expected):
    # read1 returns short network reads promptly. Probe one byte beyond the
    # bound, even with no declared length, without ever writing that byte.
    if expected is not None and expected > limit:
        raise TransportError('Transfer exceeds its byte limit.')
    deadline = time.monotonic() + (60 if isinstance(output, io.BytesIO) else 1800)
    count = 0
    while True:
        if time.monotonic() > deadline:
            raise _Interrupted
        block = stream.read1(min(256 * 1024, limit - count + 1))
        if not block:
            break
        count += len(block)
        if count > limit:
            raise TransportError('Transfer exceeds its byte limit.')
        output.write(block)
    if expected is not None and count != expected:
        raise _Interrupted
    if not count:
        raise TransportError('Empty response.')


_SAFE_OPEN = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)


@contextmanager
def _local(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise TransportError('Offline input must be a regular file.')
    with os.fdopen(os.open(path, os.O_RDONLY | _SAFE_OPEN), 'rb') as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise TransportError('Offline input changed.')
        yield stream, info.st_size


def read_small(source: str | Path, *, allowed_hosts: tuple[str, ...] = (),
               max_bytes: int = 65536) -> bytes:
    """Read one untrusted envelope. The caller must verify its signature.

    A declared length must match. Otherwise EOF or the final HTTP chunk ends
    the bounded read. A truncated lengthless body still needs a valid signature.
    """
    if type(max_bytes) is not int or not 0 < max_bytes <= 1024 * 1024:
        raise TransportError('Invalid envelope size limit.')
    with _redact():
        output = io.BytesIO()
        if isinstance(source, Path):
            with _local(source) as (stream, length):
                _copy(stream, output, max_bytes, length)
        else:
            validate_url(source, allowed_hosts)
            with _get(source, allowed_hosts) as (response, length, _):
                _copy(response, output, max_bytes, length)
        return output.getvalue()


def _download(url, hosts, output, size, retries):
    for attempt in range(retries + 1):
        offset = output.seek(0, os.SEEK_END)
        if offset == size:
            return
        if offset > size:
            raise TransportError('Partial file exceeds the signed size.')
        try:
            with _get(url, hosts, offset) as (response, length, extent):
                if response.status == 206:
                    if extent != f'bytes {offset}-{size - 1}/{size}':
                        raise TransportError('Wrong HTTP range.')
                else:
                    # An origin may ignore Range and send the full body.
                    offset = 0
                if length != size - offset:
                    raise TransportError('Wrong HTTP length.')
                if not offset:
                    output.seek(0)
                    output.truncate()
                _copy(response, output, length, length)
                return
        except _TRANSIENT:
            if attempt == retries:
                raise
            time.sleep(0.5 * 2 ** attempt)


def publish_once(source, target):
    """Expose exactly one name, never overwriting an existing receipt or file."""
    if source.parent != target.parent or source == target:
        raise TransportError('Unsafe publication path.')
    if sys.platform == 'win32':
        # Only used by host tests. Windows denies moving an open download.
        os.link(source, target)
        return
    # A link followed by unlink leaves an unreadable two-name file if the
    # machine resets between operations. Use the filesystem's atomic no-clobber
    # move on the actual client and fail closed on unsupported filesystems.
    import ctypes as c
    libc = c.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(target)
    if b'\0' in src or b'\0' in dst:
        raise TransportError('Invalid publication name.')
    if sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        rename = libc.renamex_np
        rename.argtypes = [c.c_char_p, c.c_char_p, c.c_uint]
        args = (src, dst, 4)  # RENAME_EXCL, XNU bsd/sys/stdio.h
    elif sys.platform == 'linux' and hasattr(libc, 'renameat2'):
        rename = libc.renameat2
        rename.argtypes = [c.c_int, c.c_char_p, c.c_int, c.c_char_p, c.c_uint]
        args = (-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise TransportError('Exclusive rename unavailable.')
    rename.restype = c.c_int
    if rename(*args) != 0:
        err = c.get_errno()
        raise OSError(err, 'Exclusive file publication failed.')


@contextmanager
def _stage(destination, sha256, size, resume):
    parent = destination.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or
            (os.name == 'posix' and (parent.st_uid != os.geteuid() or parent.st_mode & 0o022))):
        raise TransportError('Use a private staging directory.')
    if os.path.lexists(destination):
        raise TransportError('Destination already exists.')
    if resume:
        part = destination.with_name(f'.sheng-ota-{sha256}.part')
        if part == destination or (os.path.lexists(part) and not stat.S_ISREG(part.lstat().st_mode)):
            raise TransportError('Unsafe staging path.')
        fd = os.open(part, os.O_CREAT | os.O_RDWR | _SAFE_OPEN, 0o600)
    else:
        fd, name = tempfile.mkstemp(dir=destination.parent, prefix='.sheng-ota-')
        part = Path(name)
    remove = not resume
    info = None
    try:
        with os.fdopen(fd, 'r+b') as output:
            if os.name == 'posix':
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Another transfer could have published this inode before the lock.
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    not os.path.samestat(info, part.lstat()) or
                    (os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
                raise TransportError('Unsafe partial file.')
            yield output
            output.flush()
            os.fsync(fd)
            if os.fstat(fd).st_size != size:
                raise TransportError('Staging size changed.')
            output.seek(0)
            if hashlib.file_digest(output, 'sha256').hexdigest() != sha256:
                remove = True
                raise TransportError('SHA-256 mismatch. Retry from the beginning.')
            ready = part.lstat()
            if not os.path.samestat(info, ready) or ready.st_nlink != 1 or ready.st_size != size:
                raise TransportError('Staging file changed.')
            publish_once(part, destination)
            remove = sys.platform == 'win32'
    finally:
        if remove and info is not None and os.path.lexists(part) and os.path.samestat(info, part.lstat()):
            part.unlink()


def fetch(source: str | Path, destination: Path, *, sha256: str, size: int,
          allowed_hosts: tuple[str, ...] = (), max_bytes: int = 536870912,
          retries: int = 2) -> Path:
    """Publish a new verified file. Repeat the same HTTPS call after interruption."""
    if (not isinstance(sha256, str) or not re.fullmatch('[0-9a-f]{64}', sha256)
            or type(size) is not int or type(max_bytes) is not int or not 0 < size <= max_bytes <= 2**31
            or type(retries) is not int or not 0 <= retries <= 3 or not isinstance(destination, Path)):
        raise TransportError('Invalid target or transfer limits.')
    online = not isinstance(source, Path)
    if online:
        validate_url(source, allowed_hosts)
    with _redact(), _stage(destination, sha256, size, online) as output:
        if online:
            _download(source, allowed_hosts, output, size, retries)
        else:
            with _local(source) as (stream, length):
                if length != size:
                    raise TransportError('Offline file has the wrong size.')
                _copy(stream, output, size, size)
    return destination
