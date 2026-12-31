#!/usr/bin/env python3
"""Synthetic offline package, archive, comparison and fault tests. No device or original images required."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/sheng-recovery'))
import recovery as app

spec = importlib.util.spec_from_file_location('boot_fixture', Path(__file__).with_name('check-maintenance-boot.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
boot = app.boot
REV = fixture.REVISION
IMAGE = b'FAKE!' * 8192
RC = b'R' * 12288
OLD = b'O' * 12288
SHA = boot.digest(IMAGE)
TRUST = ['--expected-sha256', SHA, '--expected-commit', REV]


def members(image=IMAGE):
    content = {app.IMAGE: image, app.CHECKSUM: f'{boot.digest(image)}  {app.IMAGE}\n'.encode()}
    if image == IMAGE:
        record = boot.record(IMAGE, fixture.menu(), {boot.KERNEL: 'synthetic'}, REV)
        content[app.MANIFEST] = json.dumps(record).encode()
    return content


def make_zip(path, files, link=None):
    with zipfile.ZipFile(path, 'w') as package:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = ((stat.S_IFLNK if name == link else stat.S_IFREG) | 0o600) << 16
            package.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return path


def make_tar(path, files, kind=tarfile.REGTYPE):
    with tarfile.open(path, 'w') as package:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            if name == app.IMAGE and kind != tarfile.REGTYPE:
                info.type, info.linkname, info.size = kind, 'elsewhere', 0
            package.addfile(info, io.BytesIO(data))
    return path


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'source'
        self.folder.mkdir()
        for name, data in members().items():
            (self.folder / name).write_bytes(data)
        self.archived = make_zip(self.root / 'rc.zip', members(RC))
        self.tar = make_tar(self.root / 'source.tar', members())
        self.historical = make_zip(self.root / 'old.zip', {app.IMAGE: OLD})
        self.enterContext(patch.object(boot, 'RC1_IMAGE', boot.digest(RC)))
        self.enterContext(patch.object(boot, 'OLD_IMAGE', boot.digest(OLD)))
        self.enterContext(patch.object(boot, 'OLD_ARCHIVE', boot.digest(self.historical.read_bytes())))
        # Preserve the real boot.verify() and menu, manifest and digest checks. A separate EFI test covers the codec.
        self.unpack = self.enterContext(patch.object(boot, 'unpack', side_effect=lambda image: (image,)))
        self.inspect = self.enterContext(patch.object(boot, 'inspect', side_effect=self.fake_payload))
        self.enterContext(patch.object(boot.urllib.request, 'urlopen', side_effect=AssertionError('network')))
        self.enterContext(patch.object(boot.subprocess, 'run', side_effect=AssertionError('subprocess')))

    @staticmethod
    def fake_payload(image, details=None):
        menu = fixture.menu()
        if image == OLD:
            menu = menu.replace(b'aks-sls=3 ', b'').replace(b'aks-keybag=1', b'aks-keybag=0')
            menu = menu.replace(b'[[entry]]\nid = "reset"',
                                b'[[entry]]\nid = "install"\ntitle = "Initialize"\n[[entry]]\nid = "reset"')
        return (menu, b'', {boot.KERNEL: boot.OLD_KERNEL if image in (RC, OLD) else 'synthetic'},
                boot.OLD_COMMIT if image in (RC, OLD) else REV)

    def invoke(self, args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', ['recovery.py', *map(str, args)]), redirect_stdout(out), redirect_stderr(err):
            code = app.main()
        self.assertEqual(code, expected, out.getvalue() + err.getvalue())
        self.assertNotIn(str(self.root), out.getvalue() + err.getvalue())
        self.assertNotIn(boot.SEED_SHA, out.getvalue() + err.getvalue())
        if code:
            self.assertEqual('', out.getvalue())
            return err.getvalue()
        return json.loads(out.getvalue())

    def backup(self, path, label, trust=()):
        target = self.root / label
        result = self.invoke(['backup', path, *trust, '--out', target])
        self.assertEqual(result['receipt_sha256'], boot.digest((target / app.RECEIPT).read_bytes()))
        return [target, '--receipt-sha256', result['receipt_sha256']]

    def test_source_directory_round_trip(self):
        saved = self.backup(self.folder, 'verified', TRUST)
        (self.folder / app.IMAGE).write_bytes(b'no longer available')
        self.assertEqual(self.invoke(['verify', *saved])['kind'], 'source')
        out = self.root / 'restored'
        self.invoke(['restore', *saved, '--out', out])
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, members())
        self.invoke(['check', out, *TRUST])
        self.invoke(['restore', *saved, '--out', out], 2)
        self.assertFalse(os.path.samefile(saved[0] / app.IMAGE, out / app.IMAGE))

    def test_rc1_zip_and_source_tar_compare(self):
        left = self.backup(self.archived, 'rc-backup')
        right = self.backup(self.tar, 'source-backup', TRUST)
        result = self.invoke(['compare', *left, right[0], '--other-receipt-sha256', right[2]])
        self.assertFalse(result['same_boot'] or result['same_kernel_revision'])
        self.assertEqual(result['left']['kind'], 'rc1-reference-repack')
        self.assertEqual(result['right']['kind'], 'source')
        self.assertEqual(set(result['changed_members']), set(app.LIMIT))
        for index, (saved, raw, expected) in enumerate(((left, self.archived, members(RC)), (right, self.tar, members()))):
            dst = self.root / f'v{index}'
            original = self.root / f'archive{index}'
            self.invoke(['restore', *saved, '--out', dst])
            self.assertEqual({p.name: p.read_bytes() for p in dst.iterdir()}, expected)
            self.invoke(['restore', *saved, '--out', original, '--keep-archive'])
            self.assertEqual((original / ('package' + raw.suffix)).read_bytes(), raw.read_bytes())

    def test_pinned_image_only_rc_zip(self):
        archive = make_zip(self.root / 'image-only.zip', {app.IMAGE: RC})
        saved = self.backup(archive, 'image-only')
        self.assertEqual((saved[0] / 'package.zip').read_bytes(), archive.read_bytes())
        out = self.root / 'restored'
        self.invoke(['restore', *saved, '--out', out])
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, {app.IMAGE: RC})
        self.invoke(['check', make_zip(self.root / 'incomplete.zip', {app.IMAGE: IMAGE}), *TRUST], 2)

    def test_no_paths_or_seed_in_parser_errors_and_receipts(self):
        with patch.object(boot, 'verify', side_effect=Exception(str(self.root) + boot.SEED_SHA)):
            self.invoke(['check', self.tar, *TRUST], 2)
        saved = self.backup(self.tar, 'verified', TRUST)
        text = (saved[0] / app.RECEIPT).read_text()
        for sensitive in (str(self.root), boot.SEED_SHA, 'data.dbr', boot.DATA):
            self.assertNotIn(sensitive, text)

    def test_pinned_original_always_stays_zipped(self):
        old = self.backup(self.historical, 'original')
        result = self.invoke(['verify', *old])
        self.assertEqual(result['kind'], 'original-input-only')
        self.assertEqual(result['kernel_commit'], boot.OLD_COMMIT)
        restored = self.root / 'restored'
        self.invoke(['restore', *old, '--out', restored])
        self.assertEqual([p.name for p in restored.iterdir()], [app.OLD_ZIP])
        self.assertEqual((restored / app.OLD_ZIP).read_bytes(), self.historical.read_bytes())
        with patch.object(boot, 'OLD_ARCHIVE', '0' * 64):
            self.invoke(['check', self.historical], 2)
        rc = self.backup(self.archived, 'rc')
        cmp = self.invoke(['compare', *old, rc[0], '--other-receipt-sha256', rc[2]])
        self.assertTrue(cmp['same_kernel_revision'])
        self.assertFalse(cmp['same_boot'])

    def test_source_requires_both_trusted_values_before_unpack(self):
        for trust in ([], TRUST[:2], TRUST[2:], ['--expected-sha256', '0' * 64, *TRUST[2:]],
                      [*TRUST[:2], '--expected-commit', boot.OLD_COMMIT], [*TRUST[:2], '--expected-commit', 'bad']):
            self.invoke(['check', self.tar, *trust], 2)
        self.unpack.assert_not_called()
        self.invoke(['check', self.folder, *TRUST[:2], '--expected-commit', 'c' * 40], 2)
        self.unpack.assert_called_once()

    def test_bad_checksum_manifest_and_menu(self):
        for key, replacement in [('ram_gb', 12), ('device', 'erhai'), ('cpu_page_bytes', 4096),
                                 ('schema', True), ('kernel_commit', 'c' * 40), ('files', {})]:
            meta = json.loads(members()[app.MANIFEST])
            (self.folder / app.MANIFEST).write_text(json.dumps({**meta, key: replacement}))
            self.invoke(['check', self.folder, *TRUST], 2)
        (self.folder / app.MANIFEST).write_bytes(b'{"schema":1,"schema":1}')
        self.invoke(['check', self.folder, *TRUST], 2)
        (self.folder / app.MANIFEST).write_bytes(members()[app.MANIFEST])
        (self.folder / app.CHECKSUM).write_bytes(b'0' * 64)
        self.invoke(['check', self.folder, *TRUST], 2)
        (self.folder / app.CHECKSUM).write_bytes(members()[app.CHECKSUM])
        with patch.object(boot, 'inspect', return_value=self.fake_payload(OLD)):
            self.invoke(['check', self.folder, *TRUST], 2)

    def test_reject_bad_or_partial_members(self):
        for path in ('../escape', '/absolute', 'subdir/boot-8gb.img', 'boot-8gb.IMG', 'data.dbr', 'secret.key'):
            content = {**members(), path: b'no'}
            self.invoke(['check', make_zip(self.root / 'bad.zip', content), *TRUST], 2)
            self.invoke(['check', make_tar(self.root / 'bad.tar', content), *TRUST], 2)
        self.assertFalse((self.root / 'escape').exists())
        for key in app.LIMIT:
            content = members()
            del content[key]
            self.invoke(['check', make_tar(self.root / 'bad.tar', content), *TRUST], 2)
        self.invoke(['check', make_zip(self.root / 'bad.zip', members(), app.IMAGE), *TRUST], 2)
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE):
            self.invoke(['check', make_tar(self.root / 'bad.tar', members(), kind), *TRUST], 2)
        self.invoke(['check', make_tar(self.root / 'bad.tar', {**members(), app.MANIFEST: b'x' * 16385}), *TRUST], 2)

    def test_trailing_data_encryption_and_corruption(self):
        for source in (self.archived, self.tar):
            bad = self.root / ('corrupt' + source.suffix)
            for raw in (source.read_bytes()[:200], source.read_bytes() + b'untrusted data'):
                bad.write_bytes(raw)
                self.invoke(['check', bad, *TRUST], 2)
        corrupt = bytearray(self.archived.read_bytes())
        corrupt[48] ^= 1
        self.archived.write_bytes(corrupt)
        self.invoke(['check', self.archived], 2)
        self.invoke(['check', self.root / 'unopened.tar.age'], 2)

    def test_duplicate_members_and_extra_private_files(self):
        with self.assertWarns(UserWarning), zipfile.ZipFile(self.archived, 'a') as archive:
            archive.writestr(app.CHECKSUM, b'duplicate')
        self.invoke(['check', self.archived], 2)
        with tarfile.open(self.tar, 'a') as archive:
            item = tarfile.TarInfo(app.CHECKSUM)
            item.size = 1
            archive.addfile(item, io.BytesIO(b'x'))
        self.invoke(['check', self.tar, *TRUST], 2)
        (self.folder / 'data.dbr').write_bytes(b'never copy me')
        self.invoke(['backup', self.folder, *TRUST, '--out', self.root / 'bad'], 2)
        self.assertFalse((self.root / 'bad').exists())

    def test_tamper_and_wrong_receipt(self):
        saved = self.backup(self.tar, 'backup', TRUST)
        self.invoke(['verify', saved[0], '--receipt-sha256', 'f' * 64], 2)
        out = self.root / 'restored'
        archive = saved[0] / 'package.tar'
        archive.write_bytes(archive.read_bytes() + bytes(512))  # Valid members, changed original archive.
        self.invoke(['restore', *saved, '--out', out], 2)
        archive.write_bytes(self.tar.read_bytes())
        (saved[0] / app.RECEIPT).write_text('{}')
        self.invoke(['restore', *saved, '--out', out], 2)
        self.assertFalse(out.exists())

    def test_readback_distinguishes_prefix_and_full_copy(self):
        path = self.root / 'partition'
        raw = IMAGE + b'tail' * 4096
        path.write_bytes(raw)
        args = ['check', self.folder, *TRUST, '--readback', path]
        with patch.object(app, 'BOOT_PARTITION', len(raw)):
            self.assertEqual(self.invoke(args)['readback'], 'image-prefix-only')
            full = [*args, '--partition-sha256', boot.digest(raw)]
            self.assertEqual(self.invoke(full)['readback'], 'full-partition-and-prefix')
            path.write_bytes(raw[:-1] + b'x')
            self.invoke(args)
            self.invoke(full, 2)
            path.write_bytes(b'x' + raw[1:])
            self.invoke(args, 2)
            path.write_bytes(IMAGE)
            self.invoke(args, 2)

    def test_refuse_paths_and_existing_outputs(self):
        for target in (self.folder, self.folder / 'inside', app.ROOT / 'must-not-publish'):
            self.invoke(['backup', self.folder, *TRUST, '--out', target], 2)
        self.invoke(['check', Path(os.devnull)], 2)
        self.assertEqual((self.folder / app.IMAGE).read_bytes(), IMAGE)

    def test_reject_linked_inputs_and_dangling_destinations(self):
        alias = self.root / 'alias.zip'
        try:
            alias.symlink_to(self.archived)
        except OSError:
            # Windows without developer mode may forbid creating links.
            with patch.object(Path, 'lstat', return_value=os.stat_result((stat.S_IFLNK,) + (0,) * 9)):
                self.invoke(['check', self.archived], 2)
            return
        self.invoke(['check', alias], 2)
        dangling = self.root / 'dangling'
        dangling.symlink_to(self.root / 'unrelated', target_is_directory=True)
        self.invoke(['backup', self.tar, *TRUST, '--out', dangling], 2)
        self.assertFalse((self.root / 'unrelated').exists())

    def test_interrupted_publication_preserves_source(self):
        original_link = os.link
        writes = []

        def fail_second(first, second):
            writes.append(second.name)
            if len(writes) > 1:
                raise OSError('simulated storage failure')
            original_link(first, second)

        out = self.root / 'backup'
        with patch.object(app.os, 'link', side_effect=fail_second):
            self.invoke(['backup', self.tar, *TRUST, '--out', out], 2)
        self.assertEqual(writes, ['package.tar', app.RECEIPT])
        self.assertFalse(out.exists())
        with patch.object(app.os, 'fsync', side_effect=OSError('simulated flush failure')):
            self.invoke(['backup', self.tar, *TRUST, '--out', out], 2)
        self.assertFalse(out.exists())
        self.assertFalse(list(self.root.glob('.sheng-recovery-*')))
        self.invoke(['check', self.tar, *TRUST])


if __name__ == '__main__':
    unittest.main(verbosity=2)
