#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the owner, client and two-bank journal with one inert release.

The compact fixture starts with NOTBOOT!, has no EFI code or filesystem,
and can only be decoded by the in-memory fixture below. The only signing
key is ephemeral. No native decoder, subprocess, device or network runs.
"""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import gzip
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import socket
import ssl
import struct
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools/sheng-ota'), str(ROOT/'tools/sheng-slots')]
import activate
import apps
import channel
import geometry
import journal
import kernel_update as kernel
import ota_package
import ota_state
import publisher
import slots
import transport
import updater

MAINT = runpy.run_path(str(ROOT/'scripts/check-maintenance-boot.py'))
HTTP = runpy.run_path(str(ROOT/'scripts/check-sheng-ota-transport.py'))
FLOOR = 2
BASE = 'ab' * 20
B = 4096
HOST = 'release.example'
URL = 'https://' + HOST + '/test/release.json'
SEED = (struct.pack('<8sIIQQQQ', b'DBRDISK1', 1, B, 210 << 30, 1, 8*B, B)
        + b'X' * B)
DISK = b'test-only-disk!!' + geometry.seed_identity(SEED)
RADIO = {name: b'inert-' + name.encode() for name in ('amss.bin', 'm3.bin', 'board-2.bin', 'board.bin')}
RUNTIME = dict(MAINT['RUNTIME'])


def sha(data):
    return hashlib.sha256(data).hexdigest()


def framing(marker):
    # Only chunk headers and opaque, deliberately undecodable fixture tags.
    out = bytearray(struct.pack('<8sQII', b'UNXNFAT1', 256 << 20, 1 << 20, 256) + bytes(256*8))
    for index in range(256):
        struct.pack_into('<II', out, 24 + index*8, len(out), 16)
        out.extend(struct.pack('<II', 8, 1 << 20) + marker[:8])
    out.extend(bytes(-len(out) % B))
    return bytes(out)


def compact(files, malformed=False, different_shim=False):
    marker = hashlib.sha256(channel.encode({k: sha(v) for k, v in files.items()})).digest()
    packed = framing(marker)
    if malformed:
        packed = packed[:-1] + b'x'
    prefix = b'synthetic-prefix' + marker[:8] + (b'Z' if different_shim else b'P')*40
    stream = gzip.compress(prefix + packed, mtime=0)
    # Only the gzip extraction path consumes these offsets.
    data = struct.pack('<8sI', b'NOTBOOT!', len(stream)).ljust(B, b'\0') + stream
    return data.ljust(2*B, b'\0'), prefix, packed


def archive(members):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w', format=tarfile.USTAR_FORMAT) as tar:
        for name, data in members.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
    return out.getvalue()


class Release(unittest.TestCase):
    """Run the actual schema 2, addon, archive, ticket and release validators."""
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.owner = Ed25519PrivateKey.generate()
        self.key = self.owner.public_key().public_bytes_raw()
        self.pin = channel.fingerprint(self.key)
        self.age, self.identity = self.root/'no-executable', self.root/'no-identity'
        self.clear, self.images = {}, {}
        self.issued = []
        self.recovery = ota_package.recovery_module()
        self.boot = self.recovery.boot
        self.enterContext(patch.object(ota_package, 'recovery_module', return_value=self.recovery))
        self.enterContext(patch.object(ota_package, 'decrypt', self.decrypt))
        self.enterContext(patch.dict(sys.modules, {'uefi_firmware': None, 'pyfatfs': None}))
        self.blocked = []
        for module, name in ((subprocess, 'Popen'), (subprocess, 'run'), (subprocess, 'check_output'),
                             (socket, 'getaddrinfo'), (socket, 'create_connection'), (socket.socket, 'connect'),
                             (slots, 'capture'), (slots, 'getvars')):
            blocked = self.enterContext(patch.object(module, name, side_effect=AssertionError('unexpected I/O')))
            self.blocked.append(blocked)
        # Both policy consumers see the same synthetic seed. The regular
        # checksum sidecar, menu, file set and runtime checks remain active.
        for module in (self.boot, slots.boot):
            self.enterContext(patch.object(module, 'SEED_SHA', sha(SEED)))
        self.enterContext(patch.object(self.boot, 'unpack', side_effect=self.decode))
        self.enterContext(patch.object(self.boot, 'visit_payload', side_effect=self.visit))
        self.read_record = self.boot.read_record
        self.enterContext(patch.object(self.boot, 'read_record', side_effect=self.record))

    def tearDown(self):
        for blocked in self.blocked:
            blocked.assert_not_called()
        self.assertFalse(list(self.root.rglob('.candidate-*')))
        self.assertFalse(self.age.exists() or self.identity.exists())

    def record(self, path):
        if path.name == self.boot.MANIFEST:
            return self.read_record(path)
        self.assertEqual(path.name, 'manifest.json')
        if path.parent.name == 'fingerprint':
            return MAINT['BOARD_FW']
        self.assertEqual(path.parent.name, 'wcn7850')
        return dict(files={name: dict(bytes=len(data), sha256=sha(data)) for name, data in RADIO.items()})

    def decode(self, data):
        self.assertEqual(data[:8], b'NOTBOOT!')
        prefix, contents = self.images[sha(data)]
        return data[:B], prefix, b'D'*40, (), contents

    @staticmethod
    def visit(files, callback):
        return callback(SimpleNamespace(readbytes=files.__getitem__, walk=SimpleNamespace(files=files.keys)))

    @contextmanager
    def decrypt(self, path, identity, age, work):
        self.assertEqual((identity, age), (self.identity, self.age))
        self.assertEqual(tempfile.tempdir, str(work))
        clear = self.clear[sha(path.read_bytes())]
        self.issued.append(path.name)
        temporary = work/'fixture.tar'
        temporary.write_bytes(clear)
        try:
            yield temporary
        finally:
            temporary.unlink()

    def inputs(self, sequence=3, *, revision=None, floor=FLOOR, bad=None):
        b = self.boot
        revision = revision or f'{sequence:040x}'
        pin = self.pin if bad != 'owner' else '1'*64
        tag = ('sheng-ota-boot/v1/' + pin + '\0sheng-ota-floor/v1/' + str(floor) + '\0').encode()
        if bad == 'duplicate-floor':
            tag += b'sheng-ota-floor/v1/2\0'
        encoder = bad == 'encoder'
        kernel_bytes = (b'\xcf\xfa\xed\xfe' + tag + channel.PROFILE.encode() + b'/' + revision.encode() +
                        b'\0sheng-features/v1/encoder=' + (b'1' if encoder else b'0') + b'\0')
        files = {n: ('inert-' + n).encode() for n in b.FILES}
        files[b.CONFIG] = MAINT['menu']()
        files[b.KERNEL] = kernel_bytes
        files[b.DATA] = SEED if bad != 'seed' else SEED[:-1] + b'Y'
        radio = [('firmware/ath12k/WCN7850/hw2.0/' + name, data) for name, data in RADIO.items()]
        if bad == 'radio':
            radio.pop()
        files[b.KERNEL + '.gpuaddon'] = MAINT['addon'](MAINT['ADDON'] + MAINT['RUNTIME'] + radio)
        data, prefix, packed = compact(files, malformed=bad == 'framing', different_shim=bad=='other-shim')
        self.images[sha(data)] = (prefix, files)
        # Construct the expected public schema independently of boot.record().
        manifest = dict(schema=2, device='sheng', profile='macos-27.3-26C5035r', ram_gb=8, cpu_page_bytes=16384,
                        kernel_commit=revision, kind='source', image_bytes=len(data), image_sha256=sha(data),
                        menu_sha256=sha(files[b.CONFIG]), files={n:sha(files[n]) for n in b.FILES},
                        features=dict(encoder=encoder, installed={k:sha(RUNTIME[n]) for k,n in b.INSTALLED.items()}))
        manifest['features']['ota_transport_sha256']=sha(b'sheng-ota-transport/v1\0'+struct.pack('<QQ',64,40)+
                prefix[:16]+bytes(8)+prefix[24:]+b'D'*40)
        if bad == 'installed':
            manifest['features']['installed']['audio'] = 'a'*64
        elif bad == 'schema':
            manifest['schema'] = 1
        elif bad == 'boolean':
            manifest['features']['encoder'] = 0
        elif bad == 'page':
            manifest['cpu_page_bytes'] = 4096
        raw = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode('ascii')
        sidecar = ((sha(data) if bad != 'checksum' else '0'*64) + '  ' + b.NAME + '\n').encode()
        members = {b.NAME: data, b.MANIFEST: raw, b.NAME + '.sha256': sidecar}
        if bad == 'extra':
            members['other'] = b'fixture'
        if bad == 'missing':
            members.pop(b.MANIFEST)
        clear = archive(members)
        opaque = (b'opaque-fixture-only\n' + hashlib.sha256(clear).digest()).ljust(len(clear) + 80, b'x')
        self.clear[sha(opaque)] = clear
        source = self.root / f'cipher-{sequence}'
        source.write_bytes(opaque)
        args = SimpleNamespace(kernel=source, apps=None, identity=self.identity, age=self.age,
                               transport_sha256=manifest['features']['ota_transport_sha256'],
                               fingerprint=self.pin, image_sha256=sha(data), revision=revision,
                               days=1, sequence=sequence, out=self.root / f'public-{sequence}')
        return args, raw, packed

    def publish(self, sequence=3, *, floor=FLOOR):
        args, raw, packed = self.inputs(sequence, floor=floor)
        with redirect_stdout(io.StringIO()) as output:
            doc = publisher.assemble(args, self.owner)
        self.assertEqual(output.getvalue(), '')
        self.assertEqual({p.name for p in args.out.iterdir()}, {'release.json', channel.KERNEL})
        envelope = (args.out/'release.json').read_bytes()
        self.assertEqual(channel.authenticate(envelope, self.key), doc)
        entry = doc['files'][channel.KERNEL]
        self.assertEqual(entry['manifest_sha256'], sha(raw))
        self.assertEqual(entry['image_sha256'], args.image_sha256)
        self.assertEqual(entry['image_bytes'], 2*B)
        ticket = channel.binary(entry['ticket'], 256)
        self.assertEqual(journal.verify_payload(packed, self.key, ticket)['floor'], floor)
        self.assertNotIn(sha(SEED).encode(), envelope)
        self.assertNotIn(os.fsencode(self.root), envelope)
        self.assertEqual((args.out/channel.KERNEL).read_bytes(), args.kernel.read_bytes())
        return args.out, doc, raw, packed


class Packages(Release):
    def test_publisher_refuses_other_bootstrap_before_signing(self):
        args,_,_=self.inputs()
        args.transport_sha256='af'*32
        with patch.object(publisher,'sign',side_effect=AssertionError('signing refused')), \
                self.assertRaisesRegex(ValueError,'fixed firmware'):
            publisher.assemble(args,self.owner)
        self.assertFalse(args.out.exists())

    def test_only_arm_image_size_is_ignored(self):
        digest=self.boot.ota_transport_sha256
        p=b'P'*64
        d=b'D'*40
        for i in range(len(p)):
            other=p[:i]+b'X'+p[i+1:]
            self.assertEqual(digest(p,d)==digest(other,d),16<=i<24)
        self.assertNotEqual(digest(p,d),digest(p,d[:-1]+b'X'))
        self.assertNotEqual(digest(p,d),digest(p+b'D',d))
        for tiny in ((p[:63],d),(p,d[:39])):
            with self.assertRaises(ValueError):digest(*tiny)

    def test_scratch_volume_restored_on_success_failure_and_interruption(self):
        args, _, _ = self.inputs()
        original = self.root/'previous-temp'
        original.mkdir()
        def verify():
            return ota_package.candidate(args.kernel, self.identity, self.age, self.key,
                                         args.revision, args.image_sha256, directory=self.root)
        free = SimpleNamespace(free=ota_package.SPACE_REQUIRED + 1)
        with patch.object(tempfile, 'tempdir', str(original)), \
                patch.object(ota_package.shutil, 'disk_usage', return_value=free):
            for fault in (OSError, KeyboardInterrupt):
                with self.subTest(fault=fault), patch.object(self.recovery, 'stage', side_effect=fault), \
                        self.assertRaises(fault):
                    verify()
                self.assertEqual(tempfile.tempdir, str(original))
                self.assertFalse(list(self.root.glob('.candidate-*')))
            self.assertEqual(verify().revision, args.revision)
            self.assertEqual(tempfile.tempdir, str(original))
            self.assertFalse(list(original.iterdir()))

    def test_verified_bundle_survives_publication_and_import(self):
        directory, doc, raw, packed = self.publish()
        entry = doc['files'][channel.KERNEL]
        result = ota_package.candidate(directory/channel.KERNEL, self.identity, self.age, self.key,
                                       doc['revision'], entry['image_sha256'], directory=self.root, expected=entry)
        self.assertEqual((result.packed, result.manifest, result.seed_id, result.floor), (packed, raw, DISK[16:], FLOOR))
        self.assertEqual(len(self.issued), 2)

    def test_publisher_refuses_nonstandard_or_damaged_package(self):
        for problem in ('schema', 'boolean', 'page', 'owner', 'duplicate-floor', 'encoder', 'seed',
                        'radio', 'installed', 'checksum', 'extra', 'missing', 'framing'):
            with self.subTest(problem=problem):
                args, _, _ = self.inputs(bad=problem)
                with self.assertRaises(ValueError):
                    publisher.assemble(args, self.owner)
                self.assertFalse(args.out.exists())
        for field, value in (('image_sha256', 'f'*64), ('revision', 'e'*40), ('fingerprint', 'b'*64)):
            args, _, _ = self.inputs()
            setattr(args, field, value)
            with self.assertRaises(ValueError):
                publisher.assemble(args, self.owner)
            self.assertFalse(args.out.exists())

    def test_decrypted_input_must_match_manifest_ticket_and_floor(self):
        directory, doc, _, packed = self.publish()
        entry = doc['files'][channel.KERNEL]
        for field, value in (('manifest_sha256', 'e'*64), ('image_bytes', 3*B), ('sha256', 'd'*64)):
            with self.assertRaises(ValueError):
                ota_package.candidate(directory/channel.KERNEL, self.identity, self.age, self.key,
                                      doc['revision'], entry['image_sha256'], directory=self.root,
                                      expected={**entry, field:value})
        for content, floor in ((packed, FLOOR-1), (packed[:-1]+b'!', FLOOR)):
            msg = channel.ticket_message(self.key, 3, doc['revision'], len(content), hashlib.sha512(content).digest(), floor)
            other = channel.text64(msg + self.owner.sign(msg))
            with self.assertRaises(ValueError):
                ota_package.candidate(directory/channel.KERNEL, self.identity, self.age, self.key,
                                      doc['revision'], entry['image_sha256'], directory=self.root,
                                      expected=dict(entry, ticket=other))


@unittest.skipUnless(os.name == 'posix', 'Requires real owner permissions, flock and directory fsync')
class RoundTrip(Release):
    def setUp(self):
        super().setUp()
        self.home = self.root/'home'
        self.home.mkdir(mode=0o700)
        self.pair = list(journal.initial(DISK, self.key, FLOOR))
        self.banks, self.actions, self.requests = {}, [], []
        self.mode, self.count, self.revision = 0, 2, BASE
        self.break_download = False
        self.file_fault = False
        self.enterContext(patch.object(ota_state, 'real_home', return_value=self.home))
        self.enterContext(patch.object(updater, 'real_home', return_value=self.home))
        self.enterContext(patch.object(apps, '_owner', return_value=os.geteuid()))
        self.enterContext(patch.object(kernel, 'os', SimpleNamespace(
            path=os.path, stat=lambda _: SimpleNamespace(st_uid=501), getuid=lambda: 501)))
        for module in (kernel, updater):
            self.enterContext(patch.object(module, 'tablet'))
        self.enterContext(patch.object(kernel, 'line', side_effect=self.system_command))
        self.enterContext(patch.object(kernel, 'privileged', side_effect=self.control))
        self.enterContext(patch.object(transport, '_tls', return_value=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
        self.enterContext(patch.object(transport.time, 'sleep'))
        self.enterContext(patch.object(http.client.HTTPSConnection, 'connect', autospec=True, side_effect=self.connect))
        self.client = updater.Client()
        self.client.state.enroll(self.key, self.pin, URL, (HOST,), FLOOR+1)
        self.activate_fixed_boot()

    def activate_fixed_boot(self):
        args, raw, _ = self.inputs(sequence=FLOOR, revision=BASE)
        snapshot, observed, manifest = [self.root/name for name in ('flags', 'desktop', 'bootstrap')]
        manifest.write_bytes(raw)
        fields = dict(zip(slots.fastboot.NAMES, ('sheng', 'no', 'yes', 'a', 'yes', 'no', '0', 'no', 'no', '7')))
        fields.update(dict(zip(slots.EXTRA, ('synthetic-board', 2, 'yes', slots.BOOT_BYTES, slots.BOOT_BYTES))))
        snapshot.write_bytes(''.join(f'{key}: {value}\n' for key, value in fields.items()).encode())
        evidence = SimpleNamespace(snapshot=snapshot, desktop=observed, manifest=manifest, fixed_slot='a',
                                   confirmed_desktop_and_data=True, observed_build=channel.PROFILE+'/'+BASE,
                                   expected_sha256=args.image_sha256, expected_commit=BASE, original_archive=None,
                                   out=observed, confirm='fixed-cold-boot-a', persistent_data_survived_reboot=True)
        with redirect_stdout(io.StringIO()):
            slots.desktop_observation(evidence)
        activate.activate(evidence)
        self.assertFalse(self.requests or self.actions)

    def connect(self, connection):
        self.assertEqual((connection.host, connection.port), (HOST, 443))
        self.assertTrue(connection._context.check_hostname)
        wire = HTTP['MemorySocket'](b'', self.requests)

        def send(request):
            self.requests.append(request)
            method, target, version = request.split(b'\r\n', 1)[0].split()
            self.assertEqual((method, version), (b'GET', b'HTTP/1.1'))
            name = target.decode('ascii').removeprefix('/test/')
            self.assertIn(name, ('release.json', *channel.LIMITS))
            for private in (b'Authorization:', b'Cookie:', b'synthetic-board', self.pin.encode(), sha(SEED).encode()):
                self.assertNotIn(private, request)
            data = (self.feed/name).read_bytes()
            if name == channel.KERNEL and self.break_download:
                self.break_download = False
                wire.response = HTTP['reply'](data[:257], 200, f'Content-Length: {len(data)}')
            elif b'Range:' in request:
                self.assertIn(b'Range: bytes=257-\r\n', request)
                wire.response = HTTP['reply'](data[257:], 206, f'Content-Length: {len(data)-257}',
                                              f'Content-Range: bytes 257-{len(data)-1}/{len(data)}')
            else:
                wire.response = HTTP['full'](data)

        wire.sendall = send
        connection.sock = wire

    def system_command(self, *args):
        if args[0] == '/usr/bin/pgrep':
            return '501'
        if args[0] == '/usr/sbin/sysctl':
            return {'ota_boot': f'sheng-ota-boot/v1/{self.pin} mode={self.mode} generation={self.count} floor={FLOOR}',
                    'sheng_build': channel.PROFILE+'/'+self.revision, 'sheng_variant': 'sheng-features/v1/encoder=0',
                    'data_store': 'version=1 state=2 fault=0'}[args[2].removeprefix('kern.unixnu_')]
        self.assertEqual(args[:2], ('/bin/bash', str(ROOT/'scripts/maintenance-verify.sh')))
        record = channel.decode(Path(args[2]).read_bytes())
        self.assertEqual(record['kernel_commit'], self.revision)
        result = []
        for label, field in (('wireless','supplicant'), ('wireless_job','launchd'), ('wireless_config','config'),
                             ('audio','audio'), ('metal','metal')):
            valid = sha(RUNTIME[self.boot.INSTALLED[field]]) == record['features']['installed'][field]
            valid = valid and not (self.file_fault and field == 'audio')
            result.append(label + ('=match' if valid else '=mismatch'))
        return '\n'.join(result)

    def latest(self):
        return journal.select(self.pair, DISK, self.key)[1]

    def save(self, record):
        self.pair[(record.count-1) % 2] = journal.pack(record, DISK, self.key)
        self.assertEqual(self.latest(), record)

    def control(self, action, payload=None):
        """Replace only the external helper. Consume the real 320-byte request."""
        record = self.latest()
        if action == 'status':
            self.assertIsNone(payload)
            return (f'version=1 sequence={record.count} ceiling={record.high} bank={record.good} '
                    f'pending={record.pending} previous={record.previous} attempts={record.attempts} '
                    f'matched={int(record.count == self.count)}')
        self.assertEqual(struct.unpack_from('<8sIIQ20s20s', payload),
                         (b'SHOTACT1', kernel.ACTIONS[action], self.mode, self.count,
                          bytes.fromhex(self.revision), bytes(20)))
        self.actions.append(action)
        if action == 'stage':
            ticket, candidate = payload[64:320], payload[320:]
            info = journal.verify_payload(candidate, self.key, ticket)
            self.assertEqual(info['floor'], FLOOR)
            self.assertNotEqual(info['revision'], self.revision)
            updated = journal.offer(record, self.key, ticket)
            self.assertNotEqual(updated.pending, record.good)
            self.banks[updated.pending] = candidate
        else:
            self.assertEqual(payload[64:], bytes(256))
            if action == 'confirm':
                updated = journal.confirm(record, self.key, bank=self.mode-1, count=self.count,
                                          revision=self.revision, desktop=True, persistent=True,
                                          verified=not self.file_fault)
            else:
                self.assertEqual(action, 'rollback')
                target = record.good if record.pending != journal.NONE else record.previous
                if target != journal.NONE:
                    journal.verify_payload(self.banks[target], self.key, record.tickets[target])
                updated = journal.rollback(record)
        self.save(updated)
        return ''

    def boot_once(self):
        current = self.latest()

        def available(bank):
            try:
                return journal.verify_payload(self.banks[bank], self.key, current.tickets[bank])['floor'] == FLOOR
            except (ValueError, KeyError):
                return False
        selected, record = journal.choose(current, available)
        if current != record:
            self.save(record)
        self.count = record.count
        self.mode = 0 if selected == journal.NONE else selected + (1 if selected == record.pending else 3)
        self.revision = BASE if selected == journal.NONE else channel.read_ticket(self.key, record.tickets[selected])['revision']
        return selected

    def obtain(self, sequence=3, *, floor=FLOOR):
        self.feed, doc, raw, packed = self.publish(sequence, floor=floor)
        preview = self.client.check()
        self.assertTrue(preview['kernel'])
        self.assertEqual(preview['sequence'], sequence)
        self.assertEqual(self.client.download_kernel(sequence)['state'], 'downloaded')
        cache = self.client.state.cache(sequence)
        self.assertEqual((cache/channel.KERNEL).read_bytes(), (self.feed/channel.KERNEL).read_bytes())
        self.assertEqual(channel.authenticate((cache/'release.json').read_bytes(), self.key), doc)
        self.assertFalse((cache/'verified-boot.json').exists())
        return cache, raw, packed

    def action(self, name, sequence=3):
        args = dict(age=self.age, identity=self.identity) if name == 'stage' else {}
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            result = kernel.operate(self.client, name, sequence, f'{name}-{sequence}', **args)
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')
        if name != 'reconcile':
            self.assertIs(result['automatic_reboot'], False)
        return result['state']

    def install(self, sequence, bank):
        cache, raw, packed = self.obtain(sequence)
        requests = len(self.requests)
        self.assertEqual(self.action('stage', sequence), 'staged')
        self.assertEqual((cache/'verified-boot.json').read_bytes(), raw)
        self.assertEqual(self.banks[bank], packed)
        with self.assertRaises(ValueError):
            self.action('confirm', sequence)
        self.assertEqual(self.boot_once(), bank)
        self.assertEqual(self.latest().attempts, 1)
        self.assertEqual(self.action('confirm', sequence), 'confirmed')
        self.assertEqual(self.boot_once(), bank)
        self.assertEqual(self.mode, bank+3)
        self.assertEqual(len(self.requests), requests)

    def test_signed_candidate_with_different_fixed_layer_cannot_stage(self):
        args,_,_=self.inputs(bad='other-shim')
        publisher.assemble(args,self.owner)
        self.feed=args.out
        self.assertTrue(self.client.check()['kernel'])
        self.client.download_kernel(3)
        with self.assertRaisesRegex(ValueError,'different fixed'):
            self.action('stage')
        self.assertFalse(self.actions or self.banks)
        self.assertFalse((self.client.state.directory/'transaction.json').exists())

    def test_two_generations_and_rollback(self):
        self.break_download = True
        self.install(3, 0)
        self.assertTrue(any(b'Range: bytes=257-' in request for request in self.requests))
        self.install(4, 1)
        self.assertEqual(self.action('rollback', 4), 'rolled-back')
        self.assertEqual(self.boot_once(), 0)
        self.assertEqual(self.revision, f'{3:040x}')
        self.assertEqual(self.latest().high, 4)
        self.assertEqual(self.client.status()['confirmed_kernel']['sequence'], 3)
        self.assertEqual(self.actions, ['stage', 'confirm', 'stage', 'confirm', 'rollback'])
        self.assertEqual(len(self.issued), 4)
        self.assertFalse(self.client.check()['kernel'])
        self.feed = self.root/'public-3'
        with self.assertRaises(ValueError):
            self.client.check()

    def test_unhealthy_trial_exhausts_and_returns_to_embedded(self):
        self.obtain()
        self.action('stage')
        self.file_fault = True
        for _ in range(2):
            self.assertEqual(self.boot_once(), 0)
            with self.assertRaises(ValueError):
                self.action('confirm')
        self.assertEqual(self.boot_once(), journal.NONE)
        self.assertEqual(self.action('reconcile'), 'rolled-back')
        self.assertEqual(self.actions, ['stage'])
        self.assertEqual(self.latest().high, 3)

    def test_expired_download_cannot_stage(self):
        cache, _, _ = self.obtain()
        expiry = channel.decode((cache/'release.json').read_bytes())['release']['expires']
        with patch.object(channel.time, 'time', return_value=expiry), self.assertRaises(ValueError):
            self.action('stage')
        self.assertEqual(len(self.issued), 1)
        self.assertFalse(self.actions or self.banks)
        self.assertFalse((self.client.state.directory/'transaction.json').exists())

    def test_in_progress_trial_can_finish_offline_after_catalogue_expiry(self):
        cache, _, _ = self.obtain()
        expiry = channel.decode((cache/'release.json').read_bytes())['release']['expires']
        self.action('stage')
        self.assertEqual(self.boot_once(), 0)
        requests = len(self.requests)
        with patch.object(channel.time, 'time', return_value=expiry + 1):
            self.assertEqual(self.action('confirm'), 'confirmed')
            self.assertEqual(self.boot_once(), 0)
            self.assertEqual(self.action('rollback'), 'rolled-back')
            self.assertEqual(self.boot_once(), journal.NONE)
        self.assertEqual(len(self.requests), requests)

    def test_confirmed_corruption_reconciles_to_last_good_or_embedded(self):
        self.install(3, 0)
        self.install(4, 1)
        self.banks[1] = self.banks[1][:-1]
        self.assertEqual(self.boot_once(), 0)
        self.action('reconcile')
        self.assertEqual(self.client.status()['confirmed_kernel']['sequence'], 3)
        self.banks[0] = self.banks[0][:-1]
        self.assertEqual(self.boot_once(), journal.NONE)
        self.action('reconcile')
        self.assertIsNone(self.client.status()['confirmed_kernel'])
        self.assertEqual(self.latest().high, 4)
        self.assertEqual(self.actions, ['stage', 'confirm', 'stage', 'confirm'])

    def test_combined_feed_keeps_desktop_and_kernel_actions_separate(self):
        desktop = runpy.run_path(str(ROOT/'scripts/check-sheng-ota-apps.py'))
        args, _, _ = self.inputs(3)
        args.apps = self.root/'desktop-inputs'
        args.apps.mkdir()
        for name, blob in desktop['packages'](desktop['contents'](args.revision)).items():
            (args.apps/name).write_bytes(blob)
        with patch.object(publisher, 'sys', SimpleNamespace(platform='darwin')), \
                patch.object(apps, '_command') as verify:
            publisher.assemble(args, self.owner)
        self.assertEqual(verify.call_count, 5)
        self.feed = args.out
        preview = self.client.check()
        self.assertTrue(preview['apps'] and preview['kernel'])
        with patch.object(apps, '_command') as command:
            self.client.install_apps(3)
        self.assertTrue(any(c.args[0] == '/usr/bin/codesign' for c in command.call_args_list))
        self.assertFalse((self.client.state.cache(3)/channel.KERNEL).exists())
        self.assertFalse(self.client.check()['apps'])
        self.client.download_kernel(3)
        self.assertFalse(self.actions)
        self.action('stage')
        self.action('rollback')
        self.assertEqual(self.boot_once(), journal.NONE)
        summary = self.client.status()
        self.assertEqual(summary['apps']['sequence'], 3)
        self.assertEqual(summary['kernel']['state'], 'rolled-back')
        self.assertEqual(self.actions, ['stage', 'rollback'])

    def test_wrong_decrypted_member_or_floor_never_reaches_control(self):
        cache, _, _ = self.obtain()
        replacement, _, _ = self.inputs(4)
        self.clear[sha((cache/channel.KERNEL).read_bytes())] = self.clear[sha(replacement.kernel.read_bytes())]
        with self.assertRaises(ValueError):
            self.action('stage')
        self.obtain(5, floor=1)
        with self.assertRaises(ValueError):
            self.action('stage', 5)
        self.assertFalse(self.actions or self.banks)
        self.assertEqual(self.latest(), journal.Record(2, FLOOR))
        self.assertFalse((self.client.state.directory/'transaction.json').exists())

    def test_modified_release_download_and_cache(self):
        self.feed, doc, _, _ = self.publish()
        record = self.feed/'release.json'
        original = record.read_bytes()
        record.write_bytes(channel.envelope(doc, Ed25519PrivateKey.generate()))
        with self.assertRaises(ValueError):
            self.client.check()
        record.write_bytes(original)
        self.client.check()
        target = self.feed/channel.KERNEL
        data = target.read_bytes()
        target.write_bytes(data[:-1]+b'?')
        with self.assertRaises(transport.TransportError):
            self.client.download_kernel(3)
        target.write_bytes(data)
        self.client.check()
        self.client.download_kernel(3)
        (self.client.state.cache(3)/channel.KERNEL).write_bytes(data[:-1]+b'?')
        with self.assertRaises(ValueError):
            self.action('stage')
        self.assertFalse(self.actions or self.banks)
        self.assertEqual(len(self.issued), 1)

    def test_torn_candidate_is_never_confirmed(self):
        self.obtain()
        self.action('stage')
        self.banks[0] = self.banks[0][:-1]
        self.assertEqual(self.boot_once(), journal.NONE)
        self.assertEqual(self.action('reconcile'), 'rolled-back')
        with self.assertRaises(ValueError):
            self.action('confirm')
        self.assertEqual(self.actions, ['stage'])


if __name__ == '__main__':
    unittest.main()
