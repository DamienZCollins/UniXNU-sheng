#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Synthetic activation evidence, no boot image, raw Data seed, device or privileged command."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools/sheng-ota'))
import activate
import channel
import kernel_update as kernel
import ota_state
import transport

FIXTURE = runpy.run_path(str(REPO/'scripts/check-sheng-slots.py'))
slots = FIXTURE['slots']
KEY = bytes(range(32))
PIN = channel.fingerprint(KEY)
REV = FIXTURE['COMMIT']
IMAGE = slots.digest(FIXTURE['IMAGE'])
SYSTEM = dict(key=PIN, mode=0, count=2, revision=REV, floor=10)
LEDGER = 'version=1 sequence=2 ceiling=10 bank=3 pending=3 previous=3 attempts=0 matched=1'


class Activation(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = ota_state.State(self.home)
        self.path = self.state.directory / activate.NAME
        self.enterContext(patch.object(ota_state, 'real_home', return_value=self.home))
        if os.name == 'posix':
            self.state.enroll(KEY, PIN, None, (), 11)
        else:
            # The Windows host runs the same evidence parser with simulated
            # POSIX ownership. WSL also tests real permissions and atomic links.
            self.state.directory.mkdir()
            self.enterContext(patch.object(ota_state, 'folder', side_effect=lambda path, **kw: path))
            self.enterContext(patch.object(ota_state, 'locked', side_effect=lambda path: nullcontext()))
            self.enterContext(patch.object(ota_state, 'private_read', side_effect=lambda p, *a: p.read_bytes()))
            self.enterContext(patch.object(activate, 'stat', SimpleNamespace(S_IMODE=lambda m: 0o600)))

            def store(path, data, replace=False):
                with path.open('wb' if replace else 'xb') as f:
                    f.write(data)
            self.enterContext(patch.object(ota_state, 'save', side_effect=store))
            self.state.enroll(KEY, PIN, None, (), 11)

        self.enterContext(patch.object(kernel, 'tablet'))
        self.enterContext(patch.object(kernel, 'os', SimpleNamespace(
            stat=self.console, getuid=lambda: 501, path=os.path)))
        self.readings = {'ota_boot': f'sheng-ota-boot/v1/{PIN} mode=0 generation=2 floor=10',
                         'sheng_build': channel.PROFILE + '/' + REV,
                         'sheng_variant': 'sheng-features/v1/encoder=0',
                         'data_store': 'version=1 state=2 fault=0'}
        self.enterContext(patch.object(kernel, 'read', side_effect=self.readings.__getitem__))
        self.line = self.enterContext(patch.object(kernel, 'line', side_effect=self.command))
        self.helper = self.enterContext(patch.object(kernel, 'privileged', return_value=LEDGER))
        self.blocks = []
        for module, name in ((subprocess, 'run'), (subprocess, 'check_output'), (transport, '_get'),
                             (slots, 'getvars'), (slots, 'capture'), (slots.boot, 'verify'), (slots.boot, 'unpack')):
            self.blocks.append(self.enterContext(patch.object(module, name, side_effect=AssertionError('unexpected I/O'))))
        self.snapshot, self.desktop, self.manifest = [self.home/n for n in ('private.txt', 'observed.json', 'record.json')]
        self.build = FIXTURE['source_record'](False)
        self.build['features']['ota_transport_sha256']='ac'*32
        self.manifest.write_bytes(channel.encode(self.build))
        self.snapshot_values = dict(zip(slots.fastboot.NAMES,
            ('sheng', 'no', 'yes', 'a', 'yes', 'no', '0', 'no', 'no', '7')))
        self.snapshot_values.update(dict(zip(slots.EXTRA, (
            FIXTURE['SERIAL'], '2', 'yes', hex(slots.BOOT_BYTES), hex(slots.BOOT_BYTES)))))
        self.make_snapshot()
        self.observe('a')
        self.args = ['--snapshot', str(self.snapshot), '--desktop', str(self.desktop),
                     '--manifest', str(self.manifest), '--expected-commit', REV, '--expected-sha256', IMAGE,
                     '--confirm', 'fixed-cold-boot-a', '--persistent-data-survived-reboot']

    def console(self, path):
        self.assertEqual(path, '/dev/console')
        return SimpleNamespace(st_uid=501)

    def command(self, *args):
        if args[0] == '/usr/bin/pgrep':
            self.assertEqual(args[1:], ('-u', '501', '-x', 'Finder'))
            return '123'
        self.assertEqual(args[:2], ('/bin/bash', str(REPO/'scripts/maintenance-verify.sh')))
        copy = Path(args[2])
        self.assertTrue(copy.is_relative_to(self.state.directory))
        self.assertEqual(copy.read_bytes(), self.manifest.read_bytes())
        return '\n'.join(f'{k}=match' for k in ('wireless', 'wireless_job', 'wireless_config', 'audio', 'metal'))

    def observe(self, slot):
        args = SimpleNamespace(snapshot=self.snapshot, fixed_slot=slot, confirmed_desktop_and_data=True,
                               expected_sha256=IMAGE, manifest=self.manifest, original_archive=None,
                               observed_build=self.readings['sheng_build'], out=self.desktop)
        with redirect_stdout(io.StringIO()):
            slots.desktop_observation(args)

    def make_snapshot(self, **changes):
        table = {**self.snapshot_values, **changes}
        self.snapshot.write_bytes(''.join(f'{key}: {value}\n' for key, value in table.items()).encode())

    def invoke(self, args=None, *, success=False):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = activate.main(self.args if args is None else args)
        text = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(code, 0 if success else 2, text)
        for value in (FIXTURE['SERIAL'], FIXTURE['TAG'], str(self.home), slots.boot.SEED_SHA, REV, IMAGE, PIN):
            self.assertNotIn(value, text)
        for blocked in self.blocks:
            blocked.assert_not_called()
        for call in self.helper.call_args_list:
            self.assertEqual(call.args, ('status',))
        self.assertFalse(list(self.state.directory.glob('.activate-*')))

    def test_activate_once_and_validate_later_boot(self):
        original = self.state.index.read_bytes()
        self.invoke(success=True)
        self.helper.assert_called_once_with('status')
        self.assertEqual(self.state.index.read_bytes(), original)
        first = self.path.read_bytes()
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        for private in (FIXTURE['SERIAL'], FIXTURE['TAG'], str(self.home), slots.boot.SEED_SHA):
            self.assertNotIn(private.encode('ascii'), first)
        for system in (SYSTEM, dict(SYSTEM, count=7), *(
                dict(SYSTEM, mode=mode, count=8, revision='ab'*20) for mode in (1, 2, 3, 4))):
            self.assertEqual(activate.require_bound(self.state, system),'ac'*32)
        self.invoke()
        self.assertEqual(first, self.path.read_bytes())
        self.helper.assert_called_once()

    def test_successful_b_slot_requires_its_own_confirmation(self):
        self.make_snapshot(**{'current-slot':'b', 'slot-successful:a':'no', 'slot-successful:b':'yes'})
        self.desktop.unlink()
        self.observe('b')
        self.invoke()
        self.invoke([*self.args[:-2], 'fixed-cold-boot-b', self.args[-1]], success=True)
        self.assertEqual(channel.decode(self.path.read_bytes())['binding']['slot'], 'b')

    def test_missing_approval_is_redacted(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit):
            activate.main(self.args[:-1])
        self.assertNotIn(str(self.home), stderr.getvalue())
        self.assertFalse(self.path.exists())
        self.helper.assert_not_called()

    def test_snapshot_requires_15_bound_success_fields(self):
        for changes in ({'serialno':'AnotherDevice'}, {'slot-successful:a':'no'},
                        {'slot-unbootable:a':'yes'}, {'is-userspace':'yes'}, {'unlocked':'no'},
                        {'product':'other'}, {'slot-count':'3'}, {'partition-size:boot_b':'4096'}):
            self.make_snapshot(**changes)
            self.invoke()
        self.make_snapshot()
        raw = self.snapshot.read_bytes()
        for bad in (raw.rsplit(b'\n', 2)[0], raw + b'product: sheng\n', raw + b'extra field\n',
                    raw.replace(b'has-slot:boot: yes', b'has-slot:boot: no')):
            self.snapshot.write_bytes(bad)
            self.invoke()
        self.helper.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_prior_or_temporary_observation_rejected(self):
        observed = channel.decode(self.desktop.read_bytes())
        for change in ({'source':'temporary'}, {'slot':'b'}, {'desktop':1}, {'persistent_data':False},
                       {'image_sha256':'a'*64}, {'sheng_build':'legacy-2a3fb9c'}, {'device_tag':'b'*64},
                       {'extra':True}):
            self.desktop.write_bytes(channel.encode({**observed, **change}))
            self.invoke()
        self.assertFalse(self.path.exists())
        self.helper.assert_not_called()

    def test_exact_maintenance_manifest_and_pinned_seed(self):
        for digest in ('0'*64,'X'*64, True,None):
            build=channel.decode(channel.encode(self.build))
            if digest is None:
                del build['features']['ota_transport_sha256']
            else:
                build['features']['ota_transport_sha256']=digest
            self.manifest.write_bytes(channel.encode(build))
            self.invoke()
        for edit in ({'features':dict(self.build['features'], encoder=True)},
                     {'files':{**self.build['files'], slots.boot.DATA:'b'*64}},
                     {'kernel_commit':'c'*40}, {'schema':1}, {'ram_gb':12}, {'profile':'other'},
                     {'image_sha256':slots.boot.RC1_IMAGE}, {'kind':'reference-repack'}):
            self.manifest.write_bytes(channel.encode({**self.build, **edit}))
            self.invoke()
        self.manifest.write_bytes(channel.encode(self.build))
        self.invoke([*self.args, '--expected-commit', 'b'*40])
        self.invoke([*self.args, '--expected-sha256', 'c'*64])
        self.assertFalse(self.path.exists())
        self.helper.assert_not_called()

    def test_running_kernel_files_and_data_are_required(self):
        for name, value in (('ota_boot', self.readings['ota_boot'].replace(PIN, '1'*64)),
                            ('ota_boot', self.readings['ota_boot'].replace('mode=0', 'mode=1')),
                            ('ota_boot', self.readings['ota_boot'].replace('generation=2', 'generation=3')),
                            ('data_store', 'version=1 state=2 fault=1'),
                            ('data_store', 'version=1 state=1 fault=0'),
                            ('sheng_build', channel.PROFILE + '/' + 'b'*40),
                            ('sheng_variant', 'sheng-features/v1/encoder=1')):
            with patch.dict(self.readings, {name:value}):
                self.invoke()
        self.line.side_effect = lambda *args: '12' if args[0] == '/usr/bin/pgrep' else 'wireless=mismatch'
        self.invoke()
        self.assertFalse(self.path.exists())
        self.helper.assert_not_called()

    def test_genesis_ledger_and_race(self):
        for field in ('sequence=3', 'ceiling=9', 'bank=0', 'matched=0', 'pending=1', 'attempts=1'):
            self.helper.return_value = ' '.join(
                field if item.split('=')[0] == field.split('=')[0] else item for item in LEDGER.split())
            self.invoke()
        self.helper.return_value = LEDGER
        with patch.object(kernel, 'device', side_effect=[SYSTEM, dict(SYSTEM, count=3)]):
            self.invoke()
        (self.state.directory/'transaction.json').write_bytes(b'{}')
        self.invoke()
        self.assertFalse(self.path.exists())

    def test_bank_owner_floor_and_counter(self):
        with self.assertRaises(ValueError):
            activate.require_bound(self.state, SYSTEM)
        self.invoke(success=True)
        for change in ({'count':1}, {'count':True}, {'count':2**63}, {'mode':5}, {'mode':True},
                       {'mode':1}, {'revision':'b'*40}, {'floor':11}, {'key':'b'*64}):
            with self.assertRaises(ValueError):
                activate.require_bound(self.state, {**SYSTEM, **change})
        owner = self.state.read()
        owner['pin']['key'] = channel.text64(b'X' * 32)
        self.state.write(owner)
        with self.assertRaises(ValueError):
            activate.require_bound(self.state, SYSTEM)

    def test_real_kernel_entry_checks_binding_before_mutations(self):
        client = SimpleNamespace(state=self.state)
        with patch.object(kernel, 'locked', ota_state.locked):
            self.assertEqual(kernel.operate(client, 'inspect')['mode'], 0)
            for action in ('stage', 'confirm', 'rollback'):
                with self.assertRaisesRegex(ValueError, 'bootstrap receipt'):
                    kernel.operate(client, action, 11, f'{action}-11')
            self.invoke(success=True)
            with patch.object(activate, 'require_bound', wraps=activate.require_bound) as binding:
                for action in ('stage', 'confirm', 'rollback'):
                    with self.assertRaisesRegex(ValueError, 'No saved release'):
                        kernel.operate(client, action, 11, f'{action}-11')
                self.assertEqual(binding.call_count, 3)
                binding.assert_called_with(self.state, SYSTEM)
        self.assertFalse((self.state.directory/'transaction.json').exists())

    def test_receipt_damage_and_reencoded_bad_fields(self):
        self.invoke(success=True)
        raw = self.path.read_bytes()
        original = json.loads(raw)['binding']
        for edit in ({'slot':'c'}, {'schema':True}, {'fixed_cold_boot':1}, {'persistent_data':False},
                     {'count':1}, {'evidence_sha256':'0'*64}, {'extra':False}):
            value = {**original, **edit}
            self.path.write_bytes(channel.encode(dict(binding=value, sha256=channel.generation(value))))
            with self.assertRaises(ValueError):
                activate.require_bound(self.state, SYSTEM)
        for bad in (raw.replace(IMAGE.encode(), b'f'*64), raw + b'\n', b'{}', b'{"binding":3,"binding":2}'):
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                activate.require_bound(self.state, SYSTEM)

    @unittest.skipUnless(os.name == 'posix', 'POSIX owner-only files and links')
    def test_private_file_and_links(self):
        self.invoke(success=True)
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            activate.require_bound(self.state, SYSTEM)
        self.path.chmod(0o600)
        other = self.home/'alias'
        other.hardlink_to(self.path)
        with self.assertRaises(ValueError):
            activate.require_bound(self.state, SYSTEM)
        self.path.unlink()
        self.path.symlink_to(other)
        with self.assertRaises(ValueError):
            activate.require_bound(self.state, SYSTEM)
        self.invoke()


if __name__ == '__main__':
    unittest.main()
