#!/usr/bin/env python3
"""Exercise the real EFI decoder, FAT reader and rollback verifier with a non-bootable synthetic payload."""
import gzip
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
from unittest.mock import patch

from pyfatfs.PyFat import PyFat
from pyfatfs.PyFatFS import PyFatFS
from uefi_firmware import efi_compressor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/sheng-recovery'))
import recovery as app

spec = importlib.util.spec_from_file_location('test_boot', Path(__file__).with_name('check-maintenance-boot.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
boot = app.boot


def synthetic_payload(path, *, config=None, catalog=b'', release=False):
    files = {n: b'fixture only' for n in boot.FILES}
    files[boot.KERNEL] = b'\xcf\xfa\xed\xfe' + b'sheng/26C5035r/8gb/16k/' + fixture.REVISION.encode() + b'\0'
    files[boot.KERNEL] += catalog
    files[boot.KERNEL + '.gpuaddon'] = fixture.addon(fixture.ADDON + (fixture.RUNTIME if release else []))
    files[boot.DATA] = fixture.SEED
    path.touch()
    volume = PyFat()
    volume.mkfs(str(path), PyFat.FAT_TYPE_FAT32, size=256 * boot.CHUNK, label='SYNTHETIC', volume_id=1)
    volume.close()
    with PyFatFS(str(path)) as fat:
        fat.makedirs('/EFI/UniXNU/Payloads')
        fat.writebytes(boot.CONFIG, fixture.menu() if config is None else config)
        for name, content in files.items():
            fat.writebytes(name, content)
    return {name: boot.digest(data) for name, data in files.items()}


def synthetic_image(volume):
    table = bytearray(struct.pack('<8sQII', boot.MAGIC, 256 * boot.CHUNK, boot.CHUNK, 256))
    body = bytearray()
    zeros = bytes(boot.CHUNK)
    empty = efi_compressor.EfiCompress(zeros, len(zeros))
    with volume.open('rb') as src:
        for _ in range(256):
            block = src.read(boot.CHUNK)
            packed = empty if block == zeros else efi_compressor.EfiCompress(block, len(block))
            table.extend(struct.pack('<II', 24 + 256 * 8 + len(body), len(packed)))
            body.extend(packed + bytes(-len(packed) % 8))
    payload = table + body
    # Only the lengths and format markers exist. There is no executable kernel or firmware.
    arm = bytearray(64) + payload + bytes(-len(payload) % boot.PAGE)
    arm[56:60] = b'ARMd'
    struct.pack_into('<Q', arm, 16, len(arm))
    blob = gzip.compress(arm, mtime=0) + struct.pack('>II', 0xd00dfeed, 40) + bytes(32)
    page = bytearray(boot.PAGE)
    page[:8] = b'ANDROID!'
    struct.pack_into('<4I', page, 8, len(blob), 0, 0, 1584)
    struct.pack_into('<I', page, 40, 4)
    struct.pack_into('<I', page, 1580, boot.PAGE)
    return bytes(page) + blob + bytes((-len(blob) % boot.PAGE) + boot.PAGE)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fat = root / 'synthetic.fat'
        hashes = synthetic_payload(fat)
        image = synthetic_image(fat)
        manifest = boot.record(image, fixture.menu(), hashes, fixture.REVISION)
        files = {app.IMAGE: image, app.CHECKSUM: f'{boot.digest(image)}  {app.IMAGE}\n'.encode(),
                 app.MANIFEST: json.dumps(manifest).encode()}
        archive = root / 'synthetic.tar'
        with tarfile.open(archive, 'w') as out:
            for name, data in files.items():
                (root / name).write_bytes(data)
                out.add(root / name, arcname=name)
        fw = root / 'firmware/fingerprint'
        fw.mkdir(parents=True)
        (fw / 'manifest.json').write_text(json.dumps(fixture.BOARD_FW))
        (root / 'board.toml').write_bytes((app.ROOT / 'board.toml').read_bytes())
        # Only the board input folder and seed digest point at this test's fake data.
        with patch.object(boot, 'ROOT', root), patch.object(boot, 'SEED_SHA', boot.digest(fixture.SEED)):
            saved, restored = root / 'saved', root / 'restored'
            with patch.object(sys, 'argv', ['recovery.py', 'backup', str(archive), '--expected-sha256',
                                           boot.digest(image), '--expected-commit', fixture.REVISION, '--out', str(saved)]):
                if app.main() != 0:
                    raise RuntimeError('Synthetic backup failed')
            receipt = boot.digest((saved / app.RECEIPT).read_bytes())
            with patch.object(sys, 'argv', ['recovery.py', 'restore', str(saved), '--receipt-sha256', receipt,
                                           '--out', str(restored)]):
                if app.main() != 0:
                    raise RuntimeError('Synthetic restore failed')
            if {file.name: file.read_bytes() for file in restored.iterdir()} != files:
                raise RuntimeError('Restored bytes differ')
            print('PASS synthetic tar, Android v4 fields, 256 EFI chunks, FAT, menu, seven payload files and full restore')


if __name__ == '__main__':
    main()
