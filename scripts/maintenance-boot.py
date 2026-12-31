#!/usr/bin/env python3
"""Inspect sheng v4 images and publish only the 8 GiB maintenance boot and SHA256."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import tomllib
import urllib.parse
import urllib.request
import zipfile
import zlib

from pyfatfs.PyFatFS import PyFatFS
from uefi_firmware import efi_compressor as efi

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'macos-27.3-26C5035r'
CONFIG = '/EFI/UniXNU/unixnu.toml'
DATA = '/EFI/UniXNU/Payloads/scratch-data.img'
NAME = 'boot-8gb.img'
MAX = 202375168
PAGE = 4096
MAGIC = b'UNXNFAT1'
CHUNK = 1024**2
# Verified against the preserved-seed SHA in the successful 2a3fb9c package log.
SEED_SHA = '0b4cc9de6e5b1ee8f59766ca73981833f1ba4cbdd539b9d82b1b7f8e9e085a39'
OLD_IMAGE = 'bfd8d17792f126b6f83b4eee968c2bbcb006bec2a166b3054040b28821e802b1'
ARGS_SHA = 'aabcc4cc4df27a3ed8121e576f9480867b18b09f68de3277b968bba5deefc3b4'
FORK = 'DamienZCollins/UniXNU-sheng'
BRANCH = 'sheng-8g-v112-aks-defaults-20261231'


def require(test, message):
    if not test:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def profile():
    board = tomllib.loads((ROOT / 'board.toml').read_text(encoding='utf-8'))
    line = ' '.join(board['os_overrides'][PROFILE]['payload']['kernel_args'])
    require(digest(line.encode()) == ARGS_SHA, 'Unreviewed boot arguments. Stop and review the profile.')
    return line


def unpack(image):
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
    require(stream.eof and dtb.startswith(b'\xd0\x0d\xfe\xed'), 'Invalid gzip or missing DTB')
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
    require(len(packed) == end + (-end % PAGE) and not any(packed[end:]), 'Bad payload padding')
    return image[:PAGE], arm[:pos], dtb, entries, raw


def inspect(raw):
    with tempfile.TemporaryDirectory() as tmp:
        volume = Path(tmp) / 'payload.fat'
        volume.write_bytes(raw)
        with PyFatFS(str(volume), read_only=True) as fs:
            config, seed = fs.readbytes(CONFIG), fs.readbytes(DATA)
            require(digest(seed) == SEED_SHA, 'Installation seed mismatch')
            hashes = {p: digest(fs.readbytes(p)) for p in fs.walk.files() if p != CONFIG}
            require(len(hashes) == 7 and DATA in hashes, 'Unexpected payload file set')
    return config, seed, hashes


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
    require(menu['boot']['default'] == 'xnu' and
            [e['id'] for e in menu['entry']] == ['xnu', 'reset', 'shutdown'] and
            menu['entry'][0]['args'] == profile() and menu['entry'][0]['title'] == 'Boot' and
            not any(word in config.lower() for word in
                    (b'initialize', b'data-reset', b'passcode-reset', b'confirm_args')),
            'Unsafe maintenance menu')


def repack(image, old):
    header, shim, dtb, entries, raw = unpack(image)
    config, _, hashes = inspect(raw)
    new = maintenance_menu(config, old)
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
    config2, _, hashes2 = inspect(raw2)
    require(config2 == new and hashes == hashes2, 'Non-menu payload changed')
    verify_menu(config2)
    return result


def read_original_url(url):
    # An optional operator-supplied, expiring URL can recover an expired
    # artifact. Never forward GitHub credentials, print the URL or follow redirects.
    class Direct(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    try:
        parsed = urllib.parse.urlsplit(url)
        require(parsed.scheme == 'https' and parsed.hostname and parsed.username is None,
                'Expected direct HTTPS')
        with urllib.request.build_opener(Direct).open(url, timeout=90) as response:
            data = response.read(21844145)
    except (OSError, ValueError):
        raise SystemExit('Original seed URL unavailable. Use a private direct HTTPS link.') from None
    require(digest(data) == SEED_SHA, 'Original seed digest mismatch')
    return data


def fetch_seed():
    # Accept only our own previous successful jobs on this branch, or the
    # individually pinned archive whose seed was verified by the original CI.
    require(os.environ.get('GITHUB_REPOSITORY') == FORK, 'Must run in the owning fork')
    url = os.environ.pop('SHENG_SEED_URL', '').strip()
    if url:
        return read_original_url(url)

    def api(path):
        return subprocess.check_output(['gh', 'api', f'repos/{FORK}/actions/{path}'])
    artifacts = json.loads(api('artifacts?name=sheng-8gb-boot&per_page=100'))['artifacts']
    for item in artifacts:
        run = item['workflow_run']
        if item['expired'] or not run or run['head_branch'] != BRANCH:
            continue
        job = json.loads(api(f"runs/{run['id']}"))
        if (job['conclusion'] == 'success' and job['event'] == 'workflow_dispatch'
                and job['path'] == '.github/workflows/package.yml'
                and run['head_repository_id'] == run['repository_id']):
            artifact_id, expected = item['id'], item['digest']
            break
    else:
        artifact_id = 18227243785
        expected = 'sha256:500f339b09e7312bfaaba7907e84e6d89305e94e9a008efa8d02e6dd56cf1f36'
    print(f'Restoring the original installation from boot artifact {artifact_id}', flush=True)
    blob = api(f'artifacts/{artifact_id}/zip')
    require('sha256:' + digest(blob) == expected, 'GitHub artifact digest mismatch')
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        require(z.getinfo(NAME).file_size <= MAX, 'Unexpected boot length')
        image = z.read(NAME)
    if artifact_id == 18227243785:
        require(digest(image) == OLD_IMAGE, 'Unexpected original image')
    return inspect(unpack(image)[-1])[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['restore', 'check-seed', 'verify', 'repack', 'publish'])
    parser.add_argument('path', type=Path)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    profile()
    if args.action == 'restore':
        data = fetch_seed()
        with args.path.open('xb') as dest:
            dest.write(data)
        return
    if args.action == 'check-seed':
        require(digest(args.path.read_bytes()) == SEED_SHA, 'Missing or incorrect installation seed')
        print('Original seed verified')
        return
    require(PAGE < args.path.stat().st_size <= MAX, 'Unexpected boot image size')
    image = args.path.read_bytes()
    if args.action == 'verify':
        expected = f'{digest(image)}  {NAME}'
        require(args.path.name == NAME and args.path.with_suffix('.img.sha256').read_text().strip() == expected,
                'SHA256 sidecar mismatch')
        config, _, _ = inspect(unpack(image)[-1])
        verify_menu(config)
        print(expected, len(image), 'bytes. Menu, v4, 7 other files and original seed verified.')
        return
    old = args.action == 'repack'
    if old:
        require(digest(image) == OLD_IMAGE, 'Only the exact 2a3fb9c CI image may be used for baseline repack')
    else:
        require(args.path.name == NAME and args.path.parent.name == 'boot', 'Expected 8 GiB build path')
        report = json.loads(args.path.with_name('boot.json').read_text())
        require(report['image_sha256'] == digest(image) and report['image_bytes'] == len(image),
                'Build manifest mismatch')
    require(args.out and not args.out.exists(), 'Select a new output directory')
    result = repack(image, old)
    args.out.mkdir(parents=True)
    (args.out / NAME).write_bytes(result)
    line = f'{digest(result)}  {NAME}\n'
    (args.out / (NAME + '.sha256')).write_bytes(line.encode('ascii'))
    print(line.strip(), len(result), 'bytes. Verified, no hardware run.')


if __name__ == '__main__':
    main()
