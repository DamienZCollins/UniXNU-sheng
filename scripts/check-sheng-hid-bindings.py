#!/usr/bin/env python3
"""Check all IOHIDFamily references against a local 26C5035r fileset, without extraction or a device."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ABI = ROOT/'scripts/hid-event-service-26C5035r.json'
COLLECTION = 'd1003b5143ffd88439b4d45b6017f587171cfe6855660bed05370a2ea5db9fe9'


def check_inputs(collection, images, pins):
    # Checks address-backed contents in the packaged kernel, even when the
    # source generator succeeded with an empty firmware placeholder.
    expected = {
        '_native_touch_firmware': 'novatek/novatek_nt36532_n81a_fw_csot.bin',
        '_native_keyboard_firmware': 'nanosic/MCU_Upgrade.bin',
    }
    fields = {key+suffix: set() for key in expected for suffix in ('','_size')}
    for image in images:
        for address, names in image.symbols().items():
            for name in names:
                if name in fields:
                    fields[name].add(address)
    if any(len(addresses)!=1 for addresses in fields.values()):
        raise ValueError('Missing or ambiguous board input firmware')
    for key, name in expected.items():
        raw = collection.read(next(iter(fields[key+'_size'])),4)
        count = int.from_bytes(raw,'little')
        if len(raw)!=4 or not 0<count<=4*1024*1024:
            raise ValueError('Invalid input firmware size')
        data = collection.read(next(iter(fields[key])),count)
        if len(data)!=count or hashlib.sha256(data).hexdigest()!=pins[name]:
            raise ValueError('Input firmware does not match proprietary-files.txt')


def check(kernel, core, *, board=False):
    fixture = json.loads(ABI.read_bytes())
    if fixture['kernelcache_sha256'] != COLLECTION or len(fixture['slots']) != 326 or len(fixture['bindings']) != 18:
        raise ValueError('Changed IOHIDFamily ABI, review required')
    path = core/'kits/XnuPrelink/kc_image.py'
    spec = importlib.util.spec_from_file_location('pinned_kc_image', path)
    kc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kc)
    collection = kc.Image(kernel)
    offset = collection.entries['com.apple.iokit.IOHIDFamily'][1]
    exports = kc.Image(kernel, offset).symbols()
    slide = int(fixture['collection_slide'], 16)
    for name, expected in fixture['bindings'].items():
        if name not in exports.get(int(expected,16) + slide, ()):
            raise ValueError(f'IOHIDFamily export mismatch for {name}')
    print('PASS 18 IOHIDFamily bindings, including 4 pen event methods')
    if board:
        parts = [collection] + [kc.Image(kernel,entry[1]) for key,entry in collection.entries.items()
                                if key=='com.apple.kernel' or 'unixnu' in key.lower()]
        pins = dict(line.lstrip('-').split('|',1) for line in
                    (ROOT/'proprietary-files.txt').read_text().splitlines() if line and line[0]!='#' and '|' in line)
        check_inputs(collection,parts,pins)
        print('PASS embedded touch and keyboard firmware match both board pins')


def historical(path, core):
    """Read the immutable reference for ABI and board firmware checks."""
    spec = importlib.util.spec_from_file_location('boot', ROOT/'scripts/maintenance-boot.py')
    boot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boot)
    if not path.is_file() or path.is_symlink() or path.stat().st_size > boot.MAX:
        raise ValueError('Expected the locally saved original 8 GB archive')
    with path.open('rb') as src:
        if hashlib.file_digest(src,'sha256').hexdigest() != boot.OLD_ARCHIVE:
            raise ValueError('Unexpected reference archive')
        src.seek(0)
        with zipfile.ZipFile(src) as archive:
            image = archive.read(boot.NAME)
    if boot.digest(image) != boot.OLD_IMAGE:
        raise ValueError('Unexpected boot image')
    raw = boot.unpack(image)[-1]
    def inspect(fs):
        check(fs.readbytes(boot.KERNEL), core, board=True)
        boot.check_board_addon(fs.readbytes(boot.KERNEL+'.gpuaddon'))
    boot.visit_payload(raw, inspect)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core', type=Path, default=ROOT.parent/'UniXNU')
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--reference-archive', type=Path)
    choice.add_argument('--fileset', type=Path)
    args = parser.parse_args()
    try:
        if args.fileset:
            check(args.fileset.read_bytes(), args.core)
        else:
            historical(args.reference_archive, args.core)
    except (ValueError, OSError, KeyError, ImportError, zipfile.BadZipFile) as exc:
        sys.exit(f'HID collection verification failed ({type(exc).__name__})')
