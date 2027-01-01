#!/usr/bin/env python3
"""Validate the 8 GiB sheng boot, its checksum and its local build record."""
import argparse
import gzip
import hashlib
import json
import os
import plistlib
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import tomllib
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'macos-27.3-26C5035r'
CONFIG = '/EFI/UniXNU/unixnu.toml'
DATA = '/EFI/UniXNU/Payloads/scratch-data.img'
KERNEL = '/EFI/UniXNU/Payloads/kernel.macho'
FILES = {KERNEL + suffix for suffix in ('', '.adt', '.crypto-hmac.json', '.gpuaddon', '.trustcache', '.vroot')}
FILES.add(DATA)
NAME = 'boot-8gb.img'
MANIFEST = 'boot-8gb.json'
MAX = 202375168
PAGE = 4096
MAGIC = b'UNXNFAT1'
CHUNK = 1024**2
# Verified against the preserved-seed SHA in the successful 2a3fb9c package log.
SEED_SHA = '0b4cc9de6e5b1ee8f59766ca73981833f1ba4cbdd539b9d82b1b7f8e9e085a39'
OLD_IMAGE = 'bfd8d17792f126b6f83b4eee968c2bbcb006bec2a166b3054040b28821e802b1'
# The kernel in the verified reference boot includes the payload-stage probes.
OLD_KERNEL = 'd2dfedec37032cba09a505dc8a53cfaab08c48b1e8705370e22409eab50ab2ae'
OLD_COMMIT = '2a3fb9c965ef56f256a97c9b5736a245a2522fc8'
OLD_ARCHIVE = '500f339b09e7312bfaaba7907e84e6d89305e94e9a008efa8d02e6dd56cf1f36'
RC1_IMAGE = '725414134021542044ad7b21120e2bc619a9bc9e9bae159670886f7dea45feea'
STAMP = re.compile(rb'sheng/26C5035r/8gb/16k/([0-9a-f]{40})\x00')
VARIANT = re.compile(rb'sheng-features/v1/encoder=([01])\x00')
WIFI = 'bin/unixnu-wpa_supplicant'
WIFI_CONF = 'etc/wifi/wpa_supplicant.conf'
WIFI_JOB = 'Library/LaunchDaemons/org.unixnu.wifi.supplicant.plist'
AUDIO = 'Library/Audio/Plug-Ins/HAL/ShengAudio.driver/Contents/MacOS/ShengAudio'
METAL = 'GPUBundles/NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal'
RUNTIME_FILES = {WIFI, WIFI_JOB, WIFI_CONF, AUDIO, METAL}
INSTALLED = {'supplicant': WIFI, 'launchd': WIFI_JOB, 'config': WIFI_CONF, 'audio': AUDIO, 'metal': METAL}
ARGS_SHA = 'aabcc4cc4df27a3ed8121e576f9480867b18b09f68de3277b968bba5deefc3b4'


def require(test, message):
    if not test:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_record(path):
    """Reject duplicate JSON keys at every level before comparing build records."""
    def unique(pairs):
        fields = dict(pairs)
        require(len(fields) == len(pairs), 'Duplicate JSON key in build record')
        return fields

    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def profile():
    board = tomllib.loads((ROOT / 'board.toml').read_text(encoding='utf-8'))
    line = ' '.join(board['os_overrides'][PROFILE]['payload']['kernel_args'])
    require(digest(line.encode()) == ARGS_SHA, 'Unreviewed boot arguments. Stop and review the profile.')
    return line


def unpack(image):
    from uefi_firmware import efi_compressor as efi
    require(PAGE < len(image) <= MAX and image[:8] == b'ANDROID!', 'Not a sheng boot image')
    size, ramdisk, _, header = struct.unpack_from('<4I', image, 8)
    version, = struct.unpack_from('<I', image, 40)
    sig, = struct.unpack_from('<I', image, 1580)
    require((version, ramdisk, header, sig) == (4, 0, 1584, PAGE), 'Unexpected boot v4 layout')
    require(len(image) == PAGE + size + (-size % PAGE) + sig and not any(image[PAGE+size:]),
            'Unexpected padding or nonempty signature. Refusing to modify.')
    stream = zlib.decompressobj(31)
    arm = stream.decompress(image[PAGE:PAGE+size], MAX)
    dtb = stream.unused_data
    require(stream.eof and len(dtb) >= 40 and dtb.startswith(b'\xd0\x0d\xfe\xed')
            and struct.unpack_from('>I', dtb, 4)[0] == len(dtb), 'Invalid gzip or DTB size')
    require(arm[56:60] == b'ARMd' and struct.unpack_from('<Q', arm, 16)[0] == len(arm),
            'Invalid arm64 Image size')
    pos = arm.rindex(MAGIC)
    packed = arm[pos:]
    _, decoded, chunk, count = struct.unpack_from('<8sQII', packed)
    require((decoded, chunk, count) == (256 * CHUNK, CHUNK, 256), 'Wrong sheng payload geometry')
    entries, raw = [], bytearray()
    end = 24 + 8 * count
    for index in range(count):
        start, length = struct.unpack_from('<II', packed, 24 + 8 * index)
        require(start == end and 8 <= length <= 2 * CHUNK and start + length <= len(packed),
                'Bad FAT chunk offset or length')
        encoded = packed[start:start+length]
        require(struct.unpack_from('<II', encoded) == (length - 8, CHUNK), 'Bad EFI chunk')
        block = efi.EfiDecompress(encoded, length)
        require(len(block) == CHUNK, 'Short FAT chunk')
        entries.append(encoded)
        raw.extend(block)
        end = start + length + (-length % 8)
        require(not any(packed[start+length:end]), 'Unexpected data in EFI alignment gap')
    require(len(packed) == end + (-end % PAGE) and not any(packed[end:]), 'Bad payload padding')
    return image[:PAGE], arm[:pos], dtb, entries, raw


def check_board_addon(addon):
    radio = read_record(ROOT / 'firmware/wcn7850/manifest.json')['files']
    require(set(radio) == {'amss.bin', 'm3.bin', 'board-2.bin', 'board.bin'}, 'Incomplete Wi-Fi firmware manifest')
    header = (ROOT / 'package/WifiFirmware.h').read_text(encoding='utf-8')
    prefix = re.findall(r'^#define SHENG_WIFI_FIRMWARE_PREFIX "([^"]+)"$', header, re.M)
    require(prefix == ['firmware/ath12k/WCN7850/hw2.0'], 'Unexpected WCN7850 directory')
    check_addon(addon, read_record(ROOT / 'firmware/fingerprint/manifest.json'),
                wireless={prefix[0] + '/' + k:v for k,v in radio.items()})
    print('PASS four Wi-Fi firmware files in the packaged runtime')


def check_addon(addon, manifest, runtime=None, *, wireless=None):
    """Check the installed service copies, stock firmware and release-only inputs."""
    wanted = {manifest['prefix'] + '/' + name: spec for name, spec in manifest['files'].items()}
    if wireless:
        wanted.update(wireless)
    services = {'fingerprint/sheng-biometricd', 'libexec/biometrickitd'}
    manual = 'test/share/manual-session'  # Also present on a normal desktop without test agents.
    service_hashes = set()
    require(len(addon) >= 24 and addon[:8] == b'NGPUADD2' and
            struct.unpack_from('<Q', addon, 16)[0] == len(addon), 'Invalid addon')
    offset, seen = 24, set()
    for _ in range(struct.unpack_from('<I', addon, 8)[0]):
        require(offset + 24 <= len(addon), 'Truncated addon header')
        length, mode, size, packed = struct.unpack_from('<IIQQ', addon, offset)
        offset += 24
        name = addon[offset:offset+length]
        require(1 < length <= 160 and len(name) == length and name.endswith(b'\0')
                and b'\0' not in name[:-1], 'Invalid addon name')
        name = name[:-1].decode()
        require(name not in seen and not any(part in ('', '.', '..') for part in name.split('/')),
                'Duplicate or unsafe addon member')
        leaf = name.rsplit('/', 1)[-1].lower()
        require(leaf != 'join.txt' and (name == manual or not name.lower().startswith('test/')) and
                not leaf.startswith('org.unixnu.test.'), 'Private network or test input in release addon')
        seen.add(name)
        offset += length + (-length % 8)
        require(offset + packed <= len(addon), 'Truncated addon data')
        if name in wanted or name in services or name == manual or (runtime is not None and name in RUNTIME_FILES):
            require(0 < size <= (128 if name == METAL else 16) * CHUNK, 'Invalid addon member size')
            stream = zlib.decompressobj()
            try:
                data = stream.decompress(addon[offset:offset+packed], size + 1)
            except zlib.error as exc:
                raise ValueError('Invalid addon member compression') from exc
            require(stream.eof and not stream.unused_data and len(data) == size, 'Invalid addon member')
            if name == manual:
                require(data == b'1\n', 'Unattended test session in release addon')
            elif name in wanted:
                spec = wanted[name]
                require(size == spec['bytes'] and digest(data) in [spec['sha256'], *spec.get('alt_sha256', [])],
                        'Unrecognized peripheral firmware')
            elif name in services:
                require(mode & 0o111 and size >= 32 and data[:8] == b'\xcf\xfa\xed\xfe\x0c\0\0\x01'
                        and struct.unpack_from('<I', data, 12)[0] == 2, 'Expected an executable arm64 service')
                service_hashes.add(digest(data))
            else:
                if name == WIFI_CONF:
                    require(data == b'# Networks arrive from the native Wi-Fi control channel.\nap_scan=1\n',
                            'Unexpected network configuration in the release')
                elif name == WIFI_JOB:
                    job = plistlib.loads(data)
                    require(isinstance(job, dict) and job == {
                        'Label': 'org.unixnu.wifi.supplicant', 'RunAtLoad': True, 'KeepAlive': True,
                        'ProgramArguments': ['/private/var/ngpu/' + WIFI, '-Dsheng', '-ien0',
                                             '-c/private/var/ngpu/' + WIFI_CONF, '-q'],
                        'StandardOutPath': '/dev/null', 'StandardErrorPath': '/dev/null',
                        'ThrottleInterval': 3, 'UserName': 'root', 'Umask': 0o77, 'ProcessType': 'Interactive',
                    } and job['RunAtLoad'] is True and job['KeepAlive'] is True, 'Unexpected wireless service')
                else:
                    require(mode & 0o111 and size >= 32 and data[:8] == b'\xcf\xfa\xed\xfe\x0c\0\0\x01'
                            and struct.unpack_from('<I', data, 12)[0] == (2 if name == WIFI else 8),
                            'Expected an arm64 executable or runtime bundle')
                    if name == AUDIO:
                        require(b'ShengAudioMicrophone\x00' in data, 'Separate microphone endpoint missing')
                runtime[name] = digest(data)
        offset += packed + (-packed % 8)
    require(offset == len(addon) and manual in seen and wanted.keys() <= seen and services <= seen and len(service_hashes) == 1,
            'Missing peripheral firmware or service, or invalid addon length')


def inspect_files(fs, details=None):
    paths = list(fs.walk.files())
    require(len(paths) == len(FILES) + 1 and set(paths) == FILES | {CONFIG}, 'Unexpected payload file set')
    config = fs.readbytes(CONFIG)
    seed = fs.readbytes(DATA)
    require(digest(seed) == SEED_SHA, 'Installation seed mismatch')
    hashes = {DATA: SEED_SHA}
    for path in sorted(FILES - {DATA}):
        blob = fs.readbytes(path)
        require(blob, f'Empty payload file: {path}')
        hashes[path] = digest(blob)
        if path == KERNEL:
            require(blob[:4] == b'\xcf\xfa\xed\xfe', 'Unexpected kernel format')
            if hashes[path] == OLD_KERNEL:
                commit = OLD_COMMIT
            else:
                stamps = set(STAMP.findall(blob))
                require(len(stamps) == 1, 'Missing or conflicting maintenance kernel revision')
                commit = stamps.pop().decode()
                if details is not None:
                    variants = VARIANT.findall(blob)
                    if variants or b'sheng-features/' in blob:
                        require(len(variants) == 1 and blob.count(b'sheng-features/') == 1,
                                'Invalid maintenance feature marker')
                        details['encoder'] = variants[0] == b'1'
                        details['runtime'] = {}
                        if b'sheng-ota-boot/' in blob or b'sheng-ota-floor/' in blob:
                            require(not details['encoder'] and blob.count(b'sheng-ota-boot/') == 1 and
                                    blob.count(b'sheng-ota-floor/') == 1, 'Invalid OTA profile markers')
                            details['ota'] = True
        if path == KERNEL + '.gpuaddon':
            runtime = details.get('runtime') if details is not None else None
            check_addon(blob, read_record(ROOT / 'firmware/fingerprint/manifest.json'), runtime)
            if runtime is not None:
                require(set(runtime) == RUNTIME_FILES, 'Release runtime is incomplete')
    return config, seed, hashes, commit


def visit_payload(raw, callback):
    from pyfatfs.PyFatFS import PyFatFS
    with tempfile.TemporaryDirectory() as tmp:
        volume = Path(tmp) / 'payload.fat'
        volume.write_bytes(raw)
        with PyFatFS(str(volume), read_only=True) as fs:
            return callback(fs)


def inspect(raw, details=None):
    return visit_payload(raw, lambda fs: inspect_files(fs, details))


def maintenance_menu(config, old):
    text = config.decode('utf-8')
    src = tomllib.loads(text)
    require(src['boot']['default'] == 'xnu' and
            [x['id'] for x in src['entry']] == ['xnu', 'install', 'reset', 'shutdown'],
            'Unexpected firmware menu')
    entry = src['entry'][0]
    require((entry['title'], entry['path'], entry['initrd']) ==
            ('Boot', 'Payloads/kernel.macho', 'Payloads/scratch-data.img'), 'Unknown Boot entry')
    line = profile()
    expected = line.replace('aks-sls=3 ', '').replace('aks-keybag=1', 'aks-keybag=0') if old else line
    require(entry['args'] == expected, 'Boot arguments differ from the selected source')
    # Only the pinned historical image predates the restored board profile.
    # Keep the allocation and FAT directory intact. Remove the installation entry.
    parts = text.split('[[entry]]')
    require(len(parts) == 5, 'Unrecognized menu encoding')
    parts[1] = parts[1].replace(expected, line)
    del parts[2]
    result = '[[entry]]'.join(parts).encode().ljust(len(config), b' ')
    require(len(result) == len(config), 'Menu no longer fits')
    verify_menu(result)
    return result


def verify_menu(config):
    menu = tomllib.loads(config.decode('utf-8'))
    # Match the entire emitted schema. Python's True == 1 would otherwise accept TOML type changes.
    expected = {
        'version': 1, 'boot': {'timeout': 1, 'default': 'xnu'}, 'kits': {'autoload': False},
        'entry': [
            {'id': 'xnu', 'title': 'Boot', 'type': 'xnu', 'path': 'Payloads/kernel.macho',
             'initrd': 'Payloads/scratch-data.img', 'args': profile()},
            {'id': 'reset', 'title': 'Restart', 'type': 'action', 'action': 'reset'},
            {'id': 'shutdown', 'title': 'Power off', 'type': 'action', 'action': 'shutdown'},
        ],
    }
    require(menu == expected and type(menu['version']) is int and type(menu['boot']['timeout']) is int
            and menu['kits']['autoload'] is False, 'Unexpected maintenance menu or Boot parameters')


def check_reports(boot, payload, release, defines, image, shim, dtb, raw, hashes):
    """Compare the files in the image with the pinned UniXNU build outputs."""
    image_sha = digest(image)
    require(boot['image_sha256'] == image_sha and boot['image_bytes'] == len(image)
            and boot['header_version'] == 4 and boot['dtb_sha256'] == digest(dtb),
            'Boot report mismatch')
    offset = boot['shim_bytes']
    require(0 < offset < len(shim) and len(shim) - offset == int(defines['FD_SIZE'], 0)
            and digest(shim[offset:]) == boot['selected_fd_sha256'] == boot['fd_sha256']
            and defines['DEVICE_MODEL'] == 'sheng' and defines['SHENG_RAM_GB'] == '8',
            'UEFI source or 8 GB build definition mismatch')
    require(release['device'] == 'sheng' and release['os_profile'] == PROFILE
            and release['configuration'] == 'sheng_macos_defconfig'
            and release['outputs']['boot.img']['sha256'] == image_sha
            and release['kernel_command_line'] == payload['kernel_args'] == profile(),
            'Unexpected device, configuration, image or command line')
    require(release['outputs']['payload.img']['sha256'] == payload['payload_sha256'] == digest(raw),
            'FAT volume does not match the build')
    # Kernel entry probes change the staged copy. Compare the payload-specific digest.
    for key, name in [('payload_kernel', KERNEL), ('adt', KERNEL + '.adt'), ('gpu_addon', KERNEL + '.gpuaddon'),
                      ('trust_cache', KERNEL + '.trustcache'), ('data_ramdisk', DATA)]:
        require(payload[key + '_sha256'] == hashes[name], f'Build input mismatch: {key}')


def check_features(details, display, wifi, requested):
    require(requested in ('0','1') and details.get('encoder') is (requested == '1') and
            display.get('qcom_iris_encoder_enabled') is details['encoder'] and
            display.get('page_size') == 16384 and all(display.get(name) is True for name in
                ('sheng_dpu9_frontend', 'sheng_pen_hid', 'sheng_uvc', 'sheng_usb_restore')),
            'Selected video and display settings do not match the built kernel')
    require(wifi.get('built') is True and wifi.get('target') == 'macos27' and
            re.fullmatch(r'[0-9a-f]{40}', wifi.get('cdhash', '')) and display.get('sheng_wifi_owner') == wifi['cdhash'] and
            wifi.get('sheng_open_join') is True and wifi.get('daemons_prefix') == 'Library/LaunchDaemons' and
            wifi.get('sheng_external_eap_adapter') is True and wifi.get('external_eap_default') is False,
            'Incorrect Wi-Fi runtime profile')
    for name in (WIFI, WIFI_CONF, WIFI_JOB):
        file = name.replace('Library/LaunchDaemons/', 'daemons/')
        require(wifi['files'][file] == details['runtime'][name], 'Wi-Fi runtime differs from its source report')


def ota_transport_sha256(prefix, dtb):
    """Bind the complete fixed shim, FD and device tree, excluding only ImageSize."""
    require(type(prefix) is bytes and len(prefix)>=64 and type(dtb) is bytes and len(dtb)>=40,
            'Missing fixed OTA boot components')
    normalized = prefix[:16] + bytes(8) + prefix[24:]
    return digest(b'sheng-ota-transport/v1\0' + struct.pack('<QQ', len(normalized), len(dtb)) +
                  normalized + dtb)


def verify_ota_profile(kernel, enabled, encoder):
    marker = b'sheng-ota-boot/'
    floor_marker = b'sheng-ota-floor/'
    if not enabled:
        require(marker not in kernel and floor_marker not in kernel,
                'OTA kernel cannot be published as an ordinary maintenance build')
        return
    owner = os.environ.get('SHENG_OTA_OWNER','')
    floor = os.environ.get('SHENG_OTA_FLOOR','')
    require(not encoder and re.fullmatch('[a-f0-9]{64}',owner) and owner != '0'*64 and
            re.fullmatch('0|[1-9][0-9]{0,15}',floor) and int(floor)<2**53-1 and
            kernel.count(marker)==1 and marker+b'v1/'+owner.encode()+b'\0' in kernel and
            kernel.count(floor_marker)==1 and floor_marker+b'v1/'+floor.encode()+b'\0' in kernel,
            'Missing reviewed OTA kernel, incorrect owner or floor, or unexpected encoder variant')


def verify_ota_firmware(fd, loader_pe):
    """Read the actual DXE and boot manager from the selected compressed FV."""
    owner = os.environ.get('SHENG_OTA_OWNER','')
    floor = os.environ.get('SHENG_OTA_FLOOR','')
    require(re.fullmatch('[a-f0-9]{64}',owner) and re.fullmatch('0|[1-9][0-9]{0,15}',floor),
            'Missing OTA firmware identity')
    marker = b'sheng-ota-dxe/v1/' + owner.encode() + b'/' + floor.encode() + b'\0'
    for guid in ('75ca63ad-fbae-4a06-92a0-f937c671251d', '9b665204-a133-47a2-9396-9e2b370a4e25'):
        pe = loader_pe(fd, guid)
        require(pe[:2]==b'MZ' and marker in pe and
                pe.count(b'sheng-ota-dxe/')==pe.count(marker),
                'Missing OTA selector or mixed firmware owner and release floor')


def verify_source(work, image, shim, dtb, raw, hashes, commit, details):
    require(commit != OLD_COMMIT and commit == os.environ.get('SHENG_MAINTENANCE_COMMIT'),
            'Missing or unexpected maintenance build ID')
    require(commit == subprocess.check_output(['git', '-C', ROOT, 'rev-parse', 'HEAD'], text=True).strip(),
            'Device revision changed during the build')
    board = tomllib.loads((ROOT / 'board.toml').read_text(encoding='utf-8'))
    ota_root = os.environ.get('SHENG_OTA_WORK')
    companion = ROOT.parent
    if ota_root:
        companion = Path(ota_root).resolve(strict=True)
        require(work.resolve()==companion/'out/sheng/macos-27.3-26C5035r/sheng_macos' and
                (companion/'owner.sha256').read_text().strip()==os.environ.get('SHENG_OTA_OWNER'),
                'Unexpected OTA provenance')
    fd = companion / 'uefi-sheng' / board['firmware']['fd'].format(target='DEBUG')
    reports = [work / 'boot/boot.json', work / 'payload/payload.json', work / 'package.manifest.json',
               fd.parents[1] / '.unixnu-defines.json']
    boot, payload, release, defines = (read_record(p) for p in reports)
    require(digest(fd.read_bytes()) == boot['fd_sha256'], 'Built firmware differs from its report')
    check_reports(boot, payload, release, defines, image, shim, dtb, raw, hashes)
    if ota_root:
        import sys
        scripts = ROOT.parent / 'UniXNU/scripts'
        sys.path.insert(0, str(scripts))
        from unixnu import boot_template
        require(Path(boot_template.__file__).resolve()==(scripts/'unixnu/boot_template.py').resolve(),
                'Unexpected firmware reader')
        verify_ota_firmware(shim[boot['shim_bytes']:], boot_template.loader_pe)
    display = read_record(work / 'tree/build/native-legacy-display/build-report.json')
    wifi = read_record(work / 'runtime/wifi-service.json')
    check_features(details, display, wifi, os.environ.get('UNIXNU_QCOM_IRIS_ENABLE_ENCODER', '0'))
    metal = work / 'tree/build/native-metal-plugin-macos27' / METAL.removeprefix('GPUBundles/')
    require(digest(metal.read_bytes()) == details['runtime'][METAL], 'NativeMetal plugin differs from its build')
    import runpy
    check = runpy.run_path(str(ROOT / 'scripts/check-sheng-hid-bindings.py'))['check']
    def inspect_board(fs):
        kernel = fs.readbytes(KERNEL)
        verify_ota_profile(kernel, bool(ota_root), details['encoder'])
        check(kernel, ROOT.parent / 'UniXNU', board=True)
        check_board_addon(fs.readbytes(KERNEL + '.gpuaddon'))
    visit_payload(raw, inspect_board)


def repack(image, old, work=None):
    header, shim, dtb, entries, raw = unpack(image)
    details = {}
    config, _, hashes, commit = inspect(raw, details)
    if old:
        require(digest(image) == OLD_IMAGE and commit == OLD_COMMIT, 'Expected the verified reference boot')
    else:
        require(work is not None, 'Source build metadata required')
        verify_source(work, image, shim, dtb, raw, hashes, commit, details)
        if details.get('ota'):
            details['ota_transport_sha256'] = ota_transport_sha256(shim, dtb)
    new = maintenance_menu(config, old)
    result = _replace_menu(header, shim, dtb, entries, raw, config, new, hashes, commit)
    verify_menu(new)
    return result, record(result, new, hashes, commit, details)


def _replace_menu(header, shim, dtb, entries, raw, config, new, hashes, commit):
    """Replace a previously validated menu within its original allocation and compare every decoded byte."""
    from uefi_firmware import efi_compressor as efi
    require(len(config) == len(new), 'Replacement menu must fit exactly')
    require(raw.count(config) == 1, 'Expected one contiguous menu')
    offset = raw.index(config)
    raw[offset:offset+len(config)] = new
    for i in range(offset // CHUNK, (offset + len(new) - 1) // CHUNK + 1):
        block = bytes(raw[i * CHUNK:(i + 1) * CHUNK])
        entries[i] = efi.EfiCompress(block, CHUNK)
    packed = bytearray(struct.pack('<8sQII', MAGIC, len(raw), CHUNK, len(entries)))
    packed.extend(bytes(8 * len(entries)))
    for i, encoded in enumerate(entries):
        struct.pack_into('<II', packed, 24 + 8 * i, len(packed), len(encoded))
        packed.extend(encoded)
        packed.extend(bytes(-len(packed) % 8))
    packed.extend(bytes(-len(packed) % PAGE))
    arm = bytearray(shim) + packed
    struct.pack_into('<Q', arm, 16, len(arm))
    kernel = gzip.compress(arm, compresslevel=9, mtime=0) + dtb
    page = bytearray(header)
    struct.pack_into('<I', page, 8, len(kernel))
    result = bytes(page) + kernel + bytes((-len(kernel) % PAGE) + PAGE)
    del arm, packed, entries, kernel
    h2, s2, t2, _, raw2 = unpack(result)
    require(h2 == page and s2[:16] == shim[:16] and s2[24:] == shim[24:] and
            dtb == t2 and raw == raw2, 'Repacked image failed round trip')
    config2, _, hashes2, commit2 = inspect(raw2)
    require(config2 == new and hashes == hashes2 and commit2 == commit, 'Non-menu payload changed')
    return result


def record(image, config, hashes, commit, details=None):
    meta = dict(schema=1, device='sheng', profile=PROFILE, ram_gb=8, cpu_page_bytes=16384,
                kernel_commit=commit, kind='reference-repack' if commit == OLD_COMMIT else 'source',
                image_bytes=len(image), image_sha256=digest(image), menu_sha256=digest(config),
                files=hashes)
    if details:
        installed = {key: details['runtime'][name] for key, name in INSTALLED.items()}
        meta.update(schema=2, features=dict(encoder=details['encoder'], installed=installed))
        if details.get('ota'):
            transport = details.get('ota_transport_sha256')
            require(isinstance(transport,str) and re.fullmatch('[0-9a-f]{64}',transport)
                    and transport != '0'*64 and not details['encoder'], 'Missing OTA transport digest')
            meta['features']['ota_transport_sha256'] = transport
    return meta


def verify(path, expected_commit=None, expected_sha256=None):
    require(path.name == NAME and PAGE < path.stat().st_size <= MAX, 'Unexpected boot image path or size')
    image = path.read_bytes()
    image_sha = digest(image)
    if expected_sha256 is not None:
        require(image_sha == expected_sha256.lower(), 'Trusted image SHA256 mismatch')
    line = f'{image_sha}  {NAME}'
    require(path.with_suffix('.img.sha256').read_text(encoding='ascii').strip() == line,
            'SHA256 sidecar mismatch')
    details = {}
    decoded = unpack(image)
    config, _, hashes, commit = inspect(decoded[-1], details)
    if details.get('ota'):
        details['ota_transport_sha256'] = ota_transport_sha256(decoded[1], decoded[2])
    verify_menu(config)
    if expected_commit is not None:
        require(commit == expected_commit, 'Unexpected kernel source commit')
    meta = path.with_name(MANIFEST)
    if meta.exists() or image_sha != RC1_IMAGE:
        require(meta.is_file() and meta.stat().st_size <= 16384, 'Build record missing or oversized')
        stored = read_record(meta)
        require(json.dumps(stored, sort_keys=True) == json.dumps(record(image, config, hashes, commit, details), sort_keys=True),
                'Build record mismatch')
    print(f'{line}  kernel_commit={commit}  bytes={len(image)}')
    print('Verified boot structure, menu, named payload files, original seed and fingerprint inputs.')


def fetch_seed(archive):
    # Local restoration only. The stable workflow verifies a separately
    # encrypted transfer and never supplies the old plaintext URL.
    require(archive is not None, 'Select the verified original local archive')
    with archive.open('rb') as source:
        require(hashlib.file_digest(source, 'sha256').hexdigest() == OLD_ARCHIVE,
                'Expected the original 2a3fb9c ZIP')
        source.seek(0)
        with zipfile.ZipFile(source) as z:
            require(z.namelist() == [NAME] and z.getinfo(NAME).file_size <= MAX, 'Wrong boot archive')
            image = z.read(NAME)
    require(digest(image) == OLD_IMAGE, 'Unexpected original image')
    return inspect(unpack(image)[-1])[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['restore', 'check-seed', 'verify', 'repack', 'publish'])
    parser.add_argument('path', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--from-archive', type=Path, help='Recover the original seed from the preserved 2a3fb9c ZIP')
    parser.add_argument('--expected-commit', help='Full source commit required in the packaged kernel')
    parser.add_argument('--expected-sha256', help='Trusted final boot SHA256 from a separate source')
    args = parser.parse_args()
    if args.action != 'verify' and (args.expected_commit is not None or args.expected_sha256 is not None):
        parser.error('Expected image and kernel identifiers only apply to verify')
    if args.action != 'restore' and args.from_archive is not None:
        parser.error('--from-archive only applies to restore')
    profile()
    if args.action == 'restore':
        require(not args.path.resolve().is_relative_to(ROOT), 'Keep the seed outside the checkout')
        data = fetch_seed(args.from_archive)
        with os.fdopen(os.open(args.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as dest:
            dest.write(data)
        return
    if args.action == 'check-seed':
        require(digest(args.path.read_bytes()) == SEED_SHA, 'Missing or incorrect installation seed')
        print('Original seed verified')
        return
    if args.action == 'verify':
        verify(args.path, args.expected_commit, args.expected_sha256)
        return
    require(PAGE < args.path.stat().st_size <= MAX, 'Unexpected boot image size')
    image = args.path.read_bytes()
    old = args.action == 'repack'
    if old:
        require(digest(image) == OLD_IMAGE, 'Only the exact 2a3fb9c CI image may be used for baseline repack')
    else:
        require(args.path.name == NAME and args.path.parent.name == 'boot', 'Expected 8 GiB build path')
    require(args.out and not args.out.exists(), 'Select a new output directory')
    require(not args.out.resolve().is_relative_to(ROOT), 'Keep the boot output outside the checkout')
    result, manifest = repack(image, old, args.path.parent.parent)
    args.out.mkdir(mode=0o700, parents=True)
    line = f'{manifest["image_sha256"]}  {NAME}\n'
    # Publish the image last. Never leave a partial boot file at its final path.
    (args.out / MANIFEST).write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    (args.out / (NAME + '.sha256')).write_bytes(line.encode('ascii'))
    pending = args.out / (NAME + '.partial')
    pending.write_bytes(result)
    pending.rename(args.out / NAME)
    print(line.strip(), len(result), 'bytes. Verified, no hardware run.')


if __name__ == '__main__':
    main()
