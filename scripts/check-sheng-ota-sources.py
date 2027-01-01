#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the public-source cache with synthetic text and in-memory HTTP responses."""
from contextlib import redirect_stdout, redirect_stderr
import copy
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import sheng_ota_sources as sources
import sheng_ota_overlay as overlay

HTTP = runpy.run_path(str(SCRIPTS / 'check-sheng-ota-transport.py'))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(rows):
    return json.dumps(rows, sort_keys=True, separators=(',', ':')).encode('ascii')


def relative(row):
    return '/'.join(row[k] for k in ('repository', 'revision', 'path'))


class Sources(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = self.home/'PRIVATE'
        self.cache = self.home/'cache'
        self.directory.mkdir()
        self.lock = self.directory/'sources.json'
        self.rows = sources.locked_sources()
        self.assertEqual(len(self.rows), 8)
        self.assertEqual(sum(item['bytes'] for item in self.rows), 160022)
        self.data = [b'inert file ' + row['path'].encode('ascii') + b'\n' for row in self.rows]
        for row, data in zip(self.rows, self.data):
            row.update(sha256=sha(data), bytes=len(data))
        self.lock.write_bytes(encode(self.rows))
        self.enterContext(patch.object(sources, 'LOCK', self.lock))
        self.enterContext(patch.object(sources, 'LOCK_SHA', sha(encode(self.rows))))
        self.enterContext(patch.object(overlay, 'OTA', self.directory))
        self.enterContext(patch.object(sources.transport, '_DARWIN_PROXY', False))
        self.enterContext(patch.object(os, 'environ', {'GITHUB_TOKEN':'PRIVATE', 'GH_TOKEN':'PRIVATE'}))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls = self.enterContext(patch.object(ssl, 'create_default_context', return_value=self.context))
        self.blocked = []
        for owner, name in ((socket, 'getaddrinfo'), (socket, 'create_connection'), (socket.socket, 'connect'),
                            (subprocess, 'Popen'), (subprocess, 'run'), (subprocess, 'check_output')):
            self.blocked.append(self.enterContext(patch.object(owner, name, side_effect=AssertionError('external I/O'))))
        self.replies, self.requests = [], []
        self.connect = self.enterContext(patch.object(http.client.HTTPSConnection, 'connect', autospec=True,
                                                      side_effect=self.connection))

    def tearDown(self):
        for blocked in self.blocked:
            blocked.assert_not_called()

    def connection(self, conn):
        self.assertEqual((conn.host, conn.port, conn.timeout), ('raw.githubusercontent.com', 443, 20))
        self.assertIs(conn._context, self.context)
        self.assertTrue(conn._context.check_hostname)
        self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(self.replies, 'Unplanned connection')
        result = self.replies.pop(0)
        if isinstance(result, BaseException):
            raise result
        conn.sock = HTTP['MemorySocket'](result, self.requests)

    def path(self, i):
        return self.cache / relative(self.rows[i])

    def store(self, i, data=None):
        path = self.path(i)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(self.data[i] if data is None else data)
        return path

    def cli(self, code, *, fetch=False):
        stdout, stderr = io.StringIO(), io.StringIO()
        args = [str(self.cache)] + (['--fetch'] if fetch else [])
        with redirect_stdout(stdout), redirect_stderr(stderr):
            actual = sources.main(args)
        text = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(actual, code, text)
        for secret in ('PRIVATE', str(self.home), 'https://'):
            self.assertNotIn(secret, text)
        return text

    def test_offline_is_read_only_and_matches_overlay(self):
        self.assertIn('Missing 8', self.cli(2))
        self.assertFalse(self.cache.exists())
        for i in range(8):
            self.store(i)
        (self.cache/'sources.json').write_bytes(b'untrusted extra file')
        before = {p:p.stat().st_mtime_ns for p in self.cache.rglob('*')}
        self.assertIn('Downloaded 0', self.cli(0))
        self.assertIn('Downloaded 0', self.cli(0, fetch=True))
        self.assertEqual({p:p.stat().st_mtime_ns for p in self.cache.rglob('*')}, before)
        self.assertEqual(overlay.read_sources(self.cache),
                         {self.path(i).name:data for i, data in enumerate(self.data)})
        self.tls.assert_not_called()
        self.connect.assert_not_called()

    def test_documented_licenses_and_no_extra_cli_options(self):
        guide = (SCRIPTS.parent/'ota/SOURCES.md').read_text(encoding='utf-8')
        for row in self.rows:
            if row['path'].endswith('.md'):
                self.assertIn(relative(row), guide)
        for option in ('--f', '--url', '--token'):
            stderr = io.StringIO()
            with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
                sources.main([str(self.cache), option, 'PRIVATE'])
            self.assertEqual(error.exception.code, 2)
            self.assertNotIn('PRIVATE', stderr.getvalue())
        self.assertFalse(self.cache.exists())
        self.connect.assert_not_called()

    def test_interruption_and_authenticated_file_reuse(self):
        self.replies = [HTTP['full'](data) for data in self.data[:3]] + [KeyboardInterrupt()]
        self.cli(130, fetch=True)
        saved = [self.path(i).stat() for i in range(3)]
        self.assertFalse(self.path(3).exists())
        self.assertEqual(len([p for p in self.cache.rglob('*') if p.is_file()]), 3)
        self.replies = [HTTP['full'](data) for data in self.data[3:]]
        self.assertIn('Downloaded 5', self.cli(0, fetch=True))
        self.assertEqual(len(self.requests), 8)
        for i, request in enumerate(self.requests):
            self.assertEqual(request.split(b'\r\n')[0], ('GET /' + relative(self.rows[i]) + ' HTTP/1.1').encode())
            self.assertIn(b'Host: raw.githubusercontent.com\r\n', request)
            self.assertIn(b'Accept-Encoding: identity\r\n', request)
            for word in (b'Authorization:', b'Cookie:', b'PRIVATE', b'Referer:'):
                self.assertNotIn(word, request)
            self.assertEqual(self.path(i).read_bytes(), self.data[i])
            if i < 3:
                self.assertTrue(os.path.samestat(self.path(i).stat(), saved[i]))
        self.assertEqual(len(overlay.read_sources(self.cache)), 8)

    def test_lock_paths_revisions_and_inventory(self):
        for key, value in (('repository', 'https://other.example/evil'), ('repository', 'LoupVaillant/../evil'),
                           ('repository', 'user@raw.githubusercontent.com'), ('revision', 'main'),
                           ('revision', 'a'*39+'/'), ('path', '../other'), ('path', 'src%2fmonocypher.c'),
                           ('path', '/etc/hosts'), ('path', 'src/monocypher.c?token=PRIVATE'),
                           ('path', 'src\\monocypher.c'), ('path', 'C:/temp/source.c'),
                           ('path', 'src/x\r\nHeader:value'), ('bytes', 0), ('bytes', True),
                           ('bytes', 2**21), ('sha256', 'g'*64), ('url', 'https://other.example/PRIVATE')):
            rows = copy.deepcopy(self.rows)
            rows[0][key] = value
            self.lock.write_bytes(encode(rows))
            # The URL and path guard also stands independently of the lock pin.
            with self.subTest(key=key, value=value), patch.object(sources, 'LOCK_SHA', sha(encode(rows))):
                self.cli(2, fetch=True)
        for rows in (self.rows[:-1], [*self.rows, self.rows[-1]], [self.rows[1], *self.rows[1:]],
                     [dict(self.rows[0], revision='f'*40), *self.rows[1:]],
                     [dict(self.rows[0], sha256='a'*64), *self.rows[1:]]):
            self.lock.write_bytes(encode(rows))
            self.cli(2, fetch=True)
        raw = encode(self.rows)
        self.lock.write_bytes(raw.replace(b'[{"bytes"', b'[{"bytes":1,"bytes"', 1))
        self.cli(2, fetch=True)
        self.assertFalse(self.cache.exists())
        self.connect.assert_not_called()

    def test_existing_mismatch_prevents_any_fetch(self):
        original = self.data[-1]
        for wrong in (original[:-1], b'X' + original[1:], original + b'\n', original.replace(b'\n', b'\r\n')):
            path = self.store(7, wrong)
            self.cli(2, fetch=True)
            self.assertEqual(path.read_bytes(), wrong)
            self.assertFalse(self.path(0).exists())
        self.connect.assert_not_called()

    def test_repository_links_and_nonfiles(self):
        root = self.home/'repository'
        root.mkdir()
        (root/'.git').mkdir()
        with patch.object(sources, 'ROOT', root):
            for bad in (root, root/'cache', Path('https://other.example/cache')):
                with self.assertRaises(sources.SourceError):
                    sources.check(bad, fetch=True)
        self.cache.mkdir(mode=0o700)
        (self.cache/'.git').touch()
        self.cli(2, fetch=True)
        (self.cache/'.git').unlink()
        path = self.store(0)
        other = self.directory/'preserve'
        other.hardlink_to(path)
        self.cli(2, fetch=True)
        path.unlink()
        path.mkdir()
        self.cli(2, fetch=True)
        self.assertEqual(other.read_bytes(), self.data[0])
        self.connect.assert_not_called()

    @unittest.skipUnless(os.name == 'posix', 'POSIX symlinks and FIFO')
    def test_refuse_ancestor_or_leaf_symlink_and_fifo(self):
        self.cache.symlink_to(self.directory, target_is_directory=True)
        self.cli(2, fetch=True)
        self.cache.unlink()
        self.cache.mkdir(mode=0o700)
        child = self.cache/'LoupVaillant'
        child.symlink_to(self.directory, target_is_directory=True)
        self.cli(2, fetch=True)
        child.unlink()
        leaf = self.path(0)
        leaf.parent.mkdir(parents=True)
        leaf.symlink_to(self.directory/'not-present')
        self.cli(2, fetch=True)
        leaf.unlink()
        os.mkfifo(leaf)
        self.cli(2, fetch=True)
        self.assertEqual(list(self.directory.iterdir()), [self.lock])
        self.connect.assert_not_called()

    def test_redirect_tls_errors_and_policy(self):
        for code in (301, 302, 303, 307, 308):
            self.replies = [HTTP['reply'](b'', code, 'Location: https://raw.githubusercontent.com/PRIVATE')]
            self.cli(2, fetch=True)
        self.replies = [ssl.SSLCertVerificationError('PRIVATE')]
        self.cli(2, fetch=True)
        with patch.dict(os.environ, {'HTTPS_PROXY':'https://PRIVATE'}):
            self.cli(2, fetch=True)
        self.assertEqual(self.connect.call_count, 6)
        self.assertFalse(self.path(0).exists())

    def test_wrong_http_body_never_published(self):
        value = self.data[0]
        length = f'Content-Length: {len(value)}'
        for result in (HTTP['full'](b'x' * len(value)), HTTP['full'](value + b'x'),
                       HTTP['reply'](value[:-1], 200, length), HTTP['reply'](value + b'x'),
                       HTTP['reply'](value, 206, length), HTTP['reply'](value, 200, length, length),
                       HTTP['reply'](value, 200, length, 'Content-Encoding: gzip'),
                       HTTP['reply'](value, 200, length, 'Transfer-Encoding: chunked'),
                       HTTP['reply'](value, 200, 'Content-Range: bytes 0-1/2')):
            self.replies = [result]
            self.cli(2, fetch=True)
            self.assertFalse(self.path(0).exists())
        self.assertFalse(any(p.is_file() for p in self.cache.rglob('*')))

    def test_lengthless_bounded_responses(self):
        self.replies = [HTTP['reply'](data) for data in self.data]
        data = self.data[0]
        chunk = f'{len(data):x}\r\n'.encode() + data + b'\r\n0\r\n\r\n'
        self.replies[0] = HTTP['reply'](chunk, 200, 'Transfer-Encoding: chunked')
        self.cli(0, fetch=True)
        self.assertEqual(len(overlay.read_sources(self.cache)), 8)

    def test_competing_publisher_wins_without_overwrite(self):
        self.replies = [HTTP['full'](self.data[0])]
        publish = sources.transport.publish_once

        def race(src, dst):
            self.assertEqual(src.read_bytes(), self.data[0])
            dst.write_bytes(b'preserve')
            publish(src, dst)

        with patch.object(sources.transport, 'publish_once', side_effect=race):
            self.cli(2, fetch=True)
        self.assertEqual(self.path(0).read_bytes(), b'preserve')
        self.assertEqual(self.connect.call_count, 1)


if __name__ == '__main__':
    unittest.main()
