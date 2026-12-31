#!/usr/bin/env python3
"""Synthetic sheng A/B metadata and rollback tests. Never opens a real block device or invokes qbootctl."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path, PurePosixPath
import runpy
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/sheng-slots'))
import linux_capture as linux
import sheng_gpt as gpt
import slots

BLOCKS = 131072
B = 4096
NAMES = ('boot_a', 'boot_b', 'init_boot_a', 'init_boot_b', 'dtbo_a', 'dtbo_b', 'vendor_boot_a', 'vendor_boot_b')
SERIAL = 'PRIVATE_SERIAL_TEST_ONLY'
TAG = linux.device_tag(SERIAL)
COMMIT = 'a1' * 20
IMAGE = bytes(range(256)) * 32
BOOT = runpy.run_path(str(Path(__file__).with_name('maintenance-boot.py')))


def source_record(encoder=None):
    details = None if encoder is None else {
        'encoder': encoder, 'runtime': {name: slots.digest(name.encode()) for name in BOOT['RUNTIME_FILES']}}
    files = {name: slots.digest(name.encode()) for name in BOOT['FILES']}
    files[BOOT['DATA']] = BOOT['SEED_SHA']
    return BOOT['record'](IMAGE, b'synthetic menu', files, COMMIT, details)


def image(flags=(0x17, 0x3a), alter=None, count=128):
    """Build both standard GPT copies independently of the production encoder."""
    mbr = bytearray(B)
    mbr[510:512] = b'\x55\xaa'
    mbr[450] = 0xee
    struct.pack_into('<II', mbr, 454, 1, BLOCKS - 1)
    copies = []
    for backup in (False, True):
        here, other = (BLOCKS - 1, 1) if backup else (1, BLOCKS - 1)
        header = bytearray(B)
        header[100:] = bytes([0xed if backup else 0x4b]) * (B - 100)
        struct.pack_into('<8sIIIIQQQQ16sQIII', header, 0, b'EFI PART', 65536, 92, 0, 0, here, other,
                         6, BLOCKS - 6, b'0123456789abcdef', BLOCKS - 5 if backup else 2, count, 128, 0)
        entries = bytearray(4 * B)
        start = 256
        for i, label in enumerate(NAMES):
            # Put the B entry in a different sector. Leave unrelated upper and lower attributes set.
            index = min(65,count-1) if i == 1 else i
            attrs = (flags[i] << 48 if i < 2 else 0) | 0x1000000000000005
            extent = gpt.BOOT_BYTES // B if i < 2 else 50
            struct.pack_into('<16s16sQQQ72s', entries, 128 * index, bytes([i + 11]) * 16, bytes([i + 1]) * 16,
                             start, start + extent - 1, attrs, label.encode('utf-16-le'))
            start += extent
        if alter:
            alter(header, entries, backup)
        struct.pack_into('<I', header, 88, zlib.crc32(entries[:count*128]))
        struct.pack_into('<I', header, 16, zlib.crc32(header[:92]))
        copies.append(entries + header if backup else header + entries)
    return bytes(mbr + copies[0] + copies[1])


def flip(data, byte):
    out = bytearray(data)
    out[byte] ^= 0x01
    return bytes(out)


class Tables(unittest.TestCase):
    def test_capacity_agrees_with_fastboot(self):
        self.assertEqual(slots.fastboot.BOOT_BYTES, gpt.BOOT_BYTES)

    def test_declared_array_and_protective_mbr_variants(self):
        for count in (32,64,96,128):
            for protective in (BLOCKS-1,0xffffffff):
                window=bytearray(image(count=count))
                struct.pack_into('<I',window,458,protective)
                for start,pad in ((2,0x32),(6,0x85)):
                    space=4*B-count*128
                    extra=start*B+count*128
                    window[extra:extra+space]=bytes([pad])*space
                window=bytes(window)
                pair=gpt.inspect(window,BLOCKS)
                self.assertEqual(pair['b'].number,min(count,66))
                marked=gpt.stages(window,BLOCKS,'a')[-1]
                self.assertEqual(gpt.inspect(marked,BLOCKS)['a'].flags,0x57)
                for start in (2,6):
                    self.assertEqual(marked[start*B+count*128:(start+4)*B],
                                     window[start*B+count*128:(start+4)*B])
        with self.assertRaises(ValueError):
            gpt.inspect(image(count=64)[:6*B]+image(count=128)[6*B:],BLOCKS)
        for count in (31,33,63,127):
            with self.assertRaises(ValueError):
                gpt.inspect(image(count=count),BLOCKS)

    def test_correct_bit_only_both_slots(self):
        for active, flags, entry in [('a', (0x17, 0x3a), 0), ('b', (0x3a, 0x0f), 65)]:
            old = image(flags)
            checkpoints = gpt.stages(old, BLOCKS, active)
            self.assertEqual(len(checkpoints), 4)
            after = checkpoints[-1]
            allowed = set()
            for hdr, arr in ((B, 2 * B), (10 * B, 6 * B)):
                allowed.update(range(hdr + 16, hdr + 20))
                allowed.update(range(hdr + 88, hdr + 92))
                bit = arr + entry * 128 + 54
                self.assertEqual(after[bit] ^ old[bit], 64)
                allowed.add(bit)
            self.assertTrue({i for i in range(len(old)) if old[i] != after[i]} <= allowed)
            self.assertEqual(gpt.stages(after, BLOCKS, active), [])
            self.assertEqual(gpt.recover(old, after, BLOCKS, active), old)

    def test_damaged_crc_each_copy(self):
        old = image()
        for index in (B + 16, 2 * B + 80, 6 * B + 100, 10 * B + 16):
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, 'CRC'):
                gpt.inspect(flip(old, index), BLOCKS)
        for bad in (old[:-1], old + b'\0', flip(old, 510), flip(old, 454)):
            with self.assertRaises(ValueError):
                gpt.inspect(bad, BLOCKS)
        with self.assertRaises(ValueError):
            gpt.inspect(old, BLOCKS + 1)

    def test_resigned_bad_geometry(self):
        for at, value in ((8, 0), (12, 32), (20, 1), (24, 9), (32, 99), (40, 5), (48, BLOCKS - 5),
                          (72, 1), (80, 0xffffffff), (84, 256)):
            for copy in (False, True):
                def change(h, _, backup):
                    if backup == copy:
                        struct.pack_into('<I', h, at, value)
                with self.subTest(field=at, backup=copy), self.assertRaises(ValueError):
                    gpt.inspect(image(alter=change), BLOCKS)

    def test_resigned_bad_entries(self):
        def bad_label(name):
            return lambda h, entries, b: struct.pack_into('<72s', entries, 2 * 128 + 56, name.encode('utf-16-le'))

        for alter in (bad_label('boot_a'), bad_label('Boot_B'), bad_label('boot_b\0hidden'),
                      bad_label('userdata'), bad_label('different'),
                      lambda h, e, b: struct.pack_into('<16s', e, 16, bytes(16)),
                      lambda h, e, b: struct.pack_into('<16s', e, 16, b'\x02' * 16),
                      lambda h, e, b: struct.pack_into('<Q', e, 32, 1),
                      lambda h, e, b: struct.pack_into('<Q', e, 40, 258),
                      lambda h, e, b: struct.pack_into('<Q', e, 2 * 128 + 32, 500),
                      lambda h, e, b: struct.pack_into('<Q', e, 2 * 128 + 40, BLOCKS),
                      lambda h, e, b: struct.pack_into('<I', h, 56, int(b)),
                      lambda h, e, b: struct.pack_into('<I', e, 48, int(b))):
            with self.assertRaises(ValueError):
                gpt.inspect(image(alter=alter), BLOCKS)

    def test_reject_unsafe_states(self):
        for flags, selected in [((0x17, 0x3f), 'a'), ((0x17, 0x3a), 'b'), ((0x03, 0x3a), 'a'),
                                ((0x97, 0x3a), 'a'), ((0x07, 0x3a), 'a'), ((0x14, 0x3a), 'a')]:
            with self.assertRaises(ValueError):
                gpt.stages(image(flags), BLOCKS, selected)

    def test_power_loss_and_torn_sectors(self):
        for slot, flags in [('a', (0x17, 0x3a)), ('b', (0x3a, 0x0f))]:
            old = previous = image(flags)
            for step, following in enumerate(gpt.stages(old, BLOCKS, slot), 1):
                # Test every distinct torn-sector state, including each changed byte in the two CRCs.
                cuts = [i + 1 for i in range(len(old)) if previous[i] != following[i]]
                self.assertEqual(len({(cut - 1) // B for cut in cuts}), 1)
                for cut in [0, *cuts]:
                    torn = following[:cut] + previous[cut:]
                    gpt.copy_at(torn, BLOCKS, step > 2)  # untouched opposite copy remains valid
                    self.assertEqual(gpt.recover(old, torn, BLOCKS, slot), old)
                if step < 4:
                    with self.assertRaises(ValueError):
                        gpt.inspect(following, BLOCKS)
                with self.assertRaises(ValueError):
                    gpt.recover(old, flip(following, B + 2222), BLOCKS, slot)
                previous = following
            with self.assertRaises(ValueError):
                gpt.recover(old, image((0x3f, 0x3a)), BLOCKS, slot)


class LinuxEvidence(unittest.TestCase):
    def test_controller_and_lun(self):
        self.assertEqual(linux.host_lun(PurePosixPath('/1d84000.ufshc/host0/0:0:0:4')), 4)
        for path in ('/usb/0:0:0:4', '/1d84000.ufshc/0:0:0:196', '/1d84000.ufshc/sde'):
            with self.assertRaises(ValueError):
                linux.host_lun(PurePosixPath(path))

    def test_fake_sysfs_and_duplicate_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev, block = root / 'dev', root / 'class/block'
            links = dev / 'disk/by-partlabel'
            links.mkdir(parents=True)
            block.mkdir(parents=True)
            real_resolve = Path.resolve
            redirects = {}

            def add_node(label, parent, lun, number, first, blocks, capacity):
                part_name = f'{parent}{number}'
                # NTFS cannot name a directory with the Linux SCSI address.
                disk = root / '1d84000.ufshc' / f'lun-{lun}' / 'block' / parent
                part = disk / part_name
                part.mkdir(parents=True)
                (disk / 'queue').mkdir(exist_ok=True)
                (disk / 'queue/logical_block_size').write_text('4096')
                (disk / 'dev').write_text(f'8:{lun * 16}')
                (disk / 'size').write_text(str(capacity * 8))
                (part / 'partition').write_text(str(number))
                (part / 'uevent').write_text('PARTNAME=' + label + '\n')
                (part / 'start').write_text(str(first * 8))
                (part / 'size').write_text(str(blocks * 8))
                (part / 'dev').write_text(f'8:{lun * 16 + number}')
                (links / label).touch()
                (block / part_name).mkdir()
                (block / part_name / 'partition').touch()
                redirects[block / part_name] = part
                redirects[links / label] = dev / part_name

            add_node('boot_a', 'sdc', 2, 1, 256, 49152, BLOCKS)
            add_node('boot_b', 'sdc', 2, 66, 49408, 49152, BLOCKS)
            add_node('userdata', 'sda', 0, 29, 3094592, 64007163 - 3094592, 64007168)

            def resolve(path, *args, **kwargs):
                return redirects[path] if path in redirects else real_resolve(path, *args, **kwargs)

            with patch.object(linux, 'SYS', root), patch.object(linux, 'DEV', dev), \
                    patch.object(linux, 'host_lun', side_effect=lambda host: int(host.name[-1])), \
                    patch.object(Path, 'resolve', resolve), patch.object(linux, 'check_node'):
                found = linux.discover()
                self.assertEqual((found['boot_a'].lun, found['boot_b'].first), (2, 49408))
                redirects[links / 'boot_a'] = dev / 'sdc66'
                with self.assertRaises(ValueError):
                    linux.discover()
                redirects[links / 'boot_a'] = dev / 'sdc1'
                add_node('boot_a', 'sdd', 3, 1, 256, 49152, BLOCKS)
                with self.assertRaises(ValueError):
                    linux.discover()

    def test_identity(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(linux, 'SYS', Path(tmp)), patch.object(linux,'PROC',Path(tmp)):
            root = Path(tmp) / 'firmware/devicetree/base'
            root.mkdir(parents=True)
            (root / 'serial-number').write_bytes(SERIAL.encode() + b'\0')
            (root / 'compatible').write_bytes(b'xiaomi,sheng\0qcom,sm8550\0')
            self.assertEqual(linux.identify(), TAG)
            (Path(tmp)/'cmdline').write_text('root=/dev/nothing androidboot.serialno='+SERIAL)
            (Path(tmp)/'bootconfig').write_text('androidboot.serialno = "'+SERIAL+'"\n')
            self.assertEqual(linux.identify(), TAG)
            (root/'serial-number').unlink()
            self.assertEqual(linux.identify(), TAG)
            (Path(tmp)/'cmdline').write_text('androidboot.serialno=other')
            with self.assertRaises(ValueError):
                linux.identify()
            for extra in ('androidboot.serialno='+SERIAL+' androidboot.serialno='+SERIAL,
                          'androidboot.serialno=', 'androidboot.serialno="unterminated'):
                (Path(tmp)/'cmdline').write_text(extra)
                with self.assertRaises(ValueError):
                    linux.identify()
            (Path(tmp)/'cmdline').write_text('')
            (root / 'compatible').write_bytes(b'xiaomi,other\0qcom,sm8550\0')
            with self.assertRaises(ValueError):
                linux.identify()
        for invalid in ('', '000000', 'unknown', 'invalid serial'):
            with self.assertRaises(ValueError):
                linux.device_tag(invalid)

    def test_layout_binding(self):
        a = linux.Node(Path('testDisk'), '8:64', 3, BLOCKS, 1, 256, gpt.BOOT_BYTES)
        b = linux.Node(a.disk, a.dev, a.lun, BLOCKS, 66, 49408, gpt.BOOT_BYTES)
        data = linux.Node(Path('dataDisk'), '8:0', 0, 64007168, 29, 3094592, (64007163 - 3094592) * B)
        nodes = dict(boot_a=a, boot_b=b, userdata=data)
        linux.check_layout(nodes)
        for label, field, value in [('boot_b', 'disk', Path('other')), ('boot_a', 'lun', 0),
                                    ('boot_b', 'dev', '8:65'), ('boot_a', 'size', 1024),
                                    ('boot_b', 'number', 1), ('userdata', 'first', 123)]:
            changed = linux.Node(**{**vars(nodes[label]), field: value})
            with self.assertRaises(ValueError):
                linux.check_layout({**nodes, label: changed})

    def test_qbootctl_only_queries(self):
        pair = gpt.inspect(image(), BLOCKS)
        expected = {('-c',): 'Current slot: _a'}
        for slot in 'ab':
            expected['-n', slot] = f'SLOT _{slot}: is not marked successful'
            expected['-b', slot] = f'SLOT _{slot}: is marked bootable'

        def fake(cmd, **opts):
            self.assertEqual(cmd[0], '/trusted/linux/qbootctl')
            self.assertEqual(opts['stdin'], subprocess.DEVNULL)
            self.assertFalse(opts.get('shell'))
            answer = expected.pop(tuple(cmd[1:]))
            return subprocess.CompletedProcess(cmd, 0, (answer + '\n').encode(), b'')

        with patch.object(linux, 'QBOOTCTL') as binary, patch.object(linux.subprocess, 'run', side_effect=fake):
            exe = binary.resolve.return_value
            exe.stat.return_value.st_mode = 0o100755
            exe.stat.return_value.st_uid = 0
            exe.__str__.return_value = '/trusted/linux/qbootctl'
            linux.qbootctl(pair, 'a')
            self.assertFalse(expected)
            expected['-c',] = 'Current slot: _b'
            with self.assertRaises(ValueError):
                linux.qbootctl(pair, 'a')

    def test_prefix_is_not_full_rollback(self):
        sample = IMAGE + b'\xff' * B
        part = gpt.Partition(1, 2, 4, 0x17)
        read = lambda offset, count: sample[offset - 2 * B:offset - 2 * B + count]
        self.assertEqual(linux.fingerprint(read, part, len(IMAGE)), (slots.digest(sample), slots.digest(IMAGE)))
        with self.assertRaises(ValueError):
            linux.fingerprint(lambda pos, n: bytes(n - 1), part, len(IMAGE))


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        # Scale partition payloads only for local file I/O. GPT parser tests above use the real 192 MiB size.
        for mod in (slots, linux, gpt):
            self.enterContext(patch.object(mod, 'BOOT_BYTES', 16 * B))
        self.a = IMAGE + bytes(14 * B)
        self.b = b'B' * (16 * B)
        self.window = image()
        self.build = source_record()
        self.record = dict(device_tag=TAG, slot='a', source='fixed', desktop=True, persistent_data=True,
                           image_sha256=slots.digest(IMAGE), sheng_build='sheng/26C5035r/8gb/16k/' + COMMIT)
        self.meta = dict(device_tag=TAG, blocks=BLOCKS, lun=3, slot='a', image_bytes=len(IMAGE),
                         image_sha256=slots.digest(IMAGE), boot_a_sha256=slots.digest(self.a),
                         boot_b_sha256=slots.digest(self.b))
        self.snapshot = dict(zip(slots.fastboot.NAMES, ('sheng', 'no', 'yes', 'a', 'no', 'no', '2', 'no', 'no', '7')))
        self.snapshot.update(dict(zip(slots.EXTRA, (SERIAL, '2', 'yes', '0x10000', '0x10000'))))
        self.backup = slots.pack(self.meta, self.window)
        self.save('original', self.backup)
        self.save('desktop', self.record)
        self.save('manifest', self.build)
        self.save('a', self.a)
        self.save('b', self.b)
        self.save_snapshot()
        self.base = ['--backup', self.folder / 'original', '--backup-sha256', slots.digest(self.backup)]
        self.readback = ['verify', *self.base, '--snapshot', self.folder / 'snapshot', '--observed']
        self.command = ['rehearse', *self.base, '--snapshot', self.folder / 'snapshot', '--desktop',
                        self.folder / 'desktop', '--manifest', self.folder / 'manifest', '--rollback-a', self.folder / 'a',
                        '--rollback-b', self.folder / 'b', '--out', self.folder / 'new']

    def save(self, filename, data):
        raw = json.dumps(data).encode() if isinstance(data, dict) else data
        (self.folder / filename).write_bytes(raw)

    def save_snapshot(self, changes=None):
        values = {**self.snapshot, **(changes or {})}
        self.save('snapshot', ''.join(f'(bootloader) {k}: {v}\n' for k, v in values.items()).encode())

    def invoke(self, args, code):
        stdout, stderr = StringIO(), StringIO()
        with patch.object(sys, 'argv', ['slots.py', *map(str, args)]), redirect_stdout(stdout), redirect_stderr(stderr):
            result = slots.main()
        output = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(result, code, output)
        self.assertNotIn(SERIAL, output)
        self.assertNotIn(TAG, output)
        return output

    def test_capture_and_full_round_trip(self):
        with patch.object(slots, 'capture', return_value=(self.meta, self.window)):
            self.invoke(['capture', '--manifest', self.folder / 'manifest', '--out', self.folder / 'capture'], 0)
        self.assertEqual((self.folder / 'capture').read_bytes(), self.backup)
        self.invoke(['audit', '--snapshot', self.folder / 'snapshot', '--backup', self.folder / 'capture'], 1)
        self.invoke(self.command, 0)
        self.invoke([*self.readback, self.folder / 'new'], 2)  # A rehearsal is not a capture.
        self.save('post', slots.pack(self.meta, image((0x57, 0x3a))))
        self.invoke([*self.readback, self.folder / 'post'], 2)  # Stale snapshot.
        self.save_snapshot({'slot-successful:a': 'yes', 'serialno': 'WrongDevice'})
        self.invoke([*self.readback, self.folder / 'post'], 2)
        self.save_snapshot({'slot-successful:a': 'yes'})
        self.invoke([*self.readback, self.folder / 'post'], 0)
        self.invoke([*self.readback, self.folder / 'original'], 2)
        self.save_snapshot()
        self.invoke(['restore', *self.base, '--interrupted', self.folder / 'new', '--out', self.folder / 'ok'], 0)
        self.assertEqual((self.folder / 'ok').read_bytes(), self.backup)
        self.assertEqual((self.folder / 'original').read_bytes(), self.backup)
        self.invoke(self.command, 2)  # Never replace even our own output.

    def test_source_release_records(self):
        for encoder in (None, False, True):
            with self.subTest(encoder=encoder):
                build = source_record(encoder)
                self.assertEqual(build['schema'], 1 if encoder is None else 2)
                self.save('manifest', build)
                target = self.folder / f'capture-{encoder}'
                with patch.object(slots, 'capture', return_value=(self.meta, self.window)) as collect:
                    self.invoke(['capture', '--manifest', self.folder / 'manifest', '--out', target], 0)
                    collect.assert_called_once_with(len(IMAGE))
                self.assertEqual(target.read_bytes(), self.backup)
                self.invoke([*self.command[:-1], self.folder / f'model-{encoder}'], 0)

    def test_capture_refuses_mismatched_prefix_before_publish(self):
        for key, wrong in [('image_sha256', slots.digest(b'another image')), ('image_bytes', len(IMAGE) + B)]:
            with self.subTest(field=key), patch.object(slots, 'capture', return_value=(
                    {**self.meta, key: wrong}, self.window)), patch.object(slots, 'publish') as publish:
                msg = self.invoke(['capture', '--manifest', self.folder / 'manifest', '--out', self.folder / 'new'], 2)
                self.assertIn('prefix', msg)
                publish.assert_not_called()
        # The same collector can preserve evidence without associating a source manifest.
        full = {**self.meta, 'image_bytes': len(self.a), 'image_sha256': slots.digest(self.a)}
        with patch.object(slots, 'capture', return_value=(full, self.window)) as collect:
            self.invoke(['capture', '--out', self.folder / 'full'], 0)
            collect.assert_called_once_with(len(self.a))
            self.assertEqual((self.folder / 'full').read_bytes(), slots.pack(full, self.window))
        self.assertFalse((self.folder / 'new').exists())

    def test_invalid_release_records_refused_before_capture(self):
        current = source_record(False)
        features = current['features']
        installed = features['installed']
        invalid = [{**self.build, 'schema': value} for value in (True, 1.0, 2, 3, '2')]
        invalid.extend({**current, key: value} for key, value in (
            ('schema', 1), ('schema', 2.0), ('cpu_page_bytes', 16384.0), ('ram_gb', 8.0),
            ('kind', 'reference-repack'), ('features', None), ('features', {'encoder': True}),
            ('features', {**features, 'encoder': 0}), ('features', {**features, 'extra': False})))
        for bad in (None, {}, {**installed, 'extra': 'a' * 64}, {**installed, 'audio': 123},
                    {**installed, 'metal': 'b' * 63}, {**installed, 'launchd': 'z' * 64}):
            invalid.append({**current, 'features': {**features, 'installed': bad}})
        for record in (self.build, current):
            files = record['files']
            invalid.extend({k: v for k, v in record.items() if k != field} for field in record)
            invalid.extend({**record, key: value} for key, value in (
                ('extra', True), ('menu_sha256', 'bad'), ('menu_sha256', None), ('files', {}),
                ('files', {**files, 'unexpected': 'a' * 64}), ('files', {**files, BOOT['KERNEL']: 'bad'}),
                ('files', {**files, BOOT['KERNEL']: BOOT['OLD_KERNEL']}),
                ('files', {**files, BOOT['DATA']: 'b' * 64}), ('kernel_commit', BOOT['OLD_COMMIT']),
                ('image_sha256', BOOT['RC1_IMAGE']), ('image_sha256', BOOT['OLD_IMAGE'])))
        with patch.object(slots, 'capture') as collect:
            for index, build in enumerate(invalid):
                with self.subTest(index=index):
                    self.save('manifest', build)
                    self.invoke(['capture', '--manifest', self.folder / 'manifest', '--out', self.folder / 'new'], 2)
                    self.invoke(self.command, 2)
            collect.assert_not_called()
        self.assertFalse((self.folder / 'new').exists())

    def test_mocked_read_only_capture(self):
        nodes = {f'boot_{s}': linux.Node(Path('model'), '8:48', 3, BLOCKS, p.number, p.first, p.size)
                 for s, p in gpt.inspect(self.window, BLOCKS).items()}
        content = {0: self.window[:6 * B], (BLOCKS - 5) * B: self.window[6 * B:],
                   nodes['boot_a'].first * B: self.a, nodes['boot_b'].first * B: self.b}
        reads = []

        def pread(fd, size, offset):
            reads.append(offset)
            self.assertEqual(fd, 42)
            self.assertEqual(size, len(content[offset]))
            return content[offset]

        def open_read_only(path, flags):
            self.assertEqual((path, flags), (Path('model'), 12))
            return 42

        fake = SimpleNamespace(O_RDONLY=0, O_NOFOLLOW=4, O_CLOEXEC=8, open=open_read_only,
                               fdopen=lambda *args, **kwargs: FakeFile(), pread=pread,
                               fstat=lambda fd: SimpleNamespace(st_mode=0o060000, st_rdev=123),
                               major=lambda dev: 8, minor=lambda dev: 48)

        class FakeFile(BytesIO):
            def fileno(self):
                return 42

        with patch.object(linux, 'os', fake), patch.object(linux.sys, 'platform', 'linux'), \
                patch.object(linux, 'identify', return_value=TAG), patch.object(linux, 'discover', return_value=nodes), \
                patch.object(linux, 'qbootctl'):
            self.assertEqual(linux.capture(len(IMAGE)), (self.meta, self.window))
            self.assertEqual(len(reads), 6)
            with patch.object(linux, 'discover', side_effect=[nodes, {}]), self.assertRaises(ValueError):
                linux.capture(len(IMAGE))
            with patch.object(linux, 'identify', side_effect=[TAG, '0' * 64]), self.assertRaises(ValueError):
                linux.capture(len(IMAGE))
            fake.minor = lambda dev: 47
            with self.assertRaises(ValueError):
                linux.capture(len(IMAGE))

    def test_raw_image_audit(self):
        path = self.folder / 'model'
        with patch.object(gpt, 'BOOT_BYTES', 16 * B):
            # Keep the fixture small by using a smaller disk in both headers and the protective MBR.
            with patch.dict(globals(), BLOCKS=2048):
                raw = image()
                body = bytes((BLOCKS - 11) * B)
                self.save('model', raw[:6 * B] + body + raw[6 * B:])
            report = self.invoke(['audit', '--image', path, '--snapshot', self.folder / 'snapshot'], 1)
            self.assertIn('unverified', report)
            self.assertIn('boot_b partition=66', report)

    def test_mismatched_image_prefix(self):
        meta = {**self.meta, 'boot_a_sha256': slots.digest(self.b)}
        raw = slots.pack(meta, self.window)
        self.save('original', raw)
        self.save('a', self.b)
        self.command[4] = slots.digest(raw)
        self.assertIn('prefix', self.invoke(self.command, 2))

    def test_interrupted_restore(self):
        for step in range(1, 4):
            path = self.folder / f'cut{step}'
            restored = self.folder / f'back{step}'
            self.invoke([*self.command[:-1], path, '--stop-after', step], 0)
            self.invoke([*self.readback, path], 2)
            self.invoke(['restore', *self.base, '--interrupted', path, '--out', restored], 0)
            self.assertEqual(restored.read_bytes(), self.backup)

    def test_bad_device_and_flags(self):
        for name, bad in [('product', 'erhai'), ('serialno', 'OtherSerial'), ('slot-count', '3'),
                          ('has-slot:boot', 'no'), ('partition-size:boot_b', '8192'), ('slot-successful:b', 'yes'),
                          ('current-slot', 'b'), ('unlocked', 'no'), ('is-userspace', 'yes'),
                          ('slot-retry-count:a', '1'), ('slot-retry-count:b', '8'), ('slot-retry-count:a', '0xff')]:
            self.save_snapshot({name: bad})
            self.invoke(self.command, 2)
        for name in slots.EXTRA:
            with patch.dict(self.snapshot):
                self.snapshot.pop(name)
                self.save_snapshot()
                self.invoke(self.command, 2)
        self.assertFalse((self.folder / 'new').exists())

    def test_audit_requires_active_priority(self):
        for active, flags in [('a', (0x54, 0x3a)), ('b', (0x3a, 0x54))]:
            with self.subTest(active=active):
                other = 'b' if active == 'a' else 'a'
                self.save_snapshot({'current-slot': active, f'slot-successful:{active}': 'yes',
                                    f'slot-retry-count:{active}': '2', f'slot-retry-count:{other}': '7'})
                path = self.folder / 'observed'
                command = ['audit', '--snapshot', self.folder / 'snapshot', '--backup', path]
                meta = {**self.meta, 'slot': active}
                self.save('observed', slots.pack(meta, image(flags)))
                self.assertIn('zero priority', self.invoke(command, 2))
                valid = tuple(flag | 1 if slot == active else flag for slot, flag in zip('ab', flags))
                self.save('observed', slots.pack(meta, image(valid)))
                self.assertIn('marked successful', self.invoke(command, 0))

    def test_failed_or_unsupported_snapshot_never_matches_a_gpt(self):
        path = self.folder / 'snapshot'
        original = path.read_bytes()
        for extra in ('FAILED (remote: ' + SERIAL + ')', 'slot-successful:c: yes', 'slot-count: 2'):
            self.save('snapshot', original + extra.encode() + b'\n')
            self.invoke(['audit', '--snapshot', path, '--backup', self.folder / 'original'], 2)
            self.invoke(self.command, 2)
        self.assertFalse((self.folder / 'new').exists())

    def test_bad_provenance_and_backups(self):
        for field, value in [('device_tag', '0' * 64), ('desktop', 1), ('persistent_data', False),
                             ('source', 'temporary'), ('slot', 'b'), ('sheng_build', 'legacy/unavailable'),
                             ('image_sha256', '0' * 64)]:
            self.save('desktop', {**self.record, field: value})
            self.invoke(self.command, 2)
        self.save('desktop', self.record)
        for field, value in [('profile', 'other'), ('cpu_page_bytes', 4096), ('kernel_commit', 'b' * 40),
                             ('ram_gb', 12), ('image_sha256', '0' * 64), ('image_bytes', 1), ('kind', 'reference-repack')]:
            self.save('manifest', {**self.build, field: value})
            self.invoke(self.command, 2)
        self.save('manifest', self.build)
        self.save('b', self.a)
        self.invoke(self.command, 2)
        self.save('b', self.b)
        self.save('a', IMAGE)
        self.invoke(self.command, 2)
        self.save('a', self.a)
        self.save('original', flip(self.backup, 1024))
        self.invoke(self.command, 2)
        self.assertFalse((self.folder / 'new').exists())

    def test_wrong_transaction_refuses_restore(self):
        for bad in (flip(self.backup, 101), flip(self.backup, 9000), self.backup[:-1], self.backup + b'\0'):
            self.save('bad', bad)
            self.invoke(['restore', *self.base, '--interrupted', self.folder / 'bad', '--out', self.folder / 'new'], 2)
        self.assertFalse((self.folder / 'new').exists())

    def test_no_output_on_publish_failure(self):
        with patch.object(slots.os, 'fsync', side_effect=OSError('mock failure')):
            self.invoke(self.command, 2)
        self.assertFalse((self.folder / 'new').exists())
        self.assertFalse(list(self.folder.glob('.sheng-slot-*')))
        self.assertEqual((self.folder / 'original').read_bytes(), self.backup)

    def test_refuse_special_files(self):
        with self.assertRaises((OSError, ValueError)):
            slots.read_file(Path(os.devnull), 4096)
        with self.assertRaises(ValueError):
            slots.publish(slots.ROOT / 'never-create-this-backup', self.backup)


if __name__ == '__main__':
    unittest.main(verbosity=2)
