#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the OTA transport against synthetic files and in-memory HTTP replies."""
import hashlib
import io
import os
from pathlib import Path
import ssl
import stat
import sys
import tempfile
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/sheng-ota'))
import transport


HOSTS = ('release.example', 'cdn.example')
URL = 'https://release.example/project/package'
REDIRECT = 'https://cdn.example/project/data?sig=PRIVATE'
DATA = b'abcdefghij'
DIGEST = hashlib.sha256(DATA).hexdigest()


def reply(body=b'', status=200, *headers):
    lines = (f'HTTP/1.1 {status} fixture', 'Connection: close', *headers, '', '')
    return '\r\n'.join(lines).encode('ascii') + body


def full(data=DATA):
    return reply(data, 200, f'Content-Length: {len(data)}')


def rest(offset):
    return reply(DATA[offset:], 206, f'Content-Length: {10 - offset}', f'Content-Range: bytes {offset}-9/10')


class MemorySocket:
    """Run the real http.client request writer and response parser without a socket."""

    def __init__(self, response, requests):
        self.response = response
        self.requests = requests

    def sendall(self, data):
        self.requests.append(data)

    def makefile(self, mode):
        return io.BytesIO(self.response)

    def close(self):
        pass


class Transport(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'PRIVATE-local'
        self.source.write_bytes(DATA)
        self.target = self.root / 'package'
        self.part = self.root / f'.sheng-ota-{DIGEST}.part'
        self.requests, self.replies = [], []
        self.enterContext(patch.object(transport.os, 'environ', {}))
        self.enterContext(patch.object(transport, '_DARWIN_PROXY', True))
        self.proxy = self.enterContext(patch.object(transport.subprocess, 'check_output',
                                                    return_value=b'<dictionary> {\n}\n'))
        self.enterContext(patch.object(transport.subprocess, 'run', side_effect=AssertionError('subprocess')))
        self.enterContext(patch.object(transport.socket, 'getaddrinfo', side_effect=AssertionError('DNS')))
        self.enterContext(patch.object(transport.socket, 'create_connection', side_effect=AssertionError('network')))
        self.sleep = self.enterContext(patch.object(transport.time, 'sleep'))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls = self.enterContext(patch.object(transport.ssl, 'create_default_context', return_value=self.context))
        self.connect = self.enterContext(patch.object(transport.http.client.HTTPSConnection, 'connect',
                                                      autospec=True, side_effect=self.connection))

    def connection(self, conn):
        self.assertIn(conn.host, HOSTS)
        self.assertEqual(conn.port, 443)
        self.assertIs(conn._context, self.context)
        self.assertTrue(conn._context.check_hostname)
        self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreater(conn.timeout, 0)
        self.assertTrue(self.replies, 'unexpected request')
        response = self.replies.pop(0)
        if isinstance(response, BaseException):
            raise response
        conn.sock = MemorySocket(response, self.requests)

    def fetch(self, source=URL, **changes):
        args = dict(size=10, sha256=DIGEST, allowed_hosts=HOSTS, retries=0)
        args.update(changes)
        return transport.fetch(source, self.target, **args)

    def read(self, source=URL, **changes):
        return transport.read_small(source, allowed_hosts=HOSTS, **changes)

    def reject(self, fn, *args, **kwargs):
        with self.assertRaises(transport.TransportError) as error:
            fn(*args, **kwargs)
        diagnostic = ''.join(traceback.format_exception(error.exception))
        for value in ('PRIVATE', str(self.root), 'https://', DIGEST):
            self.assertNotIn(value, diagnostic)

    def test_explicit_offline_path(self):
        self.assertEqual(self.read(self.source, max_bytes=10), DATA)
        self.reject(self.read, self.source, max_bytes=9)
        self.reject(self.fetch, str(self.source))
        self.reject(self.read, self.root)
        self.reject(self.fetch, self.root / 'PRIVATE-missing')
        self.reject(self.fetch, self.source, size=9)
        self.reject(self.fetch, self.source, sha256='0' * 64)
        self.assertEqual(list(self.root.iterdir()), [self.source])
        self.assertEqual(self.fetch(self.source), self.target)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(self.source.read_bytes(), DATA)
        self.proxy.assert_not_called()
        self.tls.assert_not_called()
        self.connect.assert_not_called()

    def test_target_limits(self):
        for override in ({'size': 0}, {'size': True}, {'size': 1.0}, {'max_bytes': 9}, {'max_bytes': 2**31+1},
                         {'sha256': DIGEST.upper()}, {'sha256': 'g' * 64}, {'sha256': DIGEST[:-1]},
                         {'allowed_hosts': ()}, {'retries': -1}, {'retries': 4}, {'retries': True}):
            with self.subTest(override=override):
                self.reject(self.fetch, **override)
        for limit in (0, 2**20 + 1, True):
            self.reject(self.read, max_bytes=limit)
        self.assertFalse(self.target.exists())
        self.connect.assert_not_called()

    def test_exact_hosts_and_public_urls(self):
        self.assertEqual(transport.validate_url(URL, HOSTS), URL)
        for url in ('http://release.example/x', 'file:///PRIVATE', URL+'?token=PRIVATE', URL+'#PRIVATE',
                    URL+'\r\nHeader: PRIVATE', ' '+URL, 'https://PRIVATE@release.example/x',
                    'https://release.example:443/x', 'https://release.example.evil/x', URL+'%zz',
                    'https://release.example./x', 'https://release.example\\@cdn.example/x',
                    'https://release.example//evil', 'https://rélease.example/x', 'https://127.0.0.1/x',
                    'https://[::1]/x', 'https://localhost/x', URL+'z'*8192):
            with self.subTest(url=url[:50]):
                self.reject(self.read, url)
        self.reject(transport.validate_url, URL, 'release.example')
        self.reject(transport.validate_url, 'https://127.0.0.1/x', ('127.0.0.1',))
        self.reject(transport.validate_url, 'https://host.local/x', ('host.local',))
        self.connect.assert_not_called()

    def test_no_proxy_or_trust_bypass(self):
        for key in ('HTTPS_PROXY', 'all_proxy', 'SSL_CERT_FILE', 'CURL_CA_BUNDLE', 'SSLKEYLOGFILE'):
            with patch.dict(os.environ, {key: 'PRIVATE'}):
                self.reject(self.read)
                self.assertEqual(self.read(self.source), DATA)
        for key in ('HTTPSEnable', 'ProxyAutoConfigEnable', 'ProxyAutoDiscoveryEnable', 'SOCKSEnable'):
            self.proxy.return_value = f'<dictionary> {{\n  {key} : 1\n}}'.encode()
            self.reject(self.read)
        self.proxy.side_effect = OSError('PRIVATE')
        self.reject(self.read)
        self.connect.assert_not_called()

    def test_anonymous_redirect_and_tls_error(self):
        self.replies = [reply(b'', 302, 'Location: '+REDIRECT, 'Set-Cookie: PRIVATE=1'), full()]
        self.fetch()
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertIn(b'GET /project/data?sig=PRIVATE HTTP/1.1', self.requests[1])
        self.assertIn(b'Host: cdn.example\r\n', self.requests[1])
        for request in self.requests:
            self.assertIn(b'Accept-Encoding: identity\r\n', request)
            for forbidden in (b'Authorization:', b'Referer:', b'Cookie:', b'PRIVATE=1'):
                self.assertNotIn(forbidden, request)
        self.target.unlink()
        self.replies = [reply(b'', 307, 'Location: '+REDIRECT), ssl.SSLCertVerificationError(REDIRECT)]
        self.reject(self.fetch, retries=2)
        self.sleep.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_redirect_boundaries(self):
        for target in ('http://cdn.example/x', '//cdn.example/x', 'https://other.example/x',
                       'https://PRIVATE@cdn.example/x', 'https://cdn.example:81/x', 'file:///PRIVATE'):
            self.replies = [reply(b'', 301, 'Location: '+target)]
            self.reject(self.read)
        self.replies = [reply(b'', 302, 'Location: '+URL, 'Location: '+REDIRECT)]
        self.reject(self.read)
        self.replies = [reply(b'', 308, 'Location: /next')] * 4
        self.reject(self.read)
        self.assertFalse(self.replies)

    def test_envelope_bounds_and_framing(self):
        for response in (reply(DATA), full(), reply(b'3\r\nabc\r\n7\r\ndefghij\r\n0\r\n\r\n', 200,
                                                   'Transfer-Encoding: chunked')):
            self.replies = [response]
            self.assertEqual(self.read(max_bytes=10), DATA)
        for response in (reply(DATA + b'x'), full(DATA + b'x'), full(b''), reply(), rest(2),
                         reply(b'abc', 200, 'Content-Length: 10'), reply(DATA, 200, 'Content-Length: -1'),
                         reply(DATA, 200, 'Content-Encoding: gzip'), reply(DATA, 200, 'Transfer-Encoding: gzip'),
                         reply(b'5\r\nabc', 200, 'Transfer-Encoding: chunked'),
                         reply(DATA, 200, 'Content-Length: 10', 'Transfer-Encoding: chunked'),
                         reply(DATA, 200, 'Content-Length: 10', 'Content-Length: 10'),
                         reply(DATA, 200, 'Content-Range: bytes 0-9/10'), b'PRIVATE invalid status\r\n',
                         TimeoutError(REDIRECT)):
            self.replies = [response]
            self.reject(self.read, max_bytes=10)

    def test_package_requires_size_and_digest(self):
        for response in (reply(DATA), full(DATA[:-1]), full(DATA + b'x'), full(b'x' * 10), rest(1),
                         reply(b'a\r\nabcdefghij\r\n0\r\n\r\n', 200, 'Transfer-Encoding: chunked')):
            self.replies = [response]
            self.reject(self.fetch)
            self.assertFalse(self.target.exists())
        self.replies = [full()]
        self.fetch()
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertFalse(self.part.exists())

    def test_interrupted_transfer_and_resume(self):
        self.replies = [reply(DATA[:3], 200, 'Content-Length: 10'), KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.fetch(retries=1)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.part.read_bytes(), DATA[:3])
        for extent in ('bytes 2-8/10', 'bytes 3-9/11', 'bytes 3-8/10'):
            self.replies = [reply(DATA[3:], 206, 'Content-Range: '+extent, 'Content-Length: 7')]
            self.reject(self.fetch)
            self.assertEqual(self.part.read_bytes(), DATA[:3])
        self.replies = [rest(3)]
        self.fetch()
        self.assertIn(b'Range: bytes=3-\r\n', self.requests[-1])
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertFalse(self.part.exists())

    def test_corrupt_prefix_and_range_ignored(self):
        self.replies = [reply(b'xxx', 200, 'Content-Length: 10'), rest(3)]
        self.reject(self.fetch, retries=1)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.part.exists())
        self.replies = [reply(b'xxx', 200, 'Content-Length: 10'), full()]
        self.fetch(retries=1)
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_retry_limit_and_no_retry_on_refusal(self):
        self.replies = [TimeoutError(REDIRECT), reply(b'', 503), ConnectionResetError(REDIRECT)]
        self.reject(self.fetch, retries=2)
        self.assertEqual(self.sleep.call_count, 2)
        self.replies = [reply(b'PRIVATE', 403)]
        self.reject(self.fetch, retries=2)
        self.replies = [reply(b'PRIVATE', 429, 'Retry-After: 600')]
        self.reject(self.fetch, retries=2)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertFalse(self.target.exists())

    def test_complete_partial_is_reverified_without_network(self):
        self.replies = [full()]
        with patch.object(transport, 'publish_once', side_effect=OSError('PRIVATE')):
            self.reject(self.fetch)
        self.assertEqual(self.part.read_bytes(), DATA)
        self.assertFalse(self.target.exists())
        self.fetch()
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(self.connect.call_count, 1)

    def test_changed_size_fails_even_if_digest_matches(self):
        with patch.object(os, 'fsync', side_effect=lambda fd: os.ftruncate(fd, 9)):
            self.reject(self.fetch, self.source, sha256=hashlib.sha256(DATA[:9]).hexdigest())
        self.assertFalse(self.target.exists())
        self.assertEqual(self.source.read_bytes(), DATA)

    def test_no_overwrite_even_at_publication(self):
        link = transport.publish_once

        def compete(src, dst):
            self.assertEqual(Path(src).read_bytes(), DATA)
            Path(dst).write_bytes(b'other')
            link(src, dst)

        with patch.object(transport, 'publish_once', side_effect=compete):
            self.reject(self.fetch, self.source)
        self.reject(self.fetch)
        self.assertEqual(self.target.read_bytes(), b'other')
        self.connect.assert_not_called()

    def test_partial_cannot_modify_other_file(self):
        os.link(self.source, self.part)
        self.reject(self.fetch)
        self.assertEqual(self.source.read_bytes(), DATA)
        self.assertFalse(self.target.exists())
        self.connect.assert_not_called()

    def test_simulated_posix_owner_mode_and_lock(self):
        # Run the Darwin checks on Windows too. File I/O stays in the fixture.
        def entry(info, mode, uid=501):
            fields = list(info)
            fields[stat.ST_MODE] = stat.S_IFMT(info.st_mode) | mode
            fields[stat.ST_UID] = uid
            return os.stat_result(fields)

        lstat = Path.lstat
        posix = SimpleNamespace(**vars(os))
        posix.name = 'posix'
        posix.geteuid = lambda: 501
        posix.fstat = lambda fd: entry(os.fstat(fd), file_mode, owner)
        locks = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=Mock())
        self.part.write_bytes(DATA[:3])
        dir_mode, file_mode, owner = 0o777, 0o600, 501
        with (patch.object(transport, 'os', posix), patch.dict(sys.modules, {'fcntl': locks}),
              patch.object(Path, 'lstat', lambda path: entry(lstat(path), dir_mode if path == self.root else file_mode))):
            self.reject(self.fetch)
            locks.flock.assert_not_called()
            dir_mode, owner = 0o700, 502
            self.reject(self.fetch)
            owner, file_mode = 501, 0o644
            self.reject(self.fetch)
            file_mode = 0o600
            locks.flock.side_effect = BlockingIOError('PRIVATE')
            self.reject(self.fetch)
            self.connect.assert_not_called()
            self.assertEqual(self.part.read_bytes(), DATA[:3])
            locks.flock.side_effect = None
            self.replies = [rest(3)]
            self.fetch()
            self.assertEqual(locks.flock.call_args.args[1], locks.LOCK_EX | locks.LOCK_NB)
        self.assertEqual(self.target.read_bytes(), DATA)

    @unittest.skipUnless(os.name == 'posix', 'POSIX staging permissions and special files')
    def test_permissions_and_special_files(self):
        self.part.symlink_to(self.source)
        self.reject(self.fetch)
        self.reject(self.read, self.part)
        self.part.unlink()
        os.mkfifo(self.part)
        self.reject(self.read, self.part)
        self.reject(self.fetch)
        self.part.unlink()
        self.root.chmod(0o777)
        self.reject(self.fetch, self.source)
        self.root.chmod(0o700)
        self.fetch(self.source)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
