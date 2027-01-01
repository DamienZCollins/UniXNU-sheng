#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the client exporter only on invented text and a mocked Git checkout."""
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().with_name('export-sheng-ota.py')
spec = importlib.util.spec_from_file_location('client_export', SOURCE)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)
COMMIT = 'a1' * 20
OTHER = '2b' * 20
LAUNCHER = 'tools/sheng-ota/Sheng Update.command'
EXCLUDED = ('tools/sheng-ota/provision.py', 'tools/sheng-ota/publisher.py',
            'tools/sheng-ota/owner.py',
            'tools/sheng-ota/control.c', 'tools/sheng-ota/build-helper.sh',
            'tools/sheng-ota/.venv/bin/python3', 'tools/sheng-ota/private.pem',
            'tools/sheng-slots/rearm.py', 'tools/sheng-slots/repair.py', 'tools/sheng-slots/slot_transaction.py',
            'firmware/wcn7850/board.bin', 'scripts/build-maintenance.sh', 'scripts/export-sheng-ota.py')


def sample(name):
    prefix = b''
    if name.endswith('.command'):
        prefix = b'#!/bin/sh\n'
    elif name.endswith('.sh'):
        prefix = b'#!/bin/bash\n'
    elif name == 'tools/sheng-ota/updater.py':
        prefix = b'#!/usr/bin/env python3\n'
    return prefix + b'# Inert sample ' + name.encode() + b'\n'


class Export(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.work / 'invented'
        self.repo.mkdir()
        (self.repo / '.git').mkdir()
        self.output = self.work / 'new directory'
        self.enterContext(patch.object(exporter, 'ROOT', self.repo))
        self.enterContext(patch.object(subprocess, 'Popen', side_effect=AssertionError('No external programs')))
        self.commands = self.enterContext(patch.object(subprocess, 'run', side_effect=self.git))
        self.history = [b'', b'']
        self.blobs = {}
        self.entries = {}
        for index, name in enumerate(exporter.MEMBERS, 1):
            self.track(name, sample(name), f'{index:040x}')
        for name in EXCLUDED:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'Do not include this fixture\n')

    def track(self, name, data, oid):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.blobs[oid] = data
        self.entries[name] = f'100644 blob {oid} {len(data):7d}\t{name}\0'.encode()

    def git(self, command, **kwargs):
        self.assertEqual(command[0], 'git')
        self.assertNotIn('shell', kwargs)
        self.assertEqual(kwargs['env']['GIT_ALLOW_PROTOCOL'], '')
        self.assertEqual(kwargs['env']['GIT_NO_LAZY_FETCH'], '1')
        index = command.index('-C')
        self.assertEqual(Path(command[index + 1]), self.repo)
        args = command[index + 2:]
        if args == ['rev-parse', '--show-toplevel']:
            data = os.fsencode(self.repo) + b'\n'
        elif args == ['rev-parse', '--verify', 'HEAD']:
            data = COMMIT.encode() + b'\n'
        elif args[0] == 'status':
            self.assertIn('--ignore-submodules=none', args)
            self.assertIn('--untracked-files=normal', args)
            data = self.history.pop(0) if self.history else b''
        elif args[0] == 'ls-tree':
            self.assertIn(COMMIT, args)
            self.assertEqual(args[args.index('--') + 1:], exporter.MEMBERS)
            data = b''.join(self.entries.values())
        elif args[:2] == ['cat-file', 'blob']:
            data = self.blobs[args[2]]
        else:
            raise AssertionError('Unexpected Git command')
        return subprocess.CompletedProcess(command, 0, data, b'')

    def export(self):
        return exporter.export(self.repo, self.output, COMMIT)

    def test_exact_inventory_and_readback(self):
        expected = {
            'LICENSE', 'board.toml', 'package/WifiFirmware.h',
            'firmware/wcn7850/manifest.json', 'firmware/fingerprint/manifest.json',
            'scripts/maintenance-boot.py', 'scripts/maintenance-slots.py',
            'scripts/maintenance-requirements.txt', 'scripts/maintenance-verify.sh',
            'tools/sheng-recovery/recovery.py', 'tools/sheng-slots/slots.py',
            'tools/sheng-slots/sheng_gpt.py', 'tools/sheng-slots/linux_capture.py',
        } | {'tools/sheng-ota/' + item for item in (
            'Sheng Update.command', 'Sheng Kernel.command', 'activate.py', 'apps.py',
            'channel.py', 'desk.py', 'geometry.py', 'journal.py', 'kernel_menu.py',
            'kernel_update.py', 'ota_package.py', 'ota_state.py', 'transport.py',
            'updater.py', 'requirements.txt', 'requirements-kernel.txt', 'desktop.zh-CN.md')}
        self.assertEqual(len(expected), 30)
        checksum = self.export()
        raw = (self.output / exporter.MANIFEST).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), checksum)
        index = json.loads(raw)
        self.assertEqual(index['commit'], COMMIT)
        self.assertEqual(set(index['files']), expected)
        self.assertFalse(set(index['files']).intersection(EXCLUDED))
        self.assertNotIn(str(self.work).encode(), raw)
        for name in expected:
            target = self.output / name
            self.assertEqual(target.read_bytes(), sample(name))
            entry = index['files'][name]
            self.assertEqual(entry['sha256'], hashlib.sha256(sample(name)).hexdigest())
            self.assertEqual(entry['bytes'], len(sample(name)))
            executable = name.endswith(('.command', '.sh', '/updater.py'))
            self.assertEqual(entry['mode'], '0755' if executable else '0644')
            if os.name == 'posix':
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), int(entry['mode'], 8))
        self.commands.reset_mock()
        self.assertEqual(exporter.verify(self.output, COMMIT, checksum), checksum)
        self.commands.assert_not_called()
        self.assertEqual(exporter.export(self.repo, self.work / 'repeat', COMMIT), checksum)

    def test_wrong_commit_and_dirty_inputs(self):
        for commit in (OTHER, '0' * 40, 'a1' * 19, 'HEAD', '--unsafe'):
            with self.subTest(commit=commit), self.assertRaises(ValueError):
                exporter.export(self.repo, self.output, commit)
        for status in ([b'M  staged\0'], [b' M edited\0'], [b'?? extra\0'], [b'', b' M changed\0']):
            self.history = status
            with self.assertRaises(ValueError):
                self.export()
        (self.repo / 'board.toml').write_bytes(b'# modified\n')
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.output.exists())

    def test_untrusted_git_entries(self):
        row = self.entries.pop(LAUNCHER)
        with self.assertRaises(ValueError):
            self.export()
        for fake in (row.replace(b'100644', b'120000'), row.replace(b'blob', b'tree'),
                     row.replace(LAUNCHER.encode(), b'../unsafe'), row + row):
            self.entries[LAUNCHER] = fake
            with self.assertRaises(ValueError):
                self.export()
        self.assertFalse(self.output.exists())

    def test_binary_and_private_content(self):
        for invalid in (b'-----BEGIN ENCRYPTED PRIVATE KEY-----\n', b'AGE-SECRET-KEY-1' + b'X' * 50,
                        b'\x00binary', b'\xff', b'a\r\n', b'x' * (exporter.MAX_FILE + 1)):
            self.track('board.toml', invalid, 'ab' * 20)
            with self.assertRaises(ValueError):
                self.export()
        self.assertFalse(self.output.exists())

    def test_existing_directory_or_other_checkout(self):
        other = self.work / 'other'
        other.mkdir()
        (other / '.git').write_text('gitdir: ignored\n', encoding='utf-8')
        self.output.mkdir()
        marker = self.output / 'retained'
        marker.write_bytes(b'preserve')
        for path in (self.output, self.repo / 'inside', other / 'inside', Path('relative'), self.work / '.git'):
            with self.assertRaises(ValueError):
                exporter.export(self.repo, path, COMMIT)
        self.assertEqual(marker.read_bytes(), b'preserve')
        self.commands.assert_not_called()

    def test_links(self):
        source = self.repo / 'LICENSE'
        linked = self.work / 'link'
        linked.hardlink_to(source)
        with self.assertRaises(ValueError):
            self.export()
        linked.unlink()
        alias = self.work / 'alias'
        try:
            alias.symlink_to(self.work, target_is_directory=True)
        except OSError:
            if os.name != 'nt':
                raise
            return
        with self.assertRaises(ValueError):
            exporter.export(self.repo, alias / 'new', COMMIT)
        alias.unlink()
        source.rename(linked)
        source.symlink_to(linked)
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse(self.output.exists())

    def test_changed_copy_or_extra_files(self):
        expected = self.export()
        for rev, checksum in ((COMMIT, 'b' * 64), (OTHER, expected)):
            with self.assertRaises(ValueError):
                exporter.verify(self.output, rev, checksum)
        extra = self.output / 'tools/sheng-ota/unknown.py'
        extra.write_bytes(b'# unexpected')
        with self.assertRaises(ValueError):
            exporter.verify(self.output, COMMIT, expected)
        extra.unlink()
        target = self.output / LAUNCHER
        if os.name == 'posix':
            target.chmod(0o644)
            with self.assertRaises(ValueError):
                exporter.verify(self.output, COMMIT, expected)
            target.chmod(0o755)
        target.write_bytes(b'#!/bin/sh\n# replaced\n')
        with self.assertRaises(ValueError):
            exporter.verify(self.output, COMMIT, expected)
        target.unlink()
        with self.assertRaises(ValueError):
            exporter.verify(self.output, COMMIT, expected)

    def test_verify_before_environment_setup(self):
        expected = self.export()
        (self.output / 'tools/sheng-ota/.venv').mkdir()
        with self.assertRaises(ValueError):
            exporter.verify(self.output, COMMIT, expected)

    def test_replaced_manifest_and_linked_copy(self):
        expected = self.export()
        path = self.output / exporter.MANIFEST
        original = path.read_bytes()
        forged = original.replace(COMMIT.encode(), OTHER.encode())
        path.write_bytes(forged)
        for checksum in (expected, hashlib.sha256(forged).hexdigest()):
            with self.assertRaises(ValueError):
                exporter.verify(self.output, COMMIT, checksum)
        path.write_bytes(original)
        (self.work / 'external twin').hardlink_to(self.output / LAUNCHER)
        with self.assertRaises(ValueError):
            exporter.verify(self.output, COMMIT, expected)

    def test_interrupted_output_is_not_reused(self):
        with patch.object(exporter, 'write', side_effect=OSError('fixture failure')), self.assertRaises(OSError):
            self.export()
        self.assertFalse((self.output / exporter.MANIFEST).exists())
        with self.assertRaises(ValueError):
            self.export()

    def test_cli_redacts_local_paths(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(exporter.main(['export', str(self.output), '--commit', COMMIT]), 0)
            checksum = hashlib.sha256((self.output / exporter.MANIFEST).read_bytes()).hexdigest()
            self.assertEqual(exporter.main(['verify', str(self.output), '--commit', COMMIT,
                                            '--manifest-sha256', checksum]), 0)
            self.assertEqual(exporter.main(['export', str(self.output), '--commit', COMMIT]), 2)
        self.assertIn(checksum, out.getvalue())
        self.assertNotIn(str(self.work), out.getvalue())


if __name__ == '__main__':
    unittest.main()
