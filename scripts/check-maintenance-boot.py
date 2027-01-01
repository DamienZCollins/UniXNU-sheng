#!/usr/bin/env python3
"""Offline checks for the 8 GB maintenance profile. No real firmware, seed, or network."""
import copy
import importlib.util
import json
import os
import plistlib
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

spec = importlib.util.spec_from_file_location('maintenance', Path(__file__).with_name('maintenance-boot.py'))
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)

REVISION = 'ab' * 20
SEED = b'test seed'
SERVICE = struct.pack('<8I', 0xfeedfacf, 0x0100000c, 0, 2, 0, 0, 0, 0) + b'fixture'
BOARD_FW = {'prefix': 'firmware/board', 'files': {
    name: {'bytes': len(name), 'sha256': boot.digest(name.encode())}
    for name in ('fpcsheng.mbn', 'keymint.mbn')}}
ADDON = [('firmware/board/' + n, n.encode()) for n in BOARD_FW['files']] + [
    ('fingerprint/sheng-biometricd', SERVICE), ('libexec/biometrickitd', SERVICE),
    ('test/share/manual-session', b'1\n')]
BUNDLE = struct.pack('<8I', 0xfeedfacf, 0x0100000c, 0, 8, 0, 0, 0, 0)
RUNTIME = [
    (boot.WIFI, SERVICE + b'wireless'),
    (boot.WIFI_CONF, b'# Networks arrive from the native Wi-Fi control channel.\nap_scan=1\n'),
    (boot.WIFI_JOB, plistlib.dumps(dict(Label='org.unixnu.wifi.supplicant',
        ProgramArguments=['/private/var/ngpu/bin/unixnu-wpa_supplicant', '-Dsheng', '-ien0',
                          '-c/private/var/ngpu/etc/wifi/wpa_supplicant.conf', '-q'],
        StandardOutPath='/dev/null', StandardErrorPath='/dev/null',
        RunAtLoad=True, KeepAlive=True, ThrottleInterval=3, UserName='root', Umask=0o77, ProcessType='Interactive'))),
    (boot.AUDIO, BUNDLE + b'ShengAudioMicrophone\0'),
    (boot.METAL, BUNDLE + b'NativeAdrenoMetal\0'),
]


def addon(members):
    body = bytearray()
    for name, raw in members:
        key = name.encode() + b'\0'
        packed = zlib.compress(raw)
        body += struct.pack('<IIQQ', len(key), 0o755, len(raw), len(packed))
        for block in (key, packed):
            body += block + bytes(-len(block) % 8)
    return struct.pack('<8sIIQ', b'NGPUADD2', len(members), 0, len(body) + 24) + body


def menu():
    return ('''version = 1
[boot]
timeout = 1
default = "xnu"
[kits]
autoload = false
[[entry]]
id = "xnu"
title = "Boot"
type = "xnu"
path = "Payloads/kernel.macho"
initrd = "Payloads/scratch-data.img"
args = "%s"
[[entry]]
id = "reset"
title = "Restart"
type = "action"
action = "reset"
[[entry]]
id = "shutdown"
title = "Power off"
type = "action"
action = "shutdown"
''' % boot.profile()).encode()


class Checks(unittest.TestCase):
    def test_embedded_board_inputs(self):
        import runpy
        inputs = runpy.run_path(str(Path(__file__).with_name('check-sheng-hid-bindings.py')))['check_inputs']
        pins = {'novatek/novatek_nt36532_n81a_fw_csot.bin':boot.digest(b'touch'),
                'nanosic/MCU_Upgrade.bin':boot.digest(b'keyboard')}
        class Fake:
            def __init__(self):
                self.table = {0:['_native_touch_firmware'],32:['_native_keyboard_firmware'],
                              64:['_native_touch_firmware_size'],68:['_native_keyboard_firmware_size']}
                self.values = {0:b'touch',32:b'keyboard',64:struct.pack('<I',5),68:struct.pack('<I',8)}
            def symbols(self):
                return self.table
            def read(self,address,count):
                return self.values[address][:count]
        fake=Fake()
        inputs(fake,[fake],pins)
        for field in (0,32,64,68):
            for failure in ('missing','duplicate','damaged'):
                candidate=Fake()
                if failure=='missing':
                    del candidate.table[field]
                elif failure=='duplicate':
                    candidate.table[128]=candidate.table[field]
                else:
                    candidate.values[field]=bytes(4)
                with self.subTest(field=field,failure=failure), self.assertRaises(ValueError):
                    inputs(candidate,[candidate],pins)
        name='firmware/ath12k/WCN7850/hw2.0/amss.bin'
        radio={name:{'bytes':5, 'sha256':boot.digest(b'radio')}}
        boot.check_addon(addon(ADDON+[(name,b'radio')]),BOARD_FW,wireless=radio)
        for extra in ([],[(name,b'wrong')],[(name+'.other',b'radio')]):
            with self.assertRaises(ValueError):
                boot.check_addon(addon(ADDON+extra),BOARD_FW,wireless=radio)

    def test_runtime_and_variant(self):
        blobs = dict.fromkeys(boot.FILES, b'x')
        blobs[boot.CONFIG], blobs[boot.DATA] = menu(), SEED
        blobs[boot.KERNEL] = (b'\xcf\xfa\xed\xfe' + b'sheng/26C5035r/8gb/16k/' + REVISION.encode() +
                              b'\0sheng-features/v1/encoder=0\0')
        def read(members):
            blobs[boot.KERNEL + '.gpuaddon'] = addon(ADDON + members)
            fs = SimpleNamespace(walk=SimpleNamespace(files=blobs.keys), readbytes=blobs.__getitem__)
            details = {}
            with patch.object(boot, 'SEED_SHA', boot.digest(SEED)), patch('json.loads', return_value=BOARD_FW):
                boot.inspect_files(fs, details)
            return details
        details = read(RUNTIME)
        self.assertIs(details['encoder'], False)
        self.assertEqual(details['runtime'], {p: boot.digest(blob) for p, blob in RUNTIME})
        display = dict(qcom_iris_encoder_enabled=False, page_size=16384, sheng_dpu9_frontend=True, sheng_wifi_owner='c'*40,
                       sheng_pen_hid=True, sheng_uvc=True, sheng_usb_restore=True)
        wifi = dict(built=True, target='macos27', sheng_open_join=True, cdhash='c'*40, daemons_prefix='Library/LaunchDaemons',
                    sheng_external_eap_adapter=True, external_eap_default=False,
                    files={p.replace('Library/LaunchDaemons/', 'daemons/'):boot.digest(b) for p,b in RUNTIME[:3]})
        boot.check_features(details, display, wifi, '0')
        for name in ('sheng_external_eap_adapter','external_eap_default','cdhash','built','sheng_open_join'):
            missing = wifi.copy()
            del missing[name]
            with self.subTest(missing=name), self.assertRaises(ValueError):
                boot.check_features(details,display,missing,'0')
        for name, value in [('built', 1),('target','ios27'),('sheng_open_join', False),('cdhash','e'*40),
                            ('external_eap_default',True),('sheng_external_eap_adapter',False),
                            ('files', dict.fromkeys(wifi['files'],'0'*64))]:
            with self.subTest(wifi=name), self.assertRaises(ValueError):
                boot.check_features(details, display, {**wifi, name:value}, '0')
        for name, value in [('qcom_iris_encoder_enabled',True),('page_size',4096),('sheng_dpu9_frontend',False),
                            ('sheng_pen_hid',False),('sheng_uvc',False),('sheng_usb_restore',0)]:
            with self.subTest(display=name), self.assertRaises(ValueError):
                boot.check_features(details, {**display, name:value}, wifi, '0')
        for i, (name, data) in enumerate(RUNTIME):
            with self.subTest(omitted=name), self.assertRaises(ValueError):
                read(RUNTIME[:i] + RUNTIME[i+1:])
            bad = data.replace(b'-ien0',b'-ien1') if name==boot.WIFI_JOB else b'old contents'
            with self.subTest(changed=name), self.assertRaises(ValueError):
                read(RUNTIME[:i] + [(name,bad)] + RUNTIME[i+1:])
        blobs[boot.KERNEL] = blobs[boot.KERNEL].replace(b'encoder=0',b'encoder=1')
        boot.check_features(read(RUNTIME), dict(display,qcom_iris_encoder_enabled=True), wifi, '1')
        with self.assertRaises(ValueError):
            boot.check_features(read(RUNTIME), display, wifi, '0')
        blobs[boot.KERNEL] += b'sheng-features/v1/encoder=0\0'
        with self.assertRaises(ValueError):
            read(RUNTIME)

    def test_menu(self):
        valid = menu()
        boot.verify_menu(valid)
        for before, after in [
            (b'kernel.macho', b'absent.macho'), (b'initrd = "Payloads/scratch-data.img"', b''),
            (b'action = "reset"', b''), (b'action = "shutdown"', b'action = "reset"'),
            (b'[[entry]]', b'[[driver]]\npath="other"\n[[entry]]'), (b'type = "xnu"', b'type = "action"'),
            (b'aks-keybag=1', b'aks-keybag=0'), (b'default = "xnu"', b'default = "install"'),
            (b'autoload = false', b'autoload = 0'), (b'version = 1', b'version = true'),
            (b'timeout = 1', b'timeout = 0'), (b'title = "Power off"', b'title = "Initialize"'),
        ]:
            with self.subTest(field=before), self.assertRaises(ValueError):
                boot.verify_menu(valid.replace(before, after, 1))
        with self.assertRaises(ValueError):
            boot.verify_menu(valid + b'confirm_args = ["data-reset=1"]\n')

    def test_firmware_service_and_private_files(self):
        boot.check_addon(addon(ADDON), BOARD_FW)
        bad = [ADDON[:i] + ADDON[i+1:] for i in range(len(ADDON))]
        bad += [ADDON + [(path, b'private')] for path in
                ('firmware/join.txt', 'test/agent.sh', 'Library/LaunchDaemons/org.unixnu.test.daemon.plist')]
        bad += [ADDON + [ADDON[1]]]
        for i, value in [(0, b'corrupt'), (1, b'keymint.bad'), (2, b'bad'),
                         (3, SERVICE + b'other'), (4, b'0\n')]:
            bad.append(ADDON[:i] + [(ADDON[i][0], value)] + ADDON[i+1:])
        for i, files in enumerate(bad):
            with self.subTest(case=i), self.assertRaises(ValueError):
                boot.check_addon(addon(files), BOARD_FW)
        good = addon(ADDON)
        with self.assertRaises(ValueError):
            boot.check_addon(good.replace(zlib.compress(SERVICE), bytes(len(zlib.compress(SERVICE))), 1), BOARD_FW)

    def test_exact_files_and_revision(self):
        blobs = dict.fromkeys(boot.FILES, b'x')
        blobs[boot.CONFIG], blobs[boot.DATA] = menu(), SEED
        blobs[boot.KERNEL] = b'\xcf\xfa\xed\xfe' + b'sheng/26C5035r/8gb/16k/' + REVISION.encode() + b'\0'
        def read(files):
            fs = SimpleNamespace(walk=SimpleNamespace(files=files.keys), readbytes=files.__getitem__)
            return boot.inspect_files(fs)
        with patch.object(boot, 'SEED_SHA', boot.digest(SEED)), patch.object(boot, 'check_addon'):
            self.assertEqual(read(blobs)[3], REVISION)
            for name, value in [(boot.KERNEL + '.adt', b''), (boot.DATA, b'changed'),
                                (boot.KERNEL, blobs[boot.KERNEL].replace(b'/8gb/', b'/12gb/')),
                                (boot.KERNEL, blobs[boot.KERNEL] + blobs[boot.KERNEL].replace(b'ab', b'cd'))]:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    read({**blobs, name: value})
            blobs['/unexpected'] = blobs.pop(boot.KERNEL + '.vroot')
            with self.assertRaises(ValueError):
                read(blobs)

    def test_source_reports(self):
        image, shim, dtb, volume = b'image', b'shimfirmware', b'dtb', b'fat'
        hashes = {name: boot.digest(name.encode()) for name in boot.FILES}
        report = dict(image_sha256=boot.digest(image), image_bytes=len(image), header_version=4,
                      dtb_sha256=boot.digest(dtb), shim_bytes=4, fd_sha256=boot.digest(shim[4:]),
                      selected_fd_sha256=boot.digest(shim[4:]))
        fs = dict(kernel_args=boot.profile(), payload_sha256=boot.digest(volume),
                  kernel_sha256='pre-probe', payload_kernel_sha256=hashes[boot.KERNEL],
                  adt_sha256=hashes[boot.KERNEL + '.adt'], gpu_addon_sha256=hashes[boot.KERNEL + '.gpuaddon'],
                  trust_cache_sha256=hashes[boot.KERNEL + '.trustcache'], data_ramdisk_sha256=hashes[boot.DATA])
        build = dict(device='sheng', os_profile=boot.PROFILE, configuration='sheng_macos_defconfig',
                     outputs={'boot.img': {'sha256': report['image_sha256']},
                              'payload.img': {'sha256': fs['payload_sha256']}}, kernel_command_line=boot.profile())
        params = dict(FD_SIZE='0x8', DEVICE_MODEL='sheng', SHENG_RAM_GB='8')
        inputs = (report, fs, build, params, image, shim, dtb, volume, hashes)
        boot.check_reports(*inputs)
        for ix, key in [(0, 'dtb_sha256'), (0, 'fd_sha256'), (1, 'payload_kernel_sha256'),
                        (1, 'data_ramdisk_sha256'), (1, 'payload_sha256'), (2, 'configuration'),
                        (2, 'os_profile'), (2, 'kernel_command_line'), (3, 'DEVICE_MODEL'), (3, 'SHENG_RAM_GB')]:
            altered = copy.deepcopy(inputs)
            altered[ix][key] = '12'
            with self.subTest(field=key), self.assertRaises(ValueError):
                boot.check_reports(*altered)

    def test_ambiguous_build_record(self):
        config, image = menu(), bytes(8192)
        hashes = {name: boot.digest(name.encode()) for name in boot.FILES}
        details = dict(encoder=False, runtime={name: boot.digest(data) for name, data in RUNTIME})

        def inspect(_, result):
            result.update(details)
            return config, SEED, hashes, REVISION

        with tempfile.TemporaryDirectory() as td, patch.object(boot, 'unpack', return_value=(None,)), \
                patch.object(boot, 'inspect', side_effect=inspect), patch('builtins.print'):
            path = Path(td) / boot.NAME
            path.write_bytes(image)
            sha = boot.digest(image)
            path.with_suffix('.img.sha256').write_text(f'{sha}  {boot.NAME}\n')
            sidecar = path.with_name(boot.MANIFEST)
            good = json.dumps(boot.record(image, config, hashes, REVISION, details))
            sidecar.write_text(good)
            boot.verify(path, REVISION, sha)
            for key, bad in [('ram_gb', '{"ram_gb": 12,' + good[1:]),
                             ('escaped', r'{"ram_g\u0062": 8,' + good[1:]),
                             ('encoder', good.replace('"encoder": false', '"encoder": true, "encoder": false')),
                             ('metal', good.replace('"metal":', '"metal": "stale", "metal":'))]:
                # A last-key-wins decoder would see the correct commit and all the expected hashes.
                self.assertEqual(json.loads(bad), json.loads(good))
                sidecar.write_text(bad)
                with self.subTest(field=key), self.assertRaisesRegex(ValueError, 'Duplicate'):
                    boot.verify(path, REVISION, sha)

    def test_record_and_trusted_inputs(self):
        config, image, hashes = menu(), bytes(8192), {boot.KERNEL: 'fixture'}
        with tempfile.TemporaryDirectory() as td, patch.object(boot, 'unpack', return_value=(None,)), \
                patch.object(boot, 'inspect', return_value=(config, SEED, hashes, REVISION)):
            path = Path(td) / boot.NAME
            path.write_bytes(image)
            path.with_suffix('.img.sha256').write_text(f'{boot.digest(image)}  {boot.NAME}\n')
            sidecar = path.with_name(boot.MANIFEST)
            with self.assertRaises(ValueError):
                boot.verify(path)
            original = boot.record(image, config, hashes, REVISION)
            sidecar.write_text(json.dumps(original))
            with patch('builtins.print'):
                boot.verify(path, REVISION, boot.digest(image))
            with self.assertRaises(ValueError):
                boot.verify(path, boot.OLD_COMMIT)
            with self.assertRaises(ValueError):
                boot.verify(path, expected_sha256='0' * 64)
            for key in ('files', 'menu_sha256', 'kernel_commit', 'ram_gb', 'cpu_page_bytes'):
                sidecar.write_text(json.dumps({**original, key: 'unexpected'}))
                with self.subTest(field=key), self.assertRaises(ValueError):
                    boot.verify(path)
            with self.assertRaises(ValueError):
                boot.fetch_seed(path)
            with patch.dict(os.environ, {'SHENG_SEED_URL': 'https://example.invalid/unused'}):
                with self.assertRaisesRegex(ValueError, 'local archive'):
                    boot.fetch_seed(None)


if __name__ == '__main__':
    unittest.main()
