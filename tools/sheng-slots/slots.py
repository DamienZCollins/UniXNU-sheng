#!/usr/bin/env python3
"""Audit sheng slots, collect read-only Linux evidence or rehearse a change on a compact GPT backup."""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from linux_capture import capture, device_tag, read_windows
from sheng_gpt import BOOT_BYTES, SECTOR, WINDOW_BYTES, inspect, match, need, recover, stages

ROOT = Path(__file__).resolve().parents[2]


def maintenance_module(name):
    spec = importlib.util.spec_from_file_location('sheng_maintenance_' + name, ROOT / f'scripts/maintenance-{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fastboot = maintenance_module('slots')
boot = maintenance_module('boot')
MAGIC = b'SHNGGPT1'
SIMULATED = b'SHNGSIM1'
PACK_SIZE = SECTOR + WINDOW_BYTES
REFERENCE_BYTES = 71995392
DIGEST = re.compile('[0-9a-f]{64}')
EXTRA = fastboot.EXTRA


def digest(data):
    return hashlib.sha256(data).hexdigest()


def local_path(path):
    if os.name == 'nt':
        need(not str(path).startswith(('\\', '//')) and ':' not in str(path)[len(path.drive):]
             and not path.is_reserved(), 'Local regular files only')
    else:
        need(path.resolve().parts[1:2] not in [('dev',), ('proc',), ('sys',)], 'Local regular files only')


@contextmanager
def regular(path, maximum):
    local_path(path)
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= maximum, 'Invalid file type or length')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags), 'rb') as source:
        info = os.fstat(source.fileno())
        need(os.path.samestat(before, info) and stat.S_ISREG(info.st_mode), 'Input changed while opening')
        yield source
        after = os.fstat(source.fileno())
        need(info.st_size == after.st_size and info.st_mtime_ns == after.st_mtime_ns, 'Input changed while reading')


def read_file(path, maximum):
    with regular(path, maximum) as source:
        data = source.read(maximum + 1)
        need(len(data) <= maximum, 'Oversized input')
        return data


def publish(path, data):
    """Verify and publish a new regular file atomically. Never open an existing output for writing."""
    local_path(path)
    directory = path.parent.resolve(strict=True)
    need(not directory.is_relative_to(ROOT) and not path.is_symlink() and not path.exists(),
         'Select a new output outside the checkout')
    fd, name = tempfile.mkstemp(dir=directory, prefix='.sheng-slot-')
    try:
        with os.fdopen(fd, 'wb') as out:
            need(out.write(data) == len(data), 'Short backup write')
            out.flush()
            os.fsync(out.fileno())
        need(read_file(Path(name), PACK_SIZE) == data, 'Backup readback failed')
        os.link(name, directory / path.name)
        if os.name == 'posix':
            parent = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    finally:
        os.unlink(name)


def unique(pairs):
    pairs = list(pairs)
    result = dict(pairs)
    need(len(result) == len(pairs), 'Duplicate record field')
    return result


def snapshot(path, bound=False):
    lines = read_file(path, 128 * 1024).decode('utf-8-sig').splitlines()
    values, extra = fastboot.parse_snapshot(lines, boot_bytes=BOOT_BYTES)
    fastboot.validate(values)
    if bound:
        need(set(extra) == set(EXTRA), 'Need identity, slot count, boot slot support and both boot sizes')
    if 'serialno' in extra:
        values['device_tag'] = device_tag(extra['serialno'])
    return values


def getvars(serial, *, executable=None):
    """Read exactly the binding fields, then check that the active slot is stable."""
    device_tag(serial)
    rows = []
    for key in (*fastboot.NAMES, *EXTRA, 'current-slot'):
        request = [executable or ('fastboot.exe' if os.name=='nt' else 'fastboot'),'-s',serial,'getvar',key]
        result = subprocess.run(request,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,timeout=10,encoding='utf-8',errors='strict')
        lines = [line.strip().removeprefix('(bootloader)').lstrip() for line in result.stdout.splitlines()]
        need(result.returncode==0, 'Fastboot query failed')
        for line in lines:
            need(not line or fastboot.ROW.fullmatch(line) or
                 re.fullmatch(r'Finished\. Total time: [0-9]+(?:\.[0-9]+)?s',line) or
                 re.fullmatch(r'OKAY(?:\s+\[\s*[0-9]+(?:\.[0-9]+)?s\])?',line),
                 'Ambiguous fastboot response')
        fields = [line for line in lines if fastboot.ROW.fullmatch(line)]
        need(len(fields)==1 and fastboot.ROW.fullmatch(fields[0])[1]==key, 'Unexpected fastboot response')
        rows.append(fields[0])
    last = rows.pop()
    values, extra = fastboot.parse_snapshot(rows,boot_bytes=BOOT_BYTES)
    fastboot.validate(values)
    need(set(extra)==set(EXTRA) and extra['serialno']==serial and
         fastboot.ROW.fullmatch(last)[2]==values['current-slot'], 'Device or active slot changed')
    return ('\n'.join(rows)+'\n').encode('ascii'),values


def desktop_observation(args):
    """Record independent operator evidence. A snapshot alone cannot supply these facts."""
    values=snapshot(args.snapshot,bound=True)
    need(args.fixed_slot==values['current-slot'] and args.confirmed_desktop_and_data,
         'Fixed boot evidence does not match the bootloader selection')
    observation=dict(device_tag=values['device_tag'],slot=args.fixed_slot,source='fixed',
                     desktop=True,persistent_data=True,image_sha256=args.expected_sha256)
    if args.original_archive:
        need(not args.observed_build and args.expected_sha256==boot.OLD_IMAGE,
             'Only the pinned original is supported without a running build tag')
        with regular(args.original_archive, boot.MAX) as f:
            need(hashlib.file_digest(f,'sha256').hexdigest()==boot.OLD_ARCHIVE, 'Wrong original archive')
        observation.update(sheng_build='legacy-2a3fb9c',original_archive_sha256=boot.OLD_ARCHIVE)
    else:
        build=manifest(args.manifest)
        need(build['schema']==2 and not build['features']['encoder'] and
             build['image_sha256']==args.expected_sha256 and
             args.observed_build=='sheng/26C5035r/8gb/16k/'+build['kernel_commit'],
             'Wrong observed revision or source package')
        observation.update(sheng_build=args.observed_build)
    publish(args.out,(json.dumps(observation,sort_keys=True)+'\n').encode('ascii'))
    print('Private fixed-boot observation recorded. This is an operator statement, not a device attestation.')
    return 0


def valid_digests(hashes, keys):
    return (isinstance(hashes, dict) and hashes.keys() == set(keys)
            and all(isinstance(value, str) and DIGEST.fullmatch(value) for value in hashes.values()))


def manifest(path):
    """Check the source record's shape and known identities. Image verification is separate."""
    obj = json.loads(read_file(path, 16384), object_pairs_hook=unique)
    keys = {'schema', 'device', 'profile', 'ram_gb', 'cpu_page_bytes', 'kernel_commit', 'kind',
            'image_bytes', 'image_sha256', 'menu_sha256', 'files'}
    need(isinstance(obj, dict) and type(obj.get('schema')) is int and obj['schema'] in (1, 2)
         and obj.keys() == (keys | {'features'} if obj['schema'] == 2 else keys)
         and obj.get('device') == 'sheng' and obj.get('profile') == boot.PROFILE
         and type(obj.get('ram_gb')) is int and obj['ram_gb'] == 8
         and type(obj.get('cpu_page_bytes')) is int and obj['cpu_page_bytes'] == 16384 and obj.get('kind') == 'source'
         and type(obj.get('image_bytes')) is int and SECTOR < obj['image_bytes'] <= BOOT_BYTES
         and obj['image_bytes'] % SECTOR == 0 and isinstance(obj.get('image_sha256'), str)
         and DIGEST.fullmatch(obj['image_sha256']) and isinstance(obj.get('kernel_commit'), str)
         and re.fullmatch('[0-9a-f]{40}', obj['kernel_commit'])
         and isinstance(obj['menu_sha256'], str) and DIGEST.fullmatch(obj['menu_sha256'])
         and valid_digests(obj['files'], boot.FILES), 'Unexpected sheng maintenance manifest')
    need(obj['kernel_commit'] != boot.OLD_COMMIT and obj['files'][boot.KERNEL] != boot.OLD_KERNEL
         and obj['image_sha256'] not in (boot.OLD_IMAGE, boot.RC1_IMAGE)
         and obj['files'][boot.DATA] == boot.SEED_SHA, 'Conflicting source build or installation identity')
    if obj['schema'] == 2:
        features = obj.get('features')
        need(isinstance(features, dict) and set(features) in (
                 {'encoder', 'installed'}, {'encoder', 'installed', 'ota_transport_sha256'})
             and type(features['encoder']) is bool and valid_digests(features['installed'], boot.INSTALLED),
             'Invalid maintenance features')
        if 'ota_transport_sha256' in features:
            value=features['ota_transport_sha256']
            need(not features['encoder'] and type(value) is str and DIGEST.fullmatch(value) and value!='0'*64,
                 'Invalid fixed firmware binding')
    return obj


def pack(meta, window):
    header = MAGIC + json.dumps(meta, sort_keys=True, separators=(',', ':')).encode('ascii')
    need(len(header) < SECTOR and len(window) == WINDOW_BYTES, 'Invalid backup length')
    return header.ljust(SECTOR, b'\0') + window


def unpack(raw):
    need(raw.startswith(MAGIC) and len(raw) == PACK_SIZE, 'Expected a complete SHNGGPT1 backup')
    meta = json.loads(raw[len(MAGIC):SECTOR].rstrip(b'\0'), object_pairs_hook=unique)
    keys = {'device_tag', 'boot_a_sha256', 'boot_b_sha256', 'image_sha256'}
    need(isinstance(meta, dict) and set(meta) == keys | {'lun', 'blocks', 'slot', 'image_bytes'}
         and all(isinstance(meta[k], str) and DIGEST.fullmatch(meta[k]) for k in keys)
         and type(meta['lun']) is int and 1 <= meta['lun'] <= 5 and meta['slot'] in ('a', 'b')
         and type(meta['image_bytes']) is int and SECTOR < meta['image_bytes'] <= BOOT_BYTES,
         'Invalid capture metadata')
    window = raw[SECTOR:]
    need(raw == pack(meta, window), 'Invalid backup header encoding')
    pair = inspect(window, meta['blocks'])
    need(all(bool(p.flags & 4) == (s == meta['slot']) for s, p in pair.items()), 'Wrong capture slot')
    return meta, window


def verify_rollback(path, expected, build=None):
    with regular(path, BOOT_BYTES) as source:
        need(os.fstat(source.fileno()).st_size == BOOT_BYTES
             and hashlib.file_digest(source, 'sha256').hexdigest() == expected,
             'Full boot rollback backup does not match the capture')
        if build:
            source.seek(0)
            remaining = build['image_bytes']
            sha = hashlib.sha256()
            while remaining:
                chunk = source.read(min(1024**2, remaining))
                need(chunk, 'Short rollback read')
                sha.update(chunk)
                remaining -= len(chunk)
            need(sha.hexdigest() == build['image_sha256'], 'Rollback prefix does not match the verified image')


def authorize(meta, window, args):
    values = snapshot(args.snapshot, bound=True)
    match(window, meta['blocks'], values)
    need(values['device_tag'] == meta['device_tag'] and values['current-slot'] == meta['slot'],
         'Fastboot and Linux identities or slots differ')
    build = manifest(args.manifest)
    need((meta['image_bytes'], meta['image_sha256']) == (build['image_bytes'], build['image_sha256']),
         'Installed prefix does not match the verified maintenance image')
    # An independent record of the fixed macOS boot is required. Neither a Linux
    # slot suffix nor a temporary fastboot boot proves which image reached a desktop.
    record = json.loads(read_file(args.desktop, 4096), object_pairs_hook=unique)
    need(isinstance(record, dict) and record.get('desktop') is True and record.get('persistent_data') is True
         and record == dict(device_tag=meta['device_tag'], slot=meta['slot'], source='fixed',
                            desktop=True, persistent_data=True, image_sha256=build['image_sha256'],
                            sheng_build='sheng/26C5035r/8gb/16k/' + build['kernel_commit']),
         'Missing matching fixed macOS desktop and storage evidence')
    for slot in 'ab':
        verify_rollback(getattr(args, 'rollback_' + slot), meta[f'boot_{slot}_sha256'],
                        build if slot == meta['slot'] else None)


def audit(args):
    values = snapshot(args.snapshot)
    if args.image:
        with regular(args.image, 0xffffffff * SECTOR) as source:
            blocks, rem = divmod(os.fstat(source.fileno()).st_size, SECTOR)
            need(not rem, 'Unaligned image length')

            def read(offset, length):
                source.seek(offset)
                return source.read(length)

            window = read_windows(read, blocks)
        print('Raw image. Its UFS LUN and device identity are unverified.')
    else:
        meta, window = unpack(read_file(args.backup, PACK_SIZE))
        blocks = meta['blocks']
        if 'device_tag' in values:
            need(values['device_tag'] == meta['device_tag'], 'Device identity mismatch')
        else:
            print('Fastboot identity unavailable. This comparison only covers slot state.')
        print('Reported UFS LUN', meta['lun'])
    pair = match(window, blocks, values)
    for slot, p in pair.items():
        print(f'boot_{slot} partition={p.number} lba={p.first}..{p.last} flags=0x{p.flags:02x}')
    return fastboot.report(values)


def run(args):
    if args.action=='observe':
        return desktop_observation(args)
    if args.action == 'snapshot':
        raw, values = getvars(args.serial)
        publish(args.out,raw)
        return fastboot.report(values)
    if args.action == 'audit':
        return audit(args)
    if args.action == 'capture':
        if args.original_2a3fb9c:
            build = dict(image_bytes=REFERENCE_BYTES,image_sha256=boot.OLD_IMAGE)
        else:
            build = manifest(args.manifest) if args.manifest else None
        meta, window = capture(build['image_bytes'] if build else BOOT_BYTES)
        if build:
            need((meta['image_bytes'], meta['image_sha256']) == (build['image_bytes'], build['image_sha256']),
                 'Active image prefix differs from manifest. Omit --manifest for an unbound capture.')
        raw = pack(meta, window)
        unpack(raw)
        publish(args.out, raw)
        print(f'Read-only Linux capture. LUN={meta["lun"]} slot={meta["slot"]} backup_sha256={digest(raw)}')
        return 0

    raw = read_file(args.backup, PACK_SIZE)
    need(digest(raw) == args.backup_sha256, 'Original backup SHA256 mismatch')
    meta, window = unpack(raw)
    blocks, slot = meta['blocks'], meta['slot']
    if args.action == 'restore':
        observed = read_file(args.interrupted, PACK_SIZE)
        need(observed[:len(MAGIC)] in (MAGIC, SIMULATED) and observed[len(MAGIC):SECTOR] == raw[len(MAGIC):SECTOR],
             'Wrong transaction or device')
        restored = pack(meta, recover(window, observed[SECTOR:], blocks, slot))
        need(raw == restored, 'Restore differs from the original')
        publish(args.out, restored)
        print('Offline backup restored byte for byte. No device change.')
        return 0

    changes = stages(window, blocks, slot)
    if args.action == 'verify':
        observed = read_file(args.observed, PACK_SIZE)
        _, readback = unpack(observed)
        need(observed == pack(meta, changes[-1] if changes else window),
             'Readback differs from the exact predicted result')
        values = snapshot(args.snapshot, bound=True)
        need(values['device_tag'] == meta['device_tag'], 'Readback is from a different device')
        match(readback, blocks, values)
        print('Both GPT copies, boot hashes and fastboot match. Capture provenance is external.')
        return 0

    authorize(meta, window, args)
    if not changes:
        print('Already marked successful. No output created.')
        return 0
    # A generated model must never be accepted as a Linux capture, even after step 4.
    data = SIMULATED + raw[len(MAGIC):SECTOR] + changes[args.stop_after - 1]
    publish(args.out, data)
    print(f'Offline rehearsal only. Step {args.stop_after}/4. No device change.')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(required=True, dest='action')
    snap = modes.add_parser('snapshot',allow_abbrev=False,help='Read and save named bootloader fields only')
    snap.add_argument('--serial',required=True)
    snap.add_argument('--out',type=Path,required=True)
    observation = modes.add_parser('observe',allow_abbrev=False,help='Record an independently observed fixed boot')
    observation.add_argument('--snapshot',type=Path,required=True)
    observation.add_argument('--fixed-slot',choices=('a','b'),required=True)
    observation.add_argument('--confirmed-desktop-and-data',action='store_true',required=True)
    observation.add_argument('--expected-sha256',required=True)
    observation.add_argument('--observed-build')
    observation.add_argument('--out',type=Path,required=True)
    origin=observation.add_mutually_exclusive_group(required=True)
    origin.add_argument('--manifest',type=Path)
    origin.add_argument('--original-archive',type=Path)
    audit_cmd = modes.add_parser('audit', allow_abbrev=False, help='Compare fastboot and both GPT copies')
    audit_cmd.add_argument('--snapshot', required=True, type=Path)
    source = audit_cmd.add_mutually_exclusive_group(required=True)
    source.add_argument('--image', type=Path, help='Existing whole boot-LUN image, regular file only')
    source.add_argument('--backup', type=Path, help='Compact capture')
    linux = modes.add_parser('capture', allow_abbrev=False, help='Collect a private Linux backup, read-only')
    prefix = linux.add_mutually_exclusive_group()
    prefix.add_argument('--manifest', type=Path, help='Use a verified source build length for the active prefix')
    prefix.add_argument('--original-2a3fb9c', action='store_true', help='Match the pinned original image exactly')
    linux.add_argument('--out', type=Path, required=True)
    for name in ('rehearse', 'restore', 'verify'):
        cmd = modes.add_parser(name, allow_abbrev=False)
        cmd.add_argument('--backup', required=True, type=Path)
        cmd.add_argument('--backup-sha256', required=True)
        if name != 'verify':
            cmd.add_argument('--out', type=Path, required=True)
        if name == 'rehearse':
            for option in ('snapshot', 'desktop', 'manifest', 'rollback-a', 'rollback-b'):
                cmd.add_argument('--' + option, type=Path, required=True)
            cmd.add_argument('--stop-after', type=int, choices=(1, 2, 3, 4), default=4,
                             help='Simulate an interruption after a metadata sector')
        else:
            cmd.add_argument('--interrupted' if name == 'restore' else '--observed', type=Path, required=True)
            if name == 'verify':
                cmd.add_argument('--snapshot', required=True, type=Path, help='Matching post-change fastboot evidence')
    args = parser.parse_args()
    try:
        return run(args)
    except (OSError, subprocess.SubprocessError, UnicodeError, json.JSONDecodeError, RecursionError):
        print('Could not read or publish the required local evidence.', file=sys.stderr)
    except ValueError as exc:
        print(exc, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
