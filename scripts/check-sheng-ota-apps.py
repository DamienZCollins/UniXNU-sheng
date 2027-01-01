#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise desktop OTA with synthetic in-memory ZIPs and stubbed macOS commands."""
import ast
from contextlib import nullcontext
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import stat
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('apps', ROOT / 'tools/sheng-ota/apps.py')
apps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apps)
REV = 'a' * 40
DESK = 'Sheng-Desk.zip'
POWER = 'Sheng-Power.zip'
TOOLS = 'Sheng-Tools.zip'


def mock_binary():
    # Empty slice headers only. There is no runnable code.
    cpus = [0x0100000c, 0x01000007]
    table = b''.join(struct.pack('>5I', cpu, 0, 48 + i * 32, 32, 0) for i, cpu in enumerate(cpus))
    slices = b''.join(struct.pack('<8I', 0xfeedfacf, cpu, 0, 2, 0, 0, 0, 0) for cpu in cpus)
    return struct.pack('>II', 0xcafebabe, 2) + table + slices


def contents(revision=REV):
    files = {name: b'test\n' for name in apps.FILES}
    for name in apps.BINARIES:
        files[name] = mock_binary()
    for name, (exe, identifier) in apps.BUNDLES.items():
        files[name + '/Contents/Info.plist'] = plistlib.dumps(
            dict(CFBundleIdentifier=identifier, CFBundleExecutable=exe, CFBundlePackageType='APPL'))
    files[apps.TOOLS_INDEX] = json.dumps(dict(schema=1, device='sheng', revision=revision,
                                             os='26C5035r', files={
        name: apps._digest(files[name]) for name in sorted(apps.TOOLS)})).encode()
    return files


def archive(files, extra=()):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as handle, warnings.catch_warnings():
        warnings.filterwarnings('ignore', message='Duplicate name:')
        entries = [(name, files[name], stat.S_IFREG | 0o644) for name in sorted(files)]
        for name, content, mode in [*entries, *extra]:
            header = zipfile.ZipInfo(name)
            header.create_system = 3
            header.external_attr = mode << 16
            handle.writestr(header, content, compress_type=zipfile.ZIP_DEFLATED)
    return data.getvalue()


def packages(files=None):
    files = contents() if files is None else files
    return {key: archive({name: files[name] for name in names}) for key, names in apps.PACKAGES.items()}


class Archives(unittest.TestCase):
    def test_source_contract(self):
        tree = ast.parse((ROOT / 'scripts/package-sheng-tools.py').read_text(encoding='utf-8'))
        assignments = {node.targets[0].id: node.value for node in tree.body
                       if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
        self.assertEqual({'Sheng-Tools/' + n for n in ast.literal_eval(assignments['MEMBERS'])}, apps.TOOLS)
        self.assertEqual(ast.literal_eval(assignments['INDEX']), apps.TOOLS_INDEX)
        for name, directory in [(apps.DESK, 'sheng-desk'), (apps.POWER, 'sheng-power')]:
            info = plistlib.loads((ROOT / 'tools' / directory / 'Info.plist').read_bytes())
            self.assertEqual((info['CFBundleExecutable'], info['CFBundleIdentifier']), apps.BUNDLES[name])
        script = (ROOT / 'tools/sheng-desk/build.sh').read_text(encoding='utf-8')
        self.assertIn('--identifier ' + apps.DESK_ID + '.display', script)

    def test_host_and_root_refusal(self):
        with patch.object(apps.sys, 'platform', 'win32'), self.assertRaises(ValueError):
            apps.status(Path('unused'))
        with patch.object(apps.sys, 'platform', 'darwin'), patch.object(os, 'getuid', return_value=0, create=True), \
                patch.object(os, 'geteuid', return_value=0, create=True), self.assertRaises(ValueError):
            apps.status(Path('unused'))

    def test_zip_names_and_types(self):
        desk = {k: v for k, v in contents().items() if k in apps.PACKAGES[DESK]}
        mode = stat.S_IFREG | 0o644
        valid = archive(desk, [(apps.DESK + '/', b'', stat.S_IFDIR | 0o755),
                               ('__MACOSX/._' + apps.DESK, b'ignored', mode)])
        self.assertEqual(apps._unpack(valid, desk.keys()), desk)
        for name in ('../out', '/out', 'C:/out', 'dir\\out', 'Sheng Desk.app//Contents/Info.plist',
                     'Sheng Desk.app/Contents/../out', 'Sheng Desk.app/Contents/Helpers/Extra.app',
                     '__MACOSX/../../out', '__MACOSX/._unknown', apps.DISPLAY.lower(), apps.DISPLAY):
            with self.subTest(name=name), self.assertRaises(ValueError):
                apps._unpack(archive(desk, [(name, b'data', mode)]), desk.keys())
        partial = {k: v for k, v in desk.items() if k != apps.DISPLAY}
        for kind in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFBLK,
                     stat.S_IFDIR, stat.S_IFREG | stat.S_ISUID):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                apps._unpack(archive(partial, [(apps.DISPLAY, b'../out', kind | 0o755)]), desk.keys())
        for bad in (valid[:-1], valid.replace(b'sheng-rotated', b'sheng\0rotated'), archive(partial),
                    archive(desk, [('unknown/', b'', stat.S_IFDIR | 0o755)])):
            with self.assertRaises(ValueError):
                apps._unpack(bad, desk.keys())

    def test_zip_limits(self):
        for payload in (archive({'f': b'o' * (512 * 1024 + 1)}),
                        archive({str(i): b'x' for i in range(201)}), b'invalid'):
            with self.assertRaises(ValueError):
                apps._unpack(payload, {'f'})

    def test_bundle_and_tools(self):
        apps._validate(contents(), REV)
        for app in apps.BUNDLES:
            for key in ('CFBundleIdentifier', 'CFBundlePackageType', 'CFBundleExecutable'):
                files = contents()
                path = app + '/Contents/Info.plist'
                info = plistlib.loads(files[path])
                info[key] = 'wrong'
                files[path] = plistlib.dumps(info)
                with self.subTest(app=app, key=key), self.assertRaises(ValueError):
                    apps._validate(files, REV)
        for name in [*apps.BINARIES, apps.TOOLS_INDEX, next(iter(apps.TOOLS))]:
            files = contents()
            files[name] = b'bad\0'
            with self.subTest(name=name), self.assertRaises(ValueError):
                apps._validate(files, REV)
        for key, value in (('revision', 'b' * 40), ('device', 'unknown'), ('os', 'other'),
                           ('files', {}), ('schema', True)):
            files = contents()
            index = json.loads(files[apps.TOOLS_INDEX])
            index[key] = value
            files[apps.TOOLS_INDEX] = json.dumps(index).encode()
            with self.subTest(key=key), self.assertRaises(ValueError):
                apps._validate(files, REV)
        files = contents()
        files[apps.TOOLS_INDEX] = files[apps.TOOLS_INDEX].replace(b'"schema":', b'"schema":1,"schema":')
        with self.assertRaises(ValueError):
            apps._validate(files, REV)


class Desktop(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = home / 'Applications' / 'Sheng OTA'
        self.packages = packages()
        self.enterContext(patch.object(apps, '_owner', return_value=home.stat().st_uid))
        self.run_command = self.enterContext(patch.object(apps.subprocess, 'run'))
        if os.name == 'nt':
            # Windows has no POSIX modes, flock or atomic replacement of directory
            # junctions. Exercise link targets and readback using real temporary links.
            self.enterContext(patch.object(apps, '_locked', return_value=nullcontext()))
            self.enterContext(patch.object(apps, '_sync'))
            self.enterContext(patch.object(apps, '_mode', return_value=0o666))

            def directory(path, uid, **kwargs):
                entry = path.lstat()
                apps._require(stat.S_ISDIR(entry.st_mode) and entry.st_uid == uid, 'Unsafe directory')

            replace = os.replace

            def replace_link(src, dst):
                self.assertEqual(dst, self.root / 'current')
                if dst.is_symlink():
                    dst.unlink()
                replace(src, dst)

            self.enterContext(patch.object(apps, '_directory', side_effect=directory))
            self.enterContext(patch.object(os, 'replace', side_effect=replace_link))

    def install(self, sequence=1, revision=REV, archives=None):
        return apps.install(self.root, sequence, revision, self.packages if archives is None else archives)

    def test_install_verify_and_retry(self):
        self.assertEqual(apps.status(self.root), dict(sequence=None, revision=None, previous=None, current=None))
        self.assertFalse(self.root.exists())
        expected = dict(sequence=1, revision=REV, previous=None, current=str(self.root / 'current'))
        self.assertEqual(self.install(), expected)
        commands = [call.args[0] for call in self.run_command.call_args_list]
        self.assertEqual(commands[0][:3], ('/usr/bin/xattr', '-rw', 'com.apple.quarantine'))
        self.assertEqual(len(commands), 6)
        for cmd in commands[1:]:
            self.assertEqual(cmd[:4], ('/usr/bin/codesign', '--verify', '--strict', '--all-architectures'))
        self.assertIn('--deep', commands[-1])
        for cmd, name, identifier in zip(commands[1:5],
                                         (apps.DISPLAY, apps.EMBEDDED, apps.POWER, apps.DESK),
                                         (apps.DESK_ID + '.display', apps.POWER_ID, apps.POWER_ID, apps.DESK_ID)):
            self.assertEqual(cmd[4:6], ('-R', f'=identifier "{identifier}"'))
            self.assertTrue(Path(cmd[-1]).as_posix().endswith('/' + name))
        self.assertEqual(self.install(), expected)
        changed = contents()
        changed[apps.DISPLAY] += b'changed'
        with self.assertRaises(ValueError):
            self.install(archives=packages(changed))
        same = contents()
        extra = ('__MACOSX/._' + apps.DESK, b'ignored', stat.S_IFREG | 0o644)
        repacked = dict(self.packages)
        repacked[DESK] = archive({n: same[n] for n in apps.PACKAGES[DESK]}, [extra])
        with self.assertRaises(ValueError):
            self.install(archives=repacked)
        with self.assertRaises(ValueError):
            apps.rollback(self.root)
        self.assertEqual(apps.status(self.root), expected)

    def test_invalid_inputs(self):
        for bad in (0, -1, True, 1.0, 2**53, 10**19):
            with self.assertRaises(ValueError):
                self.install(bad)
        for bad in ({}, {POWER: b'bad'}, dict(self.packages, other=b'bad')):
            with self.assertRaises(ValueError):
                self.install(archives=bad)
        with self.assertRaises(ValueError):
            self.install(revision='b' * 40)
        self.assertFalse(self.root.exists())
        self.run_command.assert_not_called()

    def test_rollback_and_replay(self):
        one = self.install()
        first = self.root / os.readlink(self.root / 'current')
        two = self.install(2, 'b' * 40, packages(contents('b' * 40)))
        self.assertEqual(two['previous'], 1)
        self.assertEqual(self.install(3)['previous'], 2)
        self.assertTrue((first / apps.DISPLAY).is_file())
        self.assertEqual(apps.rollback(self.root), two)
        self.assertEqual(apps.rollback(self.root), one)
        for sequence in (1, 2, 3):
            with self.assertRaises(ValueError):
                self.install(sequence)
        self.assertEqual(self.install(4)['previous'], 1)
        self.assertEqual(apps.rollback(self.root), one)
        with self.assertRaises(ValueError):
            self.install(3)

    def test_rejected_signature_and_rollback(self):
        one = self.install()
        for failure in (subprocess.CalledProcessError(1, 'stub'), subprocess.TimeoutExpired('stub', 30)):
            self.run_command.side_effect = [None, None, failure]
            with self.assertRaises(ValueError):
                self.install(2)
            self.assertEqual(apps.status(self.root), one)
            self.assertFalse(any(self.root.glob('.prepare-*')))
        self.run_command.side_effect = None
        two = self.install(2)
        self.run_command.side_effect = subprocess.CalledProcessError(1, 'stub')
        with self.assertRaises(ValueError):
            apps.rollback(self.root)
        self.assertEqual(apps.status(self.root), two)

    def test_quarantine_failure_is_private(self):
        self.run_command.side_effect = FileNotFoundError('example-private-folder')
        with self.assertRaises(ValueError) as error:
            self.install()
        self.assertNotIn('example-private-folder', str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)
        self.assertEqual(self.run_command.call_count, 1)
        self.assertIsNone(apps.status(self.root)['current'])
        self.assertFalse(any(self.root.iterdir()))

    def test_first_switch_failure_and_busy_lock(self):
        with patch.object(apps, '_locked', side_effect=BlockingIOError), self.assertRaises(BlockingIOError):
            self.install()
        self.run_command.assert_not_called()
        with patch.object(apps, 'status', side_effect=ValueError('readback')), self.assertRaises(ValueError):
            self.install()
        self.assertIsNone(apps.status(self.root)['sequence'])
        self.assertFalse(os.path.lexists(self.root / 'current'))
        self.assertEqual(self.install()['sequence'], 1)

    def test_failed_switch_and_recovery(self):
        one = self.install()
        with patch.object(apps, '_publish', side_effect=OSError('interrupted')), self.assertRaises(OSError):
            self.install(2)
        self.assertEqual(apps.status(self.root), one)
        with patch.object(apps, 'status', side_effect=ValueError('readback')), self.assertRaises(ValueError):
            self.install(2)
        self.assertEqual(apps.status(self.root), one)
        self.assertEqual(self.install(2)['previous'], 1)
        with patch.object(apps, 'status', side_effect=ValueError('readback')), self.assertRaises(ValueError):
            apps.rollback(self.root)
        self.assertEqual(apps.status(self.root)['sequence'], 2)
        self.assertEqual(apps.rollback(self.root), one)

    def test_damaged_release_and_links(self):
        one = self.install()
        first = self.root / os.readlink(self.root / 'current')
        two = self.install(2)
        second = self.root / os.readlink(self.root / 'current')
        victim = first / apps.DISPLAY
        victim.write_bytes(b'bad')
        with self.assertRaises(ValueError):
            apps.rollback_info(self.root)
        with self.assertRaises(ValueError):
            apps.rollback(self.root)
        self.assertEqual(apps.status(self.root), two)
        victim.unlink()
        victim.symlink_to(second / apps.DISPLAY)
        with self.assertRaises(ValueError):
            apps.rollback(self.root)
        victim.unlink()
        victim.hardlink_to(second / apps.DISPLAY)
        with self.assertRaises(ValueError):
            apps.rollback(self.root)
        victim.unlink()
        apps._write(victim, mock_binary(), apps.DISPLAY)
        (second / apps.DISPLAY).write_bytes(b'bad')
        with self.assertRaises(ValueError):
            apps.status(self.root)
        self.run_command.reset_mock()
        token = apps.rollback_token(self.root)
        self.assertEqual(apps.rollback_info(self.root), two)
        self.run_command.assert_not_called()
        self.assertEqual(apps.rollback(self.root, expected=token), one)
        (first / apps.RECEIPT).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            apps.status(self.root)
        with self.assertRaises(ValueError):
            apps.rollback_info(self.root)

    def test_reject_stale_rollback_preview(self):
        self.assertIsNone(apps.rollback_token(self.root))
        self.assertEqual(apps.rollback_info(self.root), apps.status(self.root))
        self.assertFalse(self.root.exists())
        self.install()
        self.install(2)
        token = apps.rollback_token(self.root)
        self.assertEqual(apps.rollback_info(self.root)['previous'], 1)
        three = self.install(3)
        self.run_command.reset_mock()
        with self.assertRaises(ValueError):
            apps.rollback(self.root, expected=token)
        self.run_command.assert_not_called()
        self.assertEqual(apps.status(self.root), three)

    def test_active_sequence_uses_receipt(self):
        self.assertEqual(apps.active_sequence(self.root), 0)
        self.assertFalse(self.root.exists())
        self.root.parent.mkdir()
        self.root.mkdir(mode=0o700)
        self.assertEqual(apps.active_sequence(self.root), 0)
        self.install()
        self.install(2)
        second = self.root / os.readlink(self.root / 'current')
        (second / apps.DISPLAY).unlink()
        self.run_command.reset_mock()
        with patch.object(apps, '_inspect', side_effect=AssertionError('Read active app')):
            self.assertEqual(apps.active_sequence(self.root), 2)
        self.run_command.assert_not_called()
        apps.rollback(self.root)
        self.assertEqual(apps.active_sequence(self.root), 1)
        (self.root / 'current' / apps.RECEIPT).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            apps.active_sequence(self.root)

    def test_reject_external_paths(self):
        self.root.parent.mkdir()
        self.root.symlink_to(self.root.parent.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            apps.active_sequence(self.root)
        with self.assertRaises(ValueError):
            self.install()
        self.root.unlink()
        self.root.mkdir(mode=0o700)
        (self.root / 'current').symlink_to('..', target_is_directory=True)
        with self.assertRaises(ValueError):
            apps.active_sequence(self.root)
        with self.assertRaises(ValueError):
            self.install()
        self.run_command.assert_not_called()

    def test_tampered_rollback_alias_and_release(self):
        self.install()
        first = self.root / os.readlink(self.root / 'current')
        self.install(2)
        second = self.root / os.readlink(self.root / 'current')
        apps.rollback(self.root)
        alias = self.root / os.readlink(self.root / 'current')
        alias.unlink()
        alias.symlink_to(second.name, target_is_directory=True)
        with self.assertRaises(ValueError):
            apps.status(self.root)
        alias.unlink()
        alias.symlink_to(first.name, target_is_directory=True)
        (first / 'Sheng-Tools' / 'extra.sh').write_bytes(b'test')
        with self.assertRaises(ValueError):
            apps.status(self.root)


if __name__ == '__main__':
    unittest.main()
