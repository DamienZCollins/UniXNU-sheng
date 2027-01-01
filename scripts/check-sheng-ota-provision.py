#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Use synthetic GPTs, anonymous buffers and stubbed Linux interfaces only."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/sheng-ota'))
import provision as app
from provision import geo, journal, linux, slots, tx


def fixture(name):
    spec = importlib.util.spec_from_file_location('fixture', Path(__file__).with_name(name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


boot = fixture('check-sheng-slots.py')
layout = fixture('check-sheng-ota-geometry.py')
maintenance = fixture('check-maintenance-boot.py')
B = geo.BLOCK
KEY = hashlib.sha256(b'fixture owner public key').digest()
PACKED = layout.packed((8, b'S' * B))
SEED = geo.seed_identity(PACKED)
IDENTITY = layout.DISK + SEED
REVISION = 'ab' * 20
SYNTHETIC = b'fixture.' * 1536
ZERO = bytes(1024 * 1024)
NODE = linux.Node(Path('data-fixture'), '8:0', 0, geo.BLOCKS, 3, geo.USER_FIRST,
                  (geo.USER_LAST + 1 - geo.USER_FIRST) * B)


class Pool:
    """A sparse model. Reject all requests outside the four metadata windows or OTA pool."""
    def __init__(self):
        self.fd, self.disk = -20, NODE
        front, tail = layout.gpt()
        self.metadata = {0: front, (geo.BLOCKS - 5) * B: tail, geo.USER_FIRST * B: layout.manifest(),
                         geo.DATA_FIRST * B: layout.data_header(SEED)}
        self.pages = [bytes(B), bytes(B)]
        self.calls, self.scanned = [], []
        self.bad = None
        self.fault = None

    def check(self):
        if self.fault == 'stale':
            raise ValueError('PRIVATE')

    def read(self, offset, size):
        if offset in self.metadata:
            result = bytes(self.metadata[offset])
            assert len(result) == size
            return result
        assert geo.FIRST * B <= offset < offset + size <= geo.END * B
        if offset == geo.FIRST * B and size == 2 * B:
            self.calls.append('readback')
            return b''.join(self.pages)
        assert 0 < size <= len(ZERO)
        self.scanned.append((offset, size))
        if self.bad is not None and offset <= self.bad < offset + size:
            value = bytearray(size)
            value[self.bad - offset] = 1
            return bytes(value)
        if offset == geo.FIRST * B and any(any(page) for page in self.pages):
            return b''.join(self.pages) + ZERO[2*B:size]
        return ZERO[:size]

    def put(self, index, page):
        assert type(index) is int and index in (0, 1) and len(page) == B
        self.calls.append(index)
        if self.fault == ('write', index):
            raise OSError('PRIVATE')
        if self.fault == ('interrupt', index):
            raise KeyboardInterrupt
        self.pages[index] = page
        if self.fault == ('readback', index):
            self.pages[index] = page[:-1] + bytes([page[-1] ^ 1])
        if self.fault == ('swap', index):
            self.metadata[geo.DATA_FIRST * B] = layout.data_header(b'Y' * 32)


class Initialization(unittest.TestCase):
    def setUp(self):
        for flag in ('SIG_BLOCK', 'SIG_SETMASK', 'SIGHUP', 'pthread_sigmask'):
            self.enterContext(patch.object(app.signal, flag, create=True))
        self.disk = Pool()
        self.proof = app.Evidence({}, b'', SEED, KEY, 42)
        self.before = app._metadata(self.disk, SEED)

    def run_model(self):
        app._initialize(self.disk, self.proof, self.before, self.disk.check)

    def test_blank_scan_covers_every_byte_once(self):
        app._blank(self.disk)
        self.assertEqual(self.disk.scanned, [(geo.FIRST*B + i*len(ZERO), len(ZERO)) for i in range(385)])
        self.assertEqual(self.disk.scanned[-1][0] + len(ZERO), geo.END * B)
        for offset in (geo.FIRST*B, (geo.FIRST+2)*B, geo.BANK0*B-1, geo.BANK0*B,
                       geo.BANK1*B-1, geo.BANK1*B, geo.END*B-1):
            self.disk.bad = offset
            with self.assertRaises(app.Refusal):
                app._blank(self.disk)
        self.assertFalse(self.disk.calls)

    def test_only_two_genesis_records(self):
        self.run_model()
        self.assertEqual(self.disk.calls, ['readback', 0, 'readback', 'readback', 1, 'readback'])
        self.assertEqual(tuple(self.disk.pages), journal.initial(IDENTITY, KEY, 42))
        self.assertEqual(journal.select(self.disk.pages, IDENTITY, KEY), (1, journal.Record(2, 42)))
        self.assertEqual(self.before, app._metadata(self.disk, SEED))
        with self.assertRaises(app.Refusal):
            app._blank(self.disk)
        with self.assertRaises(app.Refusal):
            self.run_model()

    def test_stop_at_first_missing_confirmation(self):
        for index in (0, 1):
            for fault in ('write', 'interrupt', 'readback', 'swap'):
                self.disk = Pool()
                self.disk.fault = (fault, index)
                with self.subTest(fault=fault, index=index), self.assertRaises(tx.Interrupted):
                    self.run_model()
                self.assertEqual([n for n in self.disk.calls if type(n) is int], list(range(index+1)))
        self.disk = Pool()
        self.disk.fault = 'stale'
        with self.assertRaises(ValueError):
            self.run_model()
        self.assertFalse(self.disk.calls)

    def test_changed_disk_partition_or_identity(self):
        for change in ({'number': 1}, {'number': 19}, {'blocks': geo.BLOCKS+1}):
            self.disk.disk = linux.Node(**{**vars(NODE), **change})
            with self.assertRaises(ValueError):
                self.run_model()
        self.disk.disk = NODE
        with self.assertRaises(app.Refusal):
            app._metadata(self.disk, b'X'*32)
        self.disk.metadata[0][B+16] ^= 1
        with self.assertRaises(app.Refusal):
            self.run_model()
        self.assertFalse(self.disk.calls)

    def test_wrong_journal_never_reaches_writer(self):
        pages = journal.initial(IDENTITY, KEY, 42)
        for pair in ((pages[0],)*2, pages[::-1], journal.initial(IDENTITY, KEY, 41),
                     journal.initial(IDENTITY, b'X'*32, 42), (pages[0], bytes(B)), (b'x', pages[1])):
            with patch.object(journal, 'initial', return_value=pair), self.assertRaises(ValueError):
                self.run_model()
        self.assertFalse(self.disk.calls)

    def test_all_distinct_genesis_prefixes(self):
        pages = journal.initial(IDENTITY, KEY, 42)
        expected = b''.join(pages)
        checkpoints = {0, B, 2*B} | {i+1 for i, byte in enumerate(expected) if byte}
        for index in checkpoints:
            partial = expected[:index].ljust(2 * B, b'\0')
            expected_start = int(partial[:B] == pages[0]) + int(partial == expected)
            self.assertEqual(app._start(partial, pages), expected_start)
        self.assertGreater(len(checkpoints), 190)
        for bad in (expected[:-1], bytes(B)+pages[1], boot.flip(expected, 72), boot.flip(expected, B+90),
                    bytes(B-1)+b'X'+bytes(B), b''.join(pages[::-1]),
                    b''.join(journal.initial(IDENTITY, KEY, 41))):
            with self.assertRaises(app.Refusal):
                app._start(bad, pages)

    def test_physical_writer_offsets_and_sync(self):
        events = []
        disk = app._Disk(-101, NODE, True)
        disk.check = Mock()
        pages = journal.initial(IDENTITY, KEY, 42)

        def write(fd, buf, offset):
            self.assertEqual(fd, -101)
            self.assertEqual(bytes(buf), pages[len(events)//2])
            events.append(offset)
            return len(buf)

        with (patch.object(os, 'pwrite', side_effect=write, create=True),
              patch.object(os, 'fsync', side_effect=lambda fd: events.append(fd))):
            for index in (1, -1, 2, True, None):
                with self.assertRaises(app.Refusal):
                    disk.put(index, pages[0])
            for dev, writable in ((NODE, False), (linux.Node(**{**vars(NODE), 'lun': 3}), True)):
                with self.assertRaises(app.Refusal):
                    app._Disk(-101, dev, writable).put(0, pages[0])
            for page in (b'', pages[0][1:], pages[0] + b'x'):
                with self.assertRaises(app.Refusal):
                    disk.put(0, page)
            self.assertFalse(events)
            disk.put(0, pages[0])
            disk.put(1, pages[1])
            with self.assertRaises(app.Refusal):
                disk.put(1, pages[1])
        self.assertEqual(events, [63746048*B, -101, 63746049*B, -101])
        self.assertEqual(disk.check.call_count, 2)

    def test_short_write_and_flush_errors(self):
        for length in (B-1, B):
            disk = app._Disk(-22, NODE, True)
            disk.check = Mock()
            with (patch.object(os, 'pwrite', return_value=length, create=True) as issue,
                  patch.object(os, 'fsync', side_effect=OSError('PRIVATE')) as sync):
                with self.assertRaises((ValueError, OSError)):
                    disk.put(0, b'X'*B)
                with self.assertRaises(app.Refusal):
                    disk.put(0, b'X'*B)
                self.assertEqual(issue.call_count, 1)
                self.assertEqual(sync.call_count, int(length == B))

    def test_exclusive_flags_without_real_descriptors(self):
        locks = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=Mock())
        for flag, value in (('O_DIRECT', 1<<25), ('O_SYNC', 1<<24), ('O_NOFOLLOW', 1<<23), ('O_CLOEXEC', 1<<22)):
            self.enterContext(patch.object(os, flag, value, create=True))
        with (patch.dict(sys.modules, {'fcntl': locks}), patch.object(os, 'open', return_value=-99) as opening,
              patch.object(os, 'close') as close, patch.object(app._Disk, 'check')):
            for writable in (False, True):
                with app._exclusive(NODE, writable) as disk:
                    self.assertEqual(disk.fd, -99)
                    flags = opening.call_args.args[1]
                    self.assertEqual(flags, os.O_EXCL | os.O_DIRECT | os.O_CLOEXEC | os.O_NOFOLLOW |
                                     (os.O_SYNC | os.O_RDWR if writable else os.O_RDONLY))
                close.assert_called_with(-99)
                locks.flock.assert_called_with(-99, 6)
            with self.assertRaises(app.Refusal), app._exclusive(linux.Node(**{**vars(NODE), 'lun': 1}), True):
                self.fail('Unexpected boot writer')
            self.assertEqual(opening.call_count, 2)


class Commands(unittest.TestCase):
    save = boot.Workflow.save
    save_snapshot = boot.Workflow.save_snapshot

    def setUp(self):
        boot.Workflow.setUp(self)
        self.folder = self.folder.resolve()
        self.window = boot.image((0x47, 0x3a))
        self.backup = slots.pack(self.meta, self.window)
        self.save('current.sgpt', self.backup)
        self.save('boot_a.full', self.a)
        self.save('boot_b.full', self.b)
        self.save_snapshot({'slot-successful:a': 'yes', 'slot-retry-count:a': '0'})
        self.save('seed', PACKED)
        self.save('owner', KEY)
        self.enterContext(patch.object(slots.boot, 'SEED_SHA', slots.digest(PACKED)))
        self.build = boot.source_record(False)
        self.build['files'][slots.boot.DATA] = slots.boot.SEED_SHA
        self.save('manifest', self.build)
        self.source = self.folder / 'bootstrap'
        self.source.mkdir()
        self.bootstrap = ['--bootstrap', self.source, '--bootstrap-sha256', slots.digest(SYNTHETIC),
                          '--bootstrap-commit', REVISION]
        self.header = (b'\xcf\xfa\xed\xfe' + b'sheng/26C5035r/8gb/16k/' + REVISION.encode() +
                       b'\0sheng-features/v1/encoder=0\0')
        self.tags = (b'sheng-ota-boot/v1/' + slots.digest(KEY).encode() + b'\0sheng-ota-floor/v1/42\0')
        self.make_bootstrap(self.header + self.tags)
        # Use maintenance-boot.verify, inspect_files and verify_menu unchanged.
        # Mock the native EFI decoder, FAT parser and peripheral payload.
        self.enterContext(patch.object(slots.boot, 'unpack', return_value=(None, b'P'*64, b'D'*40, None, b'fixture')))
        self.enterContext(patch.object(slots.boot, 'visit_payload', side_effect=lambda raw, cb: cb(self.fs)))
        self.enterContext(patch.object(slots.boot, 'check_addon',
                                       side_effect=lambda addon, manifest, runtime: runtime.update(self.runtime)))
        self.enterContext(patch.object(slots.boot, 'read_record', side_effect=lambda path:
                                       json.loads(path.read_bytes()) if path.name == slots.boot.MANIFEST else {}))
        self.args = ['--folder', self.folder, '--desktop', self.folder / 'desktop',
                     '--snapshot', self.folder / 'snapshot', '--manifest', self.folder / 'manifest',
                     '--expected-commit', boot.COMMIT, '--expected-sha256', self.meta['image_sha256'],
                     '--public-key', self.folder / 'owner', '--seed', self.folder / 'seed',
                     '--fingerprint', slots.digest(KEY), '--floor', 42, '--backup-sha256', slots.digest(self.backup)]
        self.apply = ['--apply', '--confirm', 'initialize-sheng-ota-a', '--isolated-recovery', '--data-backed-up']
        self.recover = ['--recover', '--confirm', 'recover-sheng-ota-a', '--isolated-recovery', '--data-backed-up']
        self.linux = self.enterContext(patch.object(tx, 'require_linux', side_effect=AssertionError('live checks')))
        self.enterContext(patch.object(linux.subprocess, 'run', side_effect=AssertionError('subprocess')))
        self.enterContext(patch.object(linux, 'discover', side_effect=AssertionError('device discovery')))
        self.enterContext(patch.object(linux, 'identify', side_effect=AssertionError('device identity')))
        self.enterContext(patch.object(os, 'pwrite', side_effect=AssertionError('device write'), create=True))
        self.enterContext(patch.object(os, 'preadv', side_effect=AssertionError('device read'), create=True))

    def make_bootstrap(self, kernel):
        module = slots.boot
        members = {name: name.encode() for name in module.FILES}
        members[module.KERNEL], members[module.DATA] = kernel, PACKED
        hashes = {n: slots.digest(v) for n, v in members.items()}
        members[module.CONFIG] = maintenance.menu()
        self.runtime = {name: slots.digest(name.encode()) for name in module.RUNTIME_FILES}
        self.fs = SimpleNamespace(walk=SimpleNamespace(files=lambda: members.keys()), readbytes=members.__getitem__)
        record = module.record(SYNTHETIC, members[module.CONFIG], hashes, REVISION,
                               {'runtime': self.runtime, 'encoder': b'encoder=1' in kernel})
        record['features']['ota_transport_sha256']=module.ota_transport_sha256(b'P'*64,b'D'*40)
        (self.source / module.NAME).write_bytes(SYNTHETIC)
        (self.source / module.MANIFEST).write_bytes(json.dumps(record).encode())
        (self.source / (module.NAME + '.sha256')).write_text(slots.digest(SYNTHETIC)+'  '+module.NAME+'\n')

    def invoke(self, argv, expected=2, *, attach=True):
        out, err = io.StringIO(), io.StringIO()
        if attach and any(action in argv for action in ('--apply', '--prepare', '--inspect', '--recover')):
            argv = [*argv, *self.bootstrap]
        with redirect_stdout(out), redirect_stderr(err):
            result = app.main([str(x) for x in argv])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(result, expected, text)
        for private in (str(self.folder), boot.SERIAL, boot.TAG, SEED.hex(), KEY.hex(), 'PRIVATE',
                        slots.digest(PACKED), slots.digest(self.backup), self.meta['image_sha256'],
                        slots.digest(SYNTHETIC), slots.digest(KEY)):
            self.assertNotIn(private, text)
        return text

    def test_default_offline_requires_separate_authorization(self):
        self.assertIn('Offline', self.invoke(self.args, 0))
        self.assertIn('bootstrap verified', self.invoke(self.args + self.bootstrap, 0))
        self.invoke(self.args[:-2])
        self.invoke(self.args + ['--apply'])
        self.invoke(self.args + self.apply[:-1])
        self.invoke(self.args + self.apply[1:])
        self.invoke(self.args + [*self.apply[:2], 'initialize-sheng-ota-b', *self.apply[3:]])
        self.invoke(self.args + ['--floor', -1])
        self.invoke(self.args + ['--floor', 2**53-1])
        self.invoke(self.args + ['--floor', 2**53-2], 0)
        self.invoke(self.args + ['--fingerprint', '0'*64])
        self.invoke(self.args + ['--backup-sha256', 'a'*64])
        self.linux.assert_not_called()

    def test_invalid_arguments_hide_values(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as stopped:
            app.main([*map(str, self.args), '--floor', 'PRIVATE'])
        self.assertEqual(stopped.exception.code, 2)
        self.assertNotIn('PRIVATE', err.getvalue())

    def test_fixed_original_is_distinct_from_bootstrap(self):
        with (patch.object(slots.boot, 'OLD_IMAGE', self.meta['image_sha256']),
              patch.object(slots, 'REFERENCE_BYTES', len(boot.IMAGE))):
            self.save('desktop', dict(self.record, sheng_build='legacy-2a3fb9c',
                                      original_archive_sha256=slots.boot.OLD_ARCHIVE))
            args = self.args.copy()
            start = args.index('--manifest')
            args[start:start+2] = ['--original-2a3fb9c']
            args[args.index('--expected-commit')+1] = slots.boot.OLD_COMMIT
            self.invoke(args + self.bootstrap, 0)
            self.invoke(args + self.bootstrap + ['--bootstrap-sha256', self.meta['image_sha256']])
        self.linux.assert_not_called()

    def test_no_trial_encoder_or_unconfirmed_boot(self):
        for change in ({'source': 'temporary'}, {'persistent_data': False}, {'desktop': False}, {'slot': 'b'}):
            self.save('desktop', {**self.record, **change})
            self.invoke(self.args + self.apply)
        self.save('desktop', self.record)
        self.save('manifest', {**self.build, 'features': {**self.build['features'], 'encoder': True}})
        self.invoke(self.args + self.apply)
        self.save('manifest', {**self.build, 'image_sha256': slots.boot.RC1_IMAGE})
        self.invoke(self.args + self.apply)
        self.save('manifest', self.build)
        self.save_snapshot()
        self.invoke(self.args + self.apply)
        self.linux.assert_not_called()

    def test_linux_modes_require_independent_bootstrap(self):
        for mode in (['--prepare'], ['--inspect'], self.apply, self.recover):
            self.invoke(self.args + mode, attach=False)
        self.linux.assert_not_called()

    def test_bootstrap_requires_fingerprint_floor_and_normal_source(self):
        self.simulate()
        for bad in (self.header, self.header + self.tags[:-1], self.header + self.tags + self.tags,
                    self.header + self.tags.replace(b'/42\0', b'/41\0'),
                    self.header + self.tags.replace(slots.digest(KEY).encode(), b'f'*64),
                    self.header.replace(b'encoder=0', b'encoder=1') + self.tags):
            self.make_bootstrap(bad)
            self.invoke(self.args + self.apply)
        self.make_bootstrap(self.header + self.tags)
        self.invoke(self.args + self.apply + self.bootstrap + ['--bootstrap-commit', 'c'*40], attach=False)
        self.invoke(self.args + self.apply + self.bootstrap + ['--bootstrap-sha256', 'c'*64], attach=False)
        (self.source / 'extra').touch()
        self.invoke(self.args + self.apply)
        (self.source / 'extra').unlink()
        (self.source / slots.boot.NAME).write_bytes(boot.flip(SYNTHETIC, 0))
        self.invoke(self.args + self.apply)
        self.assertFalse(self.opened)
        self.assertFalse(any(self.folder.glob('.verify-*')))

    def test_decoder_failure_does_not_stage_or_leak(self):
        self.simulate()
        original = tempfile.tempdir
        with patch.object(slots.boot, 'unpack', side_effect=ImportError('PRIVATE')):
            self.assertIn('dependencies', self.invoke(self.args + self.apply))
        self.assertEqual(tempfile.tempdir, original)
        self.assertFalse(self.opened)

    def test_missing_seed_or_backup_refuses_before_discovery(self):
        for file in ('current.sgpt', 'boot_a.full', 'boot_b.full', 'owner', 'seed'):
            path = self.folder / file
            raw = path.read_bytes()
            path.write_bytes(boot.flip(raw, 0))
            self.invoke(self.args + self.apply)
            path.write_bytes(raw)
        self.linux.assert_not_called()

    def simulate(self):
        pair = boot.gpt.inspect(self.window, self.meta['blocks'])
        nodes = {'userdata': NODE}
        for name, part in pair.items():
            nodes['boot_' + name] = linux.Node(Path('boot-fixture'), '8:32', self.meta['lun'], boot.BLOCKS,
                                              part.number, part.first, part.size)
        mapping = {0: self.window[:6*B], (boot.BLOCKS-5)*B: self.window[6*B:],
                   pair['a'].first*B: self.a, pair['b'].first*B: self.b}

        def read(offset, length):
            self.assertEqual(length, len(mapping[offset]))
            return mapping[offset]

        self.pool, self.opened = Pool(), []
        boot_disk = SimpleNamespace(fd=-10, disk=nodes['boot_a'], read=read, check=Mock())

        @contextmanager
        def fake_open(node, writable=False):
            self.opened.append((node.lun, writable))
            self.assertTrue(node.lun == 0 or not writable)
            yield self.pool if node.lun == 0 else boot_disk

        self.linux.side_effect = None
        linux.discover.side_effect = None
        linux.discover.return_value = nodes
        self.capture = self.enterContext(patch.object(linux, 'capture', return_value=(self.meta, self.window)))
        self.enterContext(patch.object(tx, 'binding', return_value=nodes))
        self.enterContext(patch.object(tx, 'check_markers'))
        self.medium = self.enterContext(patch.object(app.repair, 'check_medium'))
        self.enterContext(patch.object(app, '_exclusive', side_effect=fake_open))
        self.quiet = self.enterContext(patch.object(app, '_quiet'))
        for flag in ('SIG_BLOCK', 'SIG_SETMASK', 'SIGHUP', 'pthread_sigmask'):
            self.enterContext(patch.object(app.signal, flag, create=True))

    def test_full_read_only_and_apply(self):
        self.simulate()
        self.invoke(self.args + ['--inspect'], 0)
        self.assertEqual(self.opened, [(3, False), (0, False)])
        self.assertFalse(self.pool.calls)
        self.opened.clear()
        self.invoke(self.args + self.apply, 0)
        self.assertEqual(self.opened, [(3, False), (0, False), (3, False), (0, True)])
        self.assertEqual(tuple(self.pool.pages), journal.initial(IDENTITY, KEY, 42))
        self.assertEqual(len(self.pool.scanned), 3 * 385)
        self.assertEqual((self.folder/app.INTENT).read_bytes(), (self.folder/app.COMPLETE).read_bytes())
        self.opened.clear()
        self.invoke(self.args + self.apply)
        self.assertEqual(self.opened, [(3, False), (0, False)])
        self.assertIn('Both matching', self.invoke(self.args + ['--inspect'], 0))
        self.invoke(self.args + self.recover)
        self.assertFalse(any(write for _, write in self.opened))

    def test_read_only_backup_and_reload(self):
        self.simulate()
        folder = self.folder / 'external'
        folder.mkdir()
        self.invoke([*self.args[:-2], '--folder', folder, '--prepare'], 0)
        self.assertEqual(self.opened, [(3, False), (0, False)])
        self.assertFalse(self.pool.calls)
        self.assertEqual((folder/'current.sgpt.sha256').read_text().strip(), slots.digest(self.backup))
        self.assertEqual((folder/'current.sgpt').read_bytes(), self.backup)
        self.assertEqual((folder/'boot_a.full').read_bytes(), self.a)
        self.assertEqual((folder/'boot_b.full').read_bytes(), self.b)
        self.invoke([*self.args, '--folder', folder], 0)
        self.invoke([*self.args[:-2], '--folder', folder, '--prepare'])

    def test_no_writable_open_on_preflight_refusal(self):
        self.simulate()
        self.capture.return_value = (self.meta, boot.flip(self.window, 1))
        self.invoke(self.args + self.apply)
        self.assertFalse(self.opened)
        self.capture.return_value = (self.meta, self.window)
        self.medium.side_effect = ValueError('PRIVATE')
        self.invoke(self.args + self.apply)
        self.assertFalse(self.opened)
        self.medium.side_effect = None
        self.quiet.side_effect = OSError('PRIVATE')
        self.invoke(self.args + self.apply)
        self.quiet.side_effect = None
        self.pool.bad = geo.END*B-1
        self.invoke(self.args + self.apply)
        self.assertFalse(any(write for _, write in self.opened))
        self.assertFalse(self.pool.calls)

    def test_unconfirmed_is_distinct(self):
        self.simulate()
        self.pool.fault = ('readback', 0)
        self.assertIn('Do not retry', self.invoke(self.args + self.apply, 3))
        self.assertNotIn(1, self.pool.calls)

    def interrupted(self):
        self.simulate()
        self.pool.fault = ('interrupt', 1)
        self.invoke(self.args + self.apply, 3)
        self.assertTrue((self.folder/app.INTENT).exists())
        self.assertFalse((self.folder/app.COMPLETE).exists())
        self.opened.clear()
        self.pool.calls.clear()
        self.pool.fault = None
        return journal.initial(IDENTITY, KEY, 42)

    def test_recovery_after_first_complete_record(self):
        pages = self.interrupted()
        self.assertIn('Interrupted', self.invoke(self.args + ['--inspect'], 0))
        self.invoke(self.args + self.apply)
        self.invoke(self.args + self.recover[:-1])
        self.invoke(self.args + [*self.recover[:2], 'initialize-sheng-ota-a', *self.recover[3:]])
        self.assertFalse(any(write for _, write in self.opened))
        self.invoke(self.args + self.recover, 0)
        self.assertEqual(tuple(self.pool.pages), pages)
        self.assertEqual([n for n in self.pool.calls if type(n) is int], [1])
        self.assertTrue((self.folder/app.COMPLETE).exists())

    def test_recover_torn_first_record_only_from_bound_attempt(self):
        pages = self.interrupted()
        self.pool.pages[0] = pages[0][:9].ljust(B, b'\0')
        marker = self.folder/app.INTENT
        raw = marker.read_bytes()
        marker.write_bytes(boot.flip(raw, 1))
        self.invoke(self.args + self.recover)
        marker.unlink()
        self.invoke(self.args + self.recover)
        marker.write_bytes(raw)
        self.assertFalse(any(write for _, write in self.opened))
        self.invoke(self.args + self.recover, 0)
        self.assertEqual(tuple(self.pool.pages), pages)
        self.assertEqual([n for n in self.pool.calls if type(n) is int], [0, 1])

    def test_recover_torn_second_record_and_reject_foreign_data(self):
        pages = self.interrupted()
        self.pool.pages[1] = pages[1][:65].ljust(B, b'\0')
        torn = self.pool.pages[1]
        self.pool.pages[1] = boot.flip(torn, 3)
        self.invoke(self.args + self.recover)
        self.pool.pages[1] = torn
        self.pool.bad = geo.END*B - 1
        self.invoke(self.args + self.recover)
        self.pool.bad = None
        self.assertFalse(any(write for _, write in self.opened))
        self.invoke(self.args + self.recover, 0)
        self.assertEqual([n for n in self.pool.calls if type(n) is int], [1])
        self.pool.pages[1] = torn
        self.opened.clear()
        self.invoke(self.args + self.recover)
        self.assertFalse(any(write for _, write in self.opened))


class Isolation(unittest.TestCase):
    def test_synthetic_mount_holder_and_writer(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        nodes = {'userdata': NODE, 'boot_a': SimpleNamespace(disk=Path('boot-fixture'), dev='8:32')}
        for node in nodes.values():
            disk = base / 'class/block' / node.disk.name
            (disk/'holders').mkdir(parents=True)
            (disk/'dev').write_text(node.dev)
            partition = disk/'part'
            (partition/'holders').mkdir(parents=True)
            (partition/'partition').write_text('1')
            (partition/'dev').write_text('8:1' if node is NODE else '8:33')
        (base/'self').mkdir()
        mounts = base/'self/mountinfo'
        mounts.write_text('32 1 7:1 / /mnt rw - ext4 fixture rw\n')
        handle = base/'12345678/fd/7'
        handle.parent.mkdir(parents=True)
        handle.touch()
        with patch.object(linux, 'PROC', base), patch.object(linux, 'SYS', base):
            app._quiet(nodes, set())
            holder = partition/'holders/h'
            holder.touch()
            with self.assertRaises(app.Refusal):
                app._quiet(nodes, set())
            holder.unlink()
            mounts.write_text('32 1 8:1 / /mnt rw - ext4 fixture rw\n')
            with self.assertRaises(app.Refusal):
                app._quiet(nodes, set())
            mounts.write_text('32 1 7:1 / /mnt rw - ext4 fixture rw\n')
            real = Path.stat

            def fake(path, **options):
                if path == handle:
                    return SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=0)
                return real(path, **options)

            with (patch.object(Path, 'stat', fake), patch.object(os, 'major', return_value=8, create=True),
                  patch.object(os, 'minor', return_value=1, create=True), self.assertRaises(app.Refusal)):
                app._quiet(nodes, set())


if __name__ == '__main__':
    unittest.main()
