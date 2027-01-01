#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline evidence check by default. Optional one-time setup on isolated sheng Linux."""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
import hashlib
import io
import mmap
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / 'sheng-slots')]
import geometry as geo
try:
    import journal
except ImportError:
    if __name__ == '__main__':
        raise SystemExit('Missing the local OTA journal or its cryptography dependency.') from None
    raise
import linux_capture as linux
import repair
import slot_transaction as tx
import slots

INTENT = 'ota-initializing.sha256'
COMPLETE = 'ota-initialized.sha256'
EMPTY = bytes(2 * geo.BLOCK)


class Refusal(ValueError):
    """Only fixed diagnostics from this file can be shown to the operator."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'Invalid provisioning arguments. See --help for the required inputs.\n')


def need(valid, reason):
    if not valid:
        raise Refusal(reason)


@dataclass(frozen=True, repr=False)
class Evidence:
    meta: dict
    window: bytes
    seed: bytes
    key: bytes
    floor: int


def _path(path):
    slots.local_path(path)
    need(path.resolve(strict=True) == path.absolute() and not path.absolute().is_relative_to(slots.ROOT),
         'Use separate regular input files outside the checkout')
    return path


def _confirmed(args, slot):
    verb = 'recover' if args.recover else 'initialize'
    return (args.apply != args.recover and args.confirm == f'{verb}-sheng-ota-{slot}'
            and args.isolated_recovery and args.data_backed_up)


def _bootstrap(args, proof):
    """Verify the exact three-file bootstrap before accepting a permanent key and floor."""
    boot = slots.boot
    directory = _path(args.bootstrap)
    sizes = {boot.NAME: slots.BOOT_BYTES, boot.NAME + '.sha256': 256, boot.MANIFEST: 16384}
    need(directory.is_dir() and {p.name for p in directory.iterdir()} == sizes.keys()
         and args.bootstrap_sha256 not in (boot.OLD_IMAGE, boot.RC1_IMAGE),
         'Expected only the three standard bootstrap files')
    # maintenance-boot also opens a temporary FAT image. In every live mode
    # the caller has verified the backup folder is on independent storage.
    with tempfile.TemporaryDirectory(dir=args.folder, prefix='.verify-') as folder:
        work = Path(folder).resolve()
        for name, limit in sizes.items():
            source = _path(directory / name)
            need(source.lstat().st_nlink == 1, 'Unexpected bootstrap link')
            with slots.regular(source, limit) as src, (work / name).open('xb') as dst:
                left = os.fstat(src.fileno()).st_size
                while left:
                    block = src.read(min(left, 1024 * 1024))
                    need(block and dst.write(block) == len(block), 'Short bootstrap copy')
                    left -= len(block)
                need(not src.read(1), 'Bootstrap changed during verification')
        build = slots.manifest(work / boot.MANIFEST)
        image = work / boot.NAME
        need(build['schema'] == 2 and build['features']['encoder'] is False and
             build['kernel_commit'] == args.bootstrap_commit and
             build['image_sha256'] == args.bootstrap_sha256 and build['image_bytes'] == image.stat().st_size,
             'Bootstrap profile or trusted revision mismatch')

        def check(fs):
            kernel = fs.readbytes(boot.KERNEL)
            seed = fs.readbytes(boot.DATA)
            need(slots.digest(seed) == boot.SEED_SHA and geo.seed_identity(seed) == proof.seed and
                 slots.digest(kernel) == build['files'][boot.KERNEL], 'Wrong kernel or original seed')
            for prefix, value in ((b'sheng-ota-boot/', args.fingerprint), (b'sheng-ota-floor/', str(proof.floor))):
                need(kernel.count(prefix) == 1 and prefix + b'v1/' + value.encode('ascii') + b'\0' in kernel,
                     'Bootstrap owner or release floor mismatch')

        old = tempfile.tempdir
        try:
            tempfile.tempdir = str(work)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                boot.verify(image, expected_commit=args.bootstrap_commit, expected_sha256=args.bootstrap_sha256)
                decoded = boot.unpack(image.read_bytes())
                need(build['features'].get('ota_transport_sha256') ==
                     boot.ota_transport_sha256(decoded[1], decoded[2]),
                     'Wrong fixed shim, firmware or device tree')
                boot.visit_payload(decoded[-1], check)
        finally:
            tempfile.tempdir = old


def evidence(args):
    """Reuse the independent fixed desktop, bootloader and boot-LUN checks."""
    need(type(args.floor) is int and 0 <= args.floor < 2**53 - 1, 'Invalid update floor')
    for path in (args.folder, args.snapshot, args.desktop, args.public_key, args.seed):
        _path(path)
    if args.manifest:
        _path(args.manifest)
    if not args.prepare:
        need(args.backup_sha256 and slots.DIGEST.fullmatch(args.backup_sha256),
             'Require the separately retained backup SHA-256')
    values = slots.snapshot(args.snapshot, bound=True)
    active = values['current-slot']
    need(values['slot-successful:' + active] == 'yes' and values['slot-unbootable:' + active] == 'no',
         'Require a previously successful fixed boot')
    if args.apply or args.recover:
        need(_confirmed(args, active),
             'Confirm the exact successful slot, isolated recovery and independent Data backup')
    else:
        need(args.confirm is None and not args.isolated_recovery and not args.data_backed_up,
             'Write confirmation belongs only to explicit application')
    if (args.apply or args.recover or args.inspect or args.prepare or args.bootstrap
            or args.bootstrap_sha256 or args.bootstrap_commit):
        need(args.bootstrap and args.bootstrap_sha256 and slots.DIGEST.fullmatch(args.bootstrap_sha256)
             and args.bootstrap_commit and re.fullmatch('[0-9a-f]{40}', args.bootstrap_commit)
             and args.bootstrap_commit != '0'*40, 'Supply an independently verified bootstrap directory, SHA and commit')
    build = repair.build_info(args)
    repair.authorized(args, build, values)
    key = slots.read_file(args.public_key, 32)
    need(len(key) == 32 and key not in (bytes(32), b'\xff' * 32)
         and slots.digest(key) == args.fingerprint, 'Incorrect public key')
    packed = slots.read_file(args.seed, 0x10000000)
    need(slots.digest(packed) == slots.boot.SEED_SHA, 'Incorrect installation seed')
    try:
        seed = geo.seed_identity(packed)
    except ValueError:
        raise Refusal('Unsupported persistent Data seed layout') from None
    del packed
    if args.prepare:
        need(args.backup is None and args.backup_sha256 is None and not any(args.folder.iterdir()),
             'Select an empty independent backup folder')
        tx.require_linux()
        repair.check_medium(args.folder, linux.discover())
        meta, window = linux.capture(build['image_bytes'])
        meta, window = slots.unpack(slots.pack(meta, window))
    else:
        backup = _path(args.backup or args.folder / 'current.sgpt')
        need(backup.absolute().parent == args.folder.absolute(), 'Use the same independent backup folder')
        raw = slots.read_file(backup, slots.PACK_SIZE)
        need(slots.digest(raw) == args.backup_sha256, 'Backup digest mismatch')
        meta, window = slots.unpack(raw)
        for slot in 'ab':
            path = _path(args.folder / f'boot_{slot}.full')
            slots.verify_rollback(path, meta[f'boot_{slot}_sha256'], build if slot == active else None)
    need(not repair.evidence(meta, window, values, build), 'Active boot has no success mark')
    return Evidence(meta, window, seed, key, args.floor)


def _device_set(node):
    disk = linux.SYS / 'class/block' / node.disk.name
    parts = [disk, *(item for item in disk.iterdir() if (item / 'partition').is_file())]
    devices = set()
    for item in parts:
        need(not any((item / 'holders').iterdir()), 'Claimed UFS device')
        devices.add((item / 'dev').read_text(encoding='ascii').strip())
    need((disk / 'dev').read_text(encoding='ascii').strip() == node.dev and
         len(parts) == len(devices) > 1, 'Incomplete UFS device inventory')
    return devices


def _quiet(nodes, own):
    """Supplement O_EXCL and flock. A trusted recovery session is still required."""
    watched = _device_set(nodes['userdata']) | _device_set(nodes['boot_a'])
    mounts = (linux.PROC / 'self/mountinfo').read_text(encoding='utf-8').splitlines()
    need(mounts and all(len(row.split()) > 5 and row.split()[2] not in watched for row in mounts),
         'Mounted UFS partition')
    # Include raw descriptors in other processes and other mount namespaces.
    # Inaccessible process state is a refusal, never a reason to skip a check.
    for process in linux.PROC.iterdir():
        if not process.name.isdecimal():
            continue
        try:
            files = list((process / 'fd').iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        for item in files:
            if int(process.name) == os.getpid() and int(item.name) in own:
                continue
            try:
                info = item.stat()
            except (FileNotFoundError, ProcessLookupError):
                continue
            if stat.S_ISBLK(info.st_mode):
                need(f'{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}' not in watched,
                     'Another process holds a UFS device')


class _Disk:
    """Only a fixed LUN 0 descriptor can issue either genesis record."""
    read = tx.Device.read
    check = tx.Device.check

    def __init__(self, fd, node, writable):
        self.fd, self.disk, self.writable = fd, node, writable
        self.next_record = 0

    def put(self, index, page):
        need(self.writable and self.disk.lun == 0 and self.disk.blocks == geo.BLOCKS
             and (self.disk.first, self.disk.size) == (geo.USER_FIRST, (geo.USER_LAST + 1 - geo.USER_FIRST) * geo.BLOCK)
             and type(index) is int and index == self.next_record and index in (0, 1)
             and type(page) is bytes and len(page) == geo.BLOCK, 'Invalid record write')
        self.check()
        self.next_record += 1
        with mmap.mmap(-1, geo.BLOCK) as buffer:
            buffer[:] = page
            need(os.pwrite(self.fd, buffer, (geo.FIRST + index) * geo.BLOCK) == geo.BLOCK,
                 'Short record write')
        os.fsync(self.fd)


@contextmanager
def _exclusive(node, writable=False):
    import fcntl
    need(not writable or node.lun == 0, 'Only the verified Data LUN may be writable')
    mode = (os.O_RDWR | os.O_SYNC) if writable else os.O_RDONLY
    fd = os.open(node.disk, mode | os.O_DIRECT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        disk = _Disk(fd, node, writable)
        disk.check()
        yield disk
    finally:
        os.close(fd)


def _capture(proof, folder):
    tx.require_linux()
    nodes = tx.binding(proof.meta, proof.window)
    repair.check_medium(folder, nodes)
    need(nodes['userdata'].blocks == geo.BLOCKS and
         linux.capture(proof.meta['image_bytes']) == (proof.meta, proof.window),
         'Live boot, slot or capacity changed')
    return nodes


def _metadata(disk, seed):
    b = geo.BLOCK
    front = disk.read(0, 6 * b)
    tail = disk.read((geo.BLOCKS - 5) * b, 5 * b)
    root = disk.read(geo.USER_FIRST * b, b)
    data = disk.read(geo.DATA_FIRST * b, b)
    try:
        identity = geo.inspect(front, tail, disk.disk.blocks, root, data)
    except ValueError:
        raise Refusal('Unsupported GPT, root or persistent Data layout') from None
    number = disk.disk.number
    entry = 2 * b + (number - 1) * 128
    need(1 <= number <= int.from_bytes(front[b+80:b+84], 'little') and
         any(front[entry:entry+16]) and
         front[entry+56:entry+128] == 'userdata'.encode('utf-16-le').ljust(72, b'\0')
         and identity[16:] == seed, 'Linux partition or persistent seed mismatch')
    return identity, hashlib.sha256(front + tail + root + data).digest()


def _blank(disk, *, allow_records=False):
    """Read the full pool. Only an explicit inspection or recovery can admit record bytes."""
    zero = bytes(1024 * 1024)
    records = EMPTY
    for offset in range(geo.FIRST * geo.BLOCK, geo.END * geo.BLOCK, len(zero)):
        size = min(len(zero), geo.END * geo.BLOCK - offset)
        chunk = disk.read(offset, size)
        if allow_records and offset == geo.FIRST * geo.BLOCK:
            records = chunk[:len(EMPTY)]
            need(len(chunk) == size and not any(chunk[len(EMPTY):]), 'Nonempty OTA reservation')
        else:
            need(chunk == zero[:size], 'OTA reservation is not entirely blank')
    return records


def _genesis(proof, before):
    pages = journal.initial(before[0], proof.key, proof.floor)
    need(type(pages) is tuple and len(pages) == 2 and pages[0] != pages[1] and
         all(type(page) is bytes and len(page) == geo.BLOCK and any(page) for page in pages),
         'Invalid genesis records')
    for index, page in enumerate(pages):
        need(journal.unpack(page, before[0], proof.key) == journal.Record(index + 1, proof.floor),
             'Unexpected genesis state')
    return pages


def _start(observed, pages):
    """Accept exactly a contiguous prefix of the two expected writes to zeros."""
    need(type(observed) is bytes and len(observed) == len(EMPTY), 'Incomplete initial record read')
    suffix = len(observed.rstrip(b'\0'))
    need(observed[:suffix] == b''.join(pages)[:suffix], 'Not a recognized initialization prefix')
    if observed == b''.join(pages):
        return 2
    return int(observed[:geo.BLOCK] == pages[0])


def _intent(args, proof, before):
    # A retained digest binds one interrupted operation to both GPTs, Data,
    # boot backups, the exact trusted bootstrap, owner and both genesis pages.
    data = (b'sheng-ota-init/v1\0' + bytes.fromhex(args.backup_sha256) +
            bytes.fromhex(args.bootstrap_sha256) + bytes.fromhex(args.bootstrap_commit) +
            before[1] + b''.join(_genesis(proof, before)))
    return (slots.digest(data) + '\n').encode('ascii')


def _progress(args, proof, before, records):
    pages = _genesis(proof, before)
    start = _start(records, pages)
    intent, completed = args.folder / INTENT, args.folder / COMPLETE
    expected = _intent(args, proof, before)
    begun = os.path.lexists(intent)
    if begun:
        need(slots.read_file(_path(intent), 65) == expected, 'Foreign initialization receipt')
    if os.path.lexists(completed):
        need(begun and start == 2 and slots.read_file(_path(completed), 65) == expected,
             'Closed or inconsistent initialization')
    if args.recover:
        need(begun and records != EMPTY and start < 2, 'No bound interrupted initialization')
    elif records != EMPTY:
        need(args.inspect and (begun or start == 2), 'No matching prior initialization')
    return start


def _initialize(disk, proof, before, guard, observed=EMPTY):
    pages = _genesis(proof, before)
    start = _start(observed, pages)
    need(start < 2, 'Already initialized')
    expected = observed
    disk.next_record = start
    touched = False
    try:
        for index in range(start, 2):
            guard()
            need(_metadata(disk, proof.seed) == before and
                 disk.read(geo.FIRST * geo.BLOCK, 2 * geo.BLOCK) == expected, 'Storage changed')
            # Keep long read-only checks interruptible. Mask termination only
            # across a single physical write, its flush and direct readback.
            with _write_signals():
                touched = True
                disk.put(index, pages[index])
                expected = pages[0] + (pages[1] if index else bytes(geo.BLOCK))
                need(disk.read(geo.FIRST * geo.BLOCK, 2 * geo.BLOCK) == expected, 'Record readback failed')
        guard()
        need(_metadata(disk, proof.seed) == before, 'Unexpected metadata change')
    except BaseException:
        if touched:
            raise tx.Interrupted from None
        raise


@contextmanager
def _write_signals():
    old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


def _save(folder, proof, boot):
    need(not any(folder.iterdir()) and shutil.disk_usage(folder).free > 2 * slots.BOOT_BYTES + 1024**2,
         'Use an empty backup folder with sufficient space')
    repair.save_partitions(folder, boot.read, proof.meta, proof.window)
    raw = slots.pack(proof.meta, proof.window)
    slots.publish(folder / 'current.sgpt', raw)
    slots.publish(folder / 'current.sgpt.sha256', (slots.digest(raw) + '\n').encode('ascii'))


def _session(args, proof, nodes, previous=None):
    # The first pass always uses read-only descriptors. A fresh exclusive
    # session repeats the complete checks before any confirmed write.
    writable = previous is not None
    need(not writable or _confirmed(args, proof.meta['slot']), 'No explicit write request')
    with _exclusive(nodes['boot_a']) as boot, _exclusive(nodes['userdata'], writable) as disk:
        def guard():
            tx.check_markers()
            repair.check_medium(args.folder, nodes)
            _quiet(nodes, {boot.fd, disk.fd})
            boot.check()
            disk.check()
            need(tx.binding(proof.meta, proof.window) == nodes and
                 linux.read_windows(boot.read, boot.disk.blocks) == proof.window, 'Device or boot GPT changed')

        guard()
        tx.validate_contents(boot.read, proof.meta, proof.window)
        before = _metadata(disk, proof.seed)
        records = _blank(disk, allow_records=args.recover or args.inspect)
        need(previous is None or previous == (before, records), 'Storage changed after inspection')
        guard()
        need(_metadata(disk, proof.seed) == before, 'Storage changed during inspection')
        if args.prepare:
            _save(args.folder, proof, boot)
            guard()
        else:
            _progress(args, proof, before, records)
            if writable:
                intent = args.folder / INTENT
                if args.apply and not os.path.lexists(intent):
                    slots.publish(intent, _intent(args, proof, before))
                need(slots.read_file(_path(intent), 65) == _intent(args, proof, before),
                     'Initialization receipt changed')
                _initialize(disk, proof, before, guard, records)
        return before, records


def execute(args):
    proof = evidence(args)
    if not (args.prepare or args.inspect or args.apply or args.recover):
        if args.bootstrap:
            _bootstrap(args, proof)
            return 'Offline evidence and bootstrap verified. Live storage and the Data backup remain unverified.'
        return 'Offline checks passed. Live storage and the Data backup remain unverified.'
    nodes = _capture(proof, args.folder)
    folder = args.folder.lstat()
    _bootstrap(args, proof)
    snapshot = _session(args, proof, nodes)
    before, records = snapshot
    if args.prepare:
        return 'Independent boot backups saved. Preserve the current.sgpt checksum separately.'
    if args.inspect:
        if records != EMPTY:
            if _start(records, _genesis(proof, before)) == 2:
                return 'Both matching initial records are present. No changes.'
            return 'Interrupted initialization matches the independent receipt. No changes.'
        return 'Live geometry, seed, fixed boot and empty OTA reservation verified. No changes.'
    need(_capture(proof, args.folder) == nodes and os.path.samestat(folder, args.folder.lstat()),
         'Device or external backup folder changed after inspection')
    try:
        _session(args, proof, nodes, snapshot)
        need(_capture(proof, args.folder) == nodes and os.path.samestat(folder, args.folder.lstat()),
             'Boot evidence or backup folder changed after setup')
        slots.publish(args.folder / COMPLETE, _intent(args, proof, before))
    except BaseException:
        # Include errors while releasing an exclusive descriptor or restoring
        # the signal mask. Never suggest retrying an uncertain transaction.
        raise tx.Interrupted from None
    return 'Both initial OTA records passed direct readback. No boot slot change or restart.'


def parser():
    cli = _Parser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--prepare', action='store_true', help='Save verified boot backups to an empty external folder')
    mode.add_argument('--inspect', action='store_true', help='Check live storage with read-only descriptors')
    mode.add_argument('--apply', action='store_true', help='Initialize exactly two records after all checks')
    mode.add_argument('--recover', action='store_true', help='Complete only an identified interrupted initialization')
    for option in ('folder', 'snapshot', 'desktop', 'public-key', 'seed'):
        cli.add_argument('--' + option, type=Path, required=True)
    build = cli.add_mutually_exclusive_group(required=True)
    build.add_argument('--manifest', type=Path)
    build.add_argument('--original-2a3fb9c', action='store_true')
    for option in ('expected-sha256', 'expected-commit', 'fingerprint'):
        cli.add_argument('--' + option, required=True)
    cli.add_argument('--bootstrap', type=Path, help='Separately trusted bootstrap directory for all Linux operations')
    cli.add_argument('--bootstrap-sha256', help='Independently retained bootstrap image SHA-256')
    cli.add_argument('--bootstrap-commit', help='Independently retained bootstrap source revision')
    cli.add_argument('--floor', type=int, required=True, help='Only higher update numbers are eligible')
    cli.add_argument('--backup', type=Path, help='Defaults to current.sgpt in the backup folder')
    cli.add_argument('--backup-sha256', help='Independently saved SHA-256 of the successful-slot backup')
    cli.add_argument('--confirm', choices=tuple(f'{verb}-sheng-ota-{slot}'
                                               for verb in ('initialize', 'recover') for slot in 'ab'))
    cli.add_argument('--isolated-recovery', action='store_true')
    cli.add_argument('--data-backed-up', action='store_true')
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    previous = os.umask(0o077)
    try:
        print(execute(args))
        return 0
    except tx.Interrupted:
        print('Unconfirmed record write. Preserve the recovery session and backups. Do not retry.', file=sys.stderr)
        return 3
    except Refusal as error:
        print(f'Provisioning stopped. {error}.', file=sys.stderr)
        return 2
    except ImportError:
        print('Provisioning stopped. Check the maintenance verification dependencies.', file=sys.stderr)
        return 2
    except (Exception, KeyboardInterrupt):
        print('Provisioning stopped. Check the fixed boot, backups, seed, owner key and recovery conditions.',
              file=sys.stderr)
        return 2
    finally:
        os.umask(previous)


if __name__ == '__main__':
    raise SystemExit(main())
