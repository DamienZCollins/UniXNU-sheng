#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the offline handover using in-memory text, metadata and sparse streams."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from hashlib import sha256
import importlib.util
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import stat
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/sheng-ota'))
import bootstrap_plan as plan
from bootstrap_plan import boot, geo, provision, slots
import sheng_gpt


def fixture(name):
    spec = importlib.util.spec_from_file_location('fixture', Path(__file__).with_name(name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gpt = fixture('check-sheng-slots.py')
layout = fixture('check-sheng-ota-geometry.py')
menu = fixture('check-maintenance-boot.py').menu()
B = geo.BLOCK
KEY = sha256(b'public fixture').digest()
SEED = layout.packed((5, b'S' * B))
REVISION = 'ab' * 20
TARGET = b'new.' * (3 * B // 4)
PREFIX, TREE = b'P'*64, b'D'*40


class Stream(BytesIO):
    def fileno(self):
        return -len(self.getvalue())


class Handover(unittest.TestCase):
    """Use the real slot and provision evidence parsers. No disk files or images."""

    def setUp(self):
        self.root = Path(slots.ROOT.anchor) / 'PRIVATE_SYNTHETIC_FILES'
        self.folder = self.root / 'backups'
        self.base = self.root / 'target'
        self.files = {}
        self.dirs = {self.folder, self.base, self.root, *self.root.parents}
        self.links = set()
        self.enterContext(patch.object(Path, 'resolve', lambda path, **kw: path))
        self.enterContext(patch.object(Path, 'iterdir', lambda p: (f for f in self.files if f.parent == p)))
        self.enterContext(patch.object(Path, 'lstat', lambda p: self.info(p)))
        self.enterContext(patch.object(slots, 'regular', self.regular))
        self.enterContext(patch.object(os, 'fstat', lambda fd: SimpleNamespace(st_size=-fd)))
        for module in (slots, sheng_gpt, provision.linux):
            self.enterContext(patch.object(module, 'BOOT_BYTES', 16*B))
        self.enterContext(patch.object(boot, 'SEED_SHA', slots.digest(SEED)))
        for module, name in ((provision, 'execute'), (provision, '_capture'), (provision, '_session'),
                             (provision.linux, 'capture'), (provision.linux, 'discover'),
                             (provision.tx, 'require_linux'), (slots, 'publish'), (slots, 'getvars'),
                             (slots.subprocess, 'run'), (boot, 'visit_payload'), (boot.tempfile, 'TemporaryDirectory')):
            guard = self.enterContext(patch.object(module, name, side_effect=AssertionError('Live or modifying path')))
            self.addCleanup(guard.assert_not_called)
        self.kernel = (b'sheng-ota-boot/v1/' + slots.digest(KEY).encode() +
                       b'\0sheng-ota-floor/v1/42\0sheng-features/v1/encoder=0\0' +
                       b'sheng/26C5035r/8gb/16k/' + REVISION.encode() + b'\0')
        self.details = dict(runtime={n: slots.digest(n.encode()) for n in boot.RUNTIME_FILES}, encoder=False, ota=True)
        self.hashes = {n: slots.digest(n.encode()) for n in boot.FILES}
        self.hashes.update({boot.KERNEL: slots.digest(self.kernel), boot.DATA: slots.digest(SEED)})
        self.target = boot.record(TARGET, menu, self.hashes, REVISION,
                                  dict(self.details, ota_transport_sha256=boot.ota_transport_sha256(PREFIX, TREE)))
        self.unpack = self.enterContext(patch.object(boot, 'unpack', return_value=(None, PREFIX, TREE, [], b'text')))
        self.enterContext(patch.dict(sys.modules, {'pyfatfs.PyFatFS': SimpleNamespace(PyFatBytesIOFS=self.payload)}))
        self.enterContext(patch.object(boot, 'inspect_files', self.inspect_files))
        self.enterContext(patch.object(boot, 'check_board_addon', side_effect=lambda data: print('PRIVATE')))
        self.prepare('a')

    def info(self, path):
        if path not in self.files and path not in self.dirs:
            raise FileNotFoundError('PRIVATE')
        kind = stat.S_IFDIR if path in self.dirs else stat.S_IFREG
        return SimpleNamespace(st_mode=stat.S_IFLNK if path in self.links else kind, st_nlink=1)

    @contextmanager
    def regular(self, path, maximum):
        data = self.files[path]
        if not 0 < len(data) <= maximum:
            raise ValueError('Unexpected fixture length')
        with Stream(data) as stream:
            yield stream

    @contextmanager
    def payload(self, stream):
        self.assertFalse(stream.writable())
        self.assertEqual(stream.read(), b'text')
        yield SimpleNamespace(readbytes=lambda name: self.kernel if name == boot.KERNEL else b'addon')

    def inspect_files(self, fs, details):
        details.update(self.details)
        return menu, SEED, self.hashes, REVISION

    def prepare(self, slot):
        self.slot = slot
        self.other = 'a' if slot == 'b' else 'b'
        self.window = gpt.image((0x47, 0x3a) if slot == 'a' else (0x3a, 0x47))
        self.original = b'old.' * (2*B)
        self.old = self.original + b'Z' * (slots.BOOT_BYTES - len(self.original))
        self.new = TARGET + self.old[len(TARGET):]
        self.files[self.folder / f'boot_{slot}.full'] = self.old
        self.files[self.folder / f'boot_{self.other}.full'] = b'I' * slots.BOOT_BYTES
        self.meta = dict(device_tag=gpt.TAG, slot=slot, blocks=gpt.BLOCKS, lun=3,
                         image_bytes=len(self.original), image_sha256=slots.digest(self.original))
        for key in 'ab':
            self.meta[f'boot_{key}_sha256'] = slots.digest(self.files[self.folder / f'boot_{key}.full'])
        backup = slots.pack(self.meta, self.window)
        self.files[self.folder / 'current.sgpt'] = backup
        self.files[self.folder / 'current.sgpt.sha256'] = (slots.digest(backup) + '\n').encode()
        before = gpt.source_record(False)
        before.update(image_bytes=len(self.original), image_sha256=slots.digest(self.original))
        before['files'][boot.DATA] = boot.SEED_SHA
        self.files[self.root / 'manifest'] = json.dumps(before).encode()
        self.files[self.root / 'key'] = KEY
        self.files[self.root / 'seed'] = SEED
        self.files[self.base / boot.NAME] = TARGET
        self.files[self.base / boot.MANIFEST] = json.dumps(self.target).encode()
        self.files[self.base / (boot.NAME + '.sha256')] = (slots.digest(TARGET) + '  ' + boot.NAME + '\n').encode()
        values = dict(zip(slots.fastboot.NAMES[:4], ('sheng', 'no', 'yes', slot)))
        for key in 'ab':
            values.update({f'slot-successful:{key}': 'yes' if slot == key else 'no',
                           f'slot-unbootable:{key}': 'no', f'slot-retry-count:{key}': '0' if slot == key else '7'})
        values.update(dict(zip(slots.EXTRA, (gpt.SERIAL, '2', 'yes', str(slots.BOOT_BYTES), str(slots.BOOT_BYTES)))))
        for name, record in (('before', before), ('after', self.target)):
            self.files[self.root / (name + '.txt')] = ''.join(f'{k}: {v}\n' for k, v in values.items()).encode()
            observation = dict(source='fixed', slot=slot, desktop=True, persistent_data=True, device_tag=gpt.TAG,
                               image_sha256=record['image_sha256'],
                               sheng_build='sheng/26C5035r/8gb/16k/' + record['kernel_commit'])
            self.files[self.root / (name + '.json')] = json.dumps(observation).encode()
        self.common = dict(folder=self.folder, snapshot=self.root/'before.txt', desktop=self.root/'before.json',
                           manifest=self.root/'manifest', expected_commit=gpt.COMMIT,
                           expected_sha256=before['image_sha256'], public_key=self.root/'key', seed=self.root/'seed',
                           fingerprint=slots.digest(KEY), floor=42, bootstrap=self.base,
                           bootstrap_sha256=slots.digest(TARGET), bootstrap_commit=REVISION,
                           backup_sha256=slots.digest(backup))
        front, tail = layout.gpt()
        root = bytearray(B)
        struct.pack_into('<8sIIQ', root, 0, b'SHNGROOT', 2, 6, geo.ROOT_BYTES)
        root[-32:] = sha256(root[:-32]).digest()
        self.enterContext(patch.object(geo, 'ROOT_DIGEST', bytes(root[-32:])))
        identity = layout.DISK + geo.seed_identity(SEED)
        windows = bytes(front + tail + root + layout.data_header(identity[16:]))
        records = b''.join(provision.journal.initial(identity, KEY, 42))
        raw = windows + records
        self.files[self.root/'metadata'] = raw
        self.init = slots.digest(b'sheng-ota-init/v1\0' + sha256(backup).digest() + sha256(TARGET).digest()
                                 + bytes.fromhex(REVISION) + sha256(windows).digest() + records)
        for name in (provision.INTENT, provision.COMPLETE):
            self.files[self.folder/name] = (self.init+'\n').encode()
        self.setup_args = dict(init_sha256=self.init, metadata=self.root/'metadata', metadata_sha256=slots.digest(raw))
        self.observe(self.new, bound=True)

    def observe(self, data, bound=False, window=None, **fields):
        size = len(TARGET) if bound else len(data)
        meta = dict(self.meta, image_bytes=size, image_sha256=slots.digest(data[:size]))
        meta[f'boot_{self.slot}_sha256'] = slots.digest(data)
        meta.update(fields)
        readback = slots.pack(meta, self.window if window is None else window)
        self.files[self.root/'readback'] = readback
        self.files[self.root/'observed'] = data
        self.after = dict(readback=self.root/'readback', readback_sha256=slots.digest(readback))

    def invoke(self, action, code=0, **changes):
        flags = dict(self.common)
        if action != 'plan':
            flags.update(self.setup_args, **self.after)
        if action == 'verify':
            flags.update(after_snapshot=self.root/'after.txt', after_desktop=self.root/'after.json')
        flags.update(changes)
        argv = [action]
        for key, value in flags.items():
            if value is not None:
                argv += ['--'+key.replace('_', '-')]
                if value is not True:
                    argv.append(str(value))
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = plan.main(argv)
        self.assertEqual(result, code, err.getvalue())
        for private in (gpt.TAG, 'PRIVATE', self.init, slots.digest(KEY), 'fastboot', 'traceback'):
            self.assertNotIn(private.lower(), (out.getvalue()+err.getvalue()).lower())
        if code == 2:
            self.assertFalse(out.getvalue())
            return None
        report = json.loads(out.getvalue())
        self.assertFalse(report['writable'] or report['hardware_verified'])
        return report

    def test_both_active_slots(self):
        for slot in 'ab':
            self.prepare(slot)
            self.assertEqual(self.invoke('plan')['initialization'], 'matching-receipts-only')
            result = self.invoke('verify')
            self.assertEqual(result['slot'], slot)
            self.assertEqual((result['from_revision'], result['to_revision']), (gpt.COMMIT[:12], REVISION[:12]))
            self.assertTrue(result['fixed_boot_evidence'])
            self.assertEqual(result['initialization'], 'recomputed-with-genesis')
            self.assertEqual(self.invoke('verify', metadata=None, metadata_sha256=None)['initialization'],
                             'pinned-receipts-only')

    def test_legacy_requires_the_pinned_original(self):
        before = self.root/'before.json'
        observation = json.loads(self.files[before])
        observation.update(sheng_build='legacy-2a3fb9c', original_archive_sha256=boot.OLD_ARCHIVE)
        self.files[before] = json.dumps(observation).encode()
        args = dict(manifest=None, original_2a3fb9c=True, expected_commit=boot.OLD_COMMIT)
        self.invoke('plan', 2, **args)
        with patch.object(boot, 'OLD_IMAGE', slots.digest(self.original)), patch.object(slots, 'REFERENCE_BYTES', len(self.original)):
            self.invoke('verify', **args)
            self.files[before] = json.dumps(dict(observation, original_archive_sha256='f'*64)).encode()
            self.invoke('plan', 2, **args)

    def test_changed_backup_or_pin(self):
        for name in ('boot_a.full', 'boot_b.full', 'current.sgpt', 'current.sgpt.sha256'):
            path = self.folder/name
            data = self.files[path]
            for bad in (data[:-1], gpt.flip(data, len(data)-1)):
                self.files[path] = bad
                self.invoke('plan', 2)
            self.files[path] = data
        for field in ('fingerprint', 'expected_sha256', 'bootstrap_sha256', 'backup_sha256',
                      'expected_commit', 'bootstrap_commit'):
            self.invoke('plan', 2, **{field: 'f'*len(self.common[field])})
        self.invoke('plan', 2, floor=41)
        self.invoke('verify', 2, readback_sha256='a'*64)

    def test_receipt_must_match_the_actual_genesis(self):
        self.invoke('verify', 2, init_sha256=None)
        self.invoke('verify', 2, init_sha256='0'*64)
        raw = self.files[self.root/'metadata']
        for offset in (510, 6*B, 11*B+52, 12*B+24, 13*B+80, 15*B-1):
            changed = gpt.flip(raw, offset)
            self.files[self.root/'metadata'] = changed
            self.invoke('verify', 2, metadata_sha256=slots.digest(changed))
        del self.files[self.folder/provision.COMPLETE]
        self.invoke('plan', 2)
        del self.files[self.folder/provision.INTENT]
        self.assertEqual(self.invoke('plan')['initialization'], 'not-recorded')
        self.invoke('verify', 2)

    def test_individually_valid_evidence_from_another_setup(self):
        wrong = 'd'*64
        for name in (provision.INTENT, provision.COMPLETE):
            self.files[self.folder/name] = (wrong+'\n').encode()
        self.invoke('verify', 2, init_sha256=wrong)
        self.invoke('verify', 2, metadata_sha256=None)
        self.invoke('plan', 2, readback=self.root/'readback')
        self.invoke('plan', 2, active_copy=self.root/'observed')

    def test_linked_or_missing_inputs(self):
        for path in (self.folder, self.root/'before.txt', self.root/'after.json',
                     self.folder/'current.sgpt', self.folder/'boot_b.full', self.base/boot.MANIFEST):
            self.links.add(path)
            self.invoke('verify', 2)
            self.links.clear()
        del self.files[self.folder/'boot_b.full']
        self.invoke('plan', 2)

    def test_target_identity_transport_and_unsafe_paths(self):
        self.links.add(self.base / boot.NAME)
        self.invoke('plan', 2)
        self.links.clear()
        self.unpack.return_value = (None, b'X'+PREFIX[1:], TREE, [], b'text')
        self.invoke('plan', 2)
        self.unpack.return_value = (None, PREFIX, TREE, [], b'text')
        for changes in ({'encoder': True}, {'ota_transport_sha256': 'a'*64}):
            self.files[self.base/boot.MANIFEST] = json.dumps(dict(
                self.target, features=dict(self.target['features'], **changes))).encode()
            self.invoke('plan', 2)
        self.files[self.base/boot.MANIFEST] = json.dumps(self.target).encode()
        self.files[self.base/'unexpected'] = b'PRIVATE'
        self.invoke('plan', 2)

    def test_unconfirmed_or_foreign_boot(self):
        for name in ('before', 'after'):
            snapshot, desktop = self.root/(name+'.txt'), self.root/(name+'.json')
            raw = self.files[snapshot]
            for bad in (raw.replace(b'slot-successful:a: yes', b'slot-successful:a: no'),
                        raw.replace(gpt.SERIAL.encode(), b'other'), raw+b'extra\n'):
                self.files[snapshot] = bad
                self.invoke('verify', 2)
            self.files[snapshot] = raw
            fixed = self.files[desktop]
            for change in ({'source':'temporary'}, {'persistent_data':False}, {'desktop':1}, {'slot':'b'}):
                self.files[desktop] = json.dumps(dict(json.loads(fixed), **change)).encode()
                self.invoke('verify', 2)
            self.files[desktop] = fixed
        self.invoke('verify', 2, after_snapshot=self.root/'before.txt')
        self.invoke('verify', 2, after_desktop=None)

    def test_inactive_slot_gpt_and_tail_are_preserved(self):
        for fields in ({'boot_b_sha256':'0'*64}, {'device_tag':'f'*64}, {'lun':4},
                       {'window':gpt.image((0x47, 0x32))}):
            self.observe(self.new, bound=True, **fields)
            self.invoke('verify', 2)
        self.observe(gpt.flip(self.new, len(self.new)-1), bound=True)
        self.invoke('verify', 2)

    def test_interrupted_installation(self):
        for cut, expected in ((0, 'original'), (1, 'possible-prefix'), (B+20, 'possible-prefix'),
                              (len(TARGET), 'target')):
            data = self.new[:cut] + self.old[cut:]
            self.observe(data)
            code = 3 if expected == 'possible-prefix' else 0
            result = self.invoke('assess', code, active_copy=self.root/'observed')
            self.assertEqual(result['result'], expected)
            self.assertFalse(result['fixed_boot_evidence'])
            self.invoke('verify', 2)
        self.observe(self.new[:B]+self.old[B:])
        self.assertEqual(self.invoke('assess', 3)['result'], 'unknown')
        self.files[self.root/'observed'] = self.new
        self.invoke('assess', 2, active_copy=self.root/'observed')

    def test_reject_live_arguments(self):
        err = StringIO()
        args = ['plan']
        for name, value in self.common.items():
            args += ['--'+name.replace('_', '-'), str(value)]
        with redirect_stderr(err), self.assertRaises(SystemExit) as refused:
            plan.main([*args, '--apply', 'PRIVATE'])
        self.assertEqual(refused.exception.code, 2)
        self.assertNotIn('PRIVATE', err.getvalue())


class InterruptedWrites(unittest.TestCase):
    def test_all_cuts_and_disjoint_writes(self):
        original = b'abcdefghi' * 5
        target = b'axcdefgyzzkxyij' * 2
        new = target + original[len(target):]
        allowed = {new[:i]+original[i:] for i in range(len(target)+1)}
        with patch.object(plan, 'CHUNK', 4):
            for cut in range(len(target)+1):
                torn = new[:cut]+original[cut:]
                for data in (torn, torn[:cut]+b'!'+torn[cut+1:], torn[:cut+3]+new[cut+3:]):
                    expected = ('original' if data == original else 'target' if data == new else
                                'possible-prefix' if data in allowed else 'unknown')
                    digest, result = plan._compare(BytesIO(original), target, len(original), slots.digest(original),
                                                   BytesIO(data), slots.digest(data))
                    self.assertEqual((digest, result), (slots.digest(new), expected))

    def test_real_extent_without_an_image(self):
        class Sparse:
            def __init__(self):
                self.left = slots.BOOT_BYTES

            def read(self, size):
                assert 0 < size <= plan.CHUNK
                count = min(self.left, size)
                self.left -= count
                return page[:count]

        self.assertEqual(slots.BOOT_BYTES, 192*1024**2)
        page = bytes(plan.CHUNK)
        old = sha256()
        for _ in range(slots.BOOT_BYTES//len(page)):
            old.update(page)
        _, result = plan._compare(Sparse(), b'text', slots.BOOT_BYTES, old.hexdigest(), Sparse(), old.hexdigest())
        self.assertEqual(result, 'original')


if __name__ == '__main__':
    unittest.main()
