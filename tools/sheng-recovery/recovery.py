#!/usr/bin/env python3
"""Verify, compare and recover local sheng boot packages. No installation or device transport."""
import argparse
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tarfile
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('sheng_maintenance_boot', ROOT / 'scripts/maintenance-boot.py')
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)

IMAGE, CHECKSUM, MANIFEST = boot.NAME, boot.NAME + '.sha256', boot.MANIFEST
LIMIT = {IMAGE: boot.MAX, CHECKSUM: 256, MANIFEST: 16384}
ARCHIVE_LIMIT = boot.MAX + 1024**2
BOOT_PARTITION = 192 * 1024**2
RECEIPT = 'receipt.json'
OLD_ZIP = 'images-macos-16k-8gb.zip'
HEX = re.compile('[0-9a-f]{64}')
REVISION = re.compile('[0-9a-f]{40}')


class Refused(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def private(path):
    if os.name == 'nt':
        require(not str(path).startswith('\\') and ':' not in str(path)[len(path.drive):]
                and not path.is_reserved() and (not path.drive or path.is_absolute())
                and all(not p.endswith((' ', '.')) for p in path.parts if p != '..'), 'Use a local filesystem path')
    resolved = path.resolve()
    if os.name == 'nt':
        require(not str(resolved).startswith('\\'), 'Use a local filesystem path')
    require(not resolved.is_relative_to(ROOT) and resolved.parts[1:2] not in [('dev',), ('proc',), ('sys',)],
            'Keep packages in a private directory outside this checkout')
    return resolved


def directory(path):
    private(path)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
            'Expected an ordinary directory')


@contextmanager
def reader(path, limit):
    private(path)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= limit
            and not getattr(before, 'st_file_attributes', 0) & 0x400, 'Expected a bounded regular file')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        opened = os.fstat(stream.fileno())
        require(stat.S_ISREG(opened.st_mode) and os.path.samestat(before, opened), 'Input changed while opening')
        yield stream, before.st_size
        after = os.fstat(stream.fileno())
        require(after.st_size == before.st_size and after.st_mtime_ns == before.st_mtime_ns, 'Input changed during read')


def checksum(path, limit):
    with reader(path, limit) as (stream, size):
        return {'bytes': size, 'sha256': hashlib.file_digest(stream, 'sha256').hexdigest()}


def copy_stream(source, target, length):
    """Write with private permissions, sync and compare an independent read before use."""
    sha = hashlib.sha256()
    with os.fdopen(os.open(target, os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600), 'wb') as dest:
        left = length
        while left:
            chunk = source.read(min(1024**2, left))
            require(chunk and len(chunk) <= left and dest.write(chunk) == len(chunk), 'Short package transfer')
            sha.update(chunk)
            left -= len(chunk)
        require(not source.read(1), 'Unexpected trailing member data')
        dest.flush()
        os.fsync(dest.fileno())
    actual = checksum(target, length)
    require(actual == dict(bytes=length, sha256=sha.hexdigest()), 'Staged copy readback mismatch')
    return actual


def copy_file(source, target, maximum):
    with reader(source, maximum) as (stream, size):
        return copy_stream(stream, target, size)


def member(files, name, size):
    require(name in LIMIT and name not in files, 'Unexpected or duplicate member')
    require(0 < size <= LIMIT[name], 'Empty or oversized member')


def from_zip(archive, folder):
    files = {}
    with archive.open('rb') as source:
        # Bound the central directory before ZipFile expands a hostile member inventory.
        require(source.read(4) == b'PK\x03\x04', 'Expected a standalone ZIP')
        source.seek(-22, os.SEEK_END)
        end = struct.unpack('<4s4H2IH', source.read(22))
        require(end[0] == b'PK\x05\x06' and end[1:3] == (0, 0) and end[3] == end[4] and
                1 <= end[4] <= len(LIMIT) and end[5] <= 65536 and not end[7], 'Unsupported ZIP inventory')
    with zipfile.ZipFile(archive) as src:
        for item in src.infolist():
            member(files, item.filename, item.file_size)
            require(item.filename == item.orig_filename and not item.flag_bits & 1
                    and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                    and not item.external_attr & 0x10 and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    'Unsupported ZIP member type')
            with src.open(item) as handle:
                files[item.filename] = copy_stream(handle, folder / item.filename, item.file_size)
    return files


def from_tar(archive, folder):
    files = {}
    # The decrypted Actions tar contains exactly three root-level files.
    with tarfile.open(archive, 'r:') as src:
        for item in src:
            member(files, item.name, item.size)
            require(item.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and item.sparse is None
                    and not item.linkname and not any(k.startswith('GNU.sparse') or k in ('path', 'linkpath', 'size')
                                                     for k in item.pax_headers), 'Unsupported tar member type')
            with src.extractfile(item) as handle:
                files[item.name] = copy_stream(handle, folder / item.name, item.size)
        src.fileobj.seek(src.offset)
        tail = src.fileobj.read(1024**2 + 1)
        require(1024 <= len(tail) <= 1024**2 and len(tail) % 512 == 0 and not any(tail),
                'Incomplete or concatenated tar archive')
    require(files.keys() == LIMIT.keys(), 'Expected the three decrypted maintenance files')
    return files


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'Duplicate JSON key')
    return obj


def validate(folder, files, container, archive, expected_commit, expected_sha256):
    require(IMAGE in files and files[IMAGE]['bytes'] > boot.PAGE, 'Missing or truncated boot image')
    path = folder / IMAGE
    image_sha = files[IMAGE]['sha256']
    historical = image_sha == boot.OLD_IMAGE
    rc1 = image_sha == boot.RC1_IMAGE
    if not (historical or rc1):
        require(expected_commit and expected_sha256, 'Supply the trusted source commit and final boot SHA-256')
    commit = boot.OLD_COMMIT if historical or rc1 else expected_commit
    require(isinstance(commit, str) and REVISION.fullmatch(commit) and expected_commit in (None, commit)
            and expected_sha256 in (None, image_sha), 'Independent boot digest or commit mismatch')
    require(historical or rc1 or commit != boot.OLD_COMMIT, 'Unrecognized historical kernel repack')

    # Check trusted bytes before invoking EFI or FAT parsers.
    board = tomllib.loads((ROOT / 'board.toml').read_text('utf-8'))
    require(board['userdata'] == dict(first_lba=3094592, last_lba=64007162, lba_bytes=4096)
            and board['os_overrides'][boot.PROFILE]['payload']['runtime']['data_gib'] == 210,
            'Expected the single-system sheng 256 GB checkout')
    boot.profile()
    if historical:
        require(container == 'zip' and archive['sha256'] == boot.OLD_ARCHIVE and set(files) == {IMAGE},
                'Only the pinned original Actions ZIP can supply the historical build')
        config, _, hashes, installed = boot.inspect(boot.unpack(path.read_bytes())[-1])
        require(installed == boot.OLD_COMMIT and hashes[boot.KERNEL] == boot.OLD_KERNEL,
                'Original build kernel mismatch')
        boot.maintenance_menu(config, True)  # Validate the historical install menu and AKS arguments in memory.
        return 'original-input-only', commit

    if rc1 and container == 'zip' and set(files) == {IMAGE}:
        # Some saved RC1 ZIPs carry only the image. The exact repo pin supplies
        # its checksum. Keep the original ZIP unchanged. The derived file stays in staging.
        line = f'{boot.RC1_IMAGE}  {IMAGE}\n'.encode('ascii')
        copy_stream(io.BytesIO(line), folder / CHECKSUM, len(line))
    else:
        require(CHECKSUM in files and (rc1 or MANIFEST in files), 'Missing checksum or source manifest')
    if MANIFEST in files:
        meta = json.loads((folder / MANIFEST).read_bytes(), object_pairs_hook=unique)
        require(isinstance(meta, dict) and all(type(meta.get(k)) is int for k in
                ('schema', 'ram_gb', 'cpu_page_bytes', 'image_bytes')), 'Invalid build field type')
    with redirect_stdout(io.StringIO()):
        boot.verify(path, expected_commit=commit, expected_sha256=image_sha)
    return ('rc1-reference-repack' if rc1 else 'source'), commit


@dataclass
class Package:
    files: dict
    archive: Path | None
    receipt: dict

    def stored(self):
        return {self.archive.name: self.archive} if self.archive else self.files

    def encoded(self):
        return (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode('ascii')

    def summary(self):
        info = {key: self.receipt[key] for key in ('kind', 'container', 'kernel_commit', 'image_sha256', 'image_bytes')}
        info['fits_192_mib'] = info['image_bytes'] <= BOOT_PARTITION
        return info


def stage(source, work, expected_commit, expected_sha256, saved_directory=False):
    folder = work / 'members'
    folder.mkdir(mode=0o700)
    archive = archive_info = None
    if source.is_dir():
        directory(source)
        files = {}
        container = 'directory'
        for entry in source.iterdir():
            if saved_directory and entry.name == RECEIPT:
                continue
            require(entry.name in LIMIT, 'Unexpected package file')
            files[entry.name] = copy_file(entry, folder / entry.name, LIMIT[entry.name])
    else:
        container = source.suffix.lower().lstrip('.')
        require(container in ('zip', 'tar'), 'Use a ZIP, decrypted .tar or package directory')
        archive = work / ('package.' + container)
        archive_info = copy_file(source, archive, ARCHIVE_LIMIT)
        files = (from_zip if container == 'zip' else from_tar)(archive, folder)
    kind, commit = validate(folder, files, container, archive_info, expected_commit, expected_sha256)
    receipt = dict(schema=1, device='sheng', profile=boot.PROFILE, ram_gb=8, cpu_page_bytes=16384, kind=kind,
                   container=container, kernel_commit=commit, image_sha256=files[IMAGE]['sha256'],
                   image_bytes=files[IMAGE]['bytes'], archive=archive_info, members=files)
    return Package({n: folder / n for n in files}, archive, receipt)


def load_backup(source, work, trusted):
    directory(source)
    with reader(source / RECEIPT, 16384) as (stream, _):
        raw = stream.read(16385)
    require(boot.digest(raw) == trusted, 'Backup receipt does not match the separately saved SHA-256')
    receipt = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(receipt, dict) and receipt.get('container') in ('zip', 'tar', 'directory')
            and isinstance(receipt.get('image_sha256'), str) and HEX.fullmatch(receipt['image_sha256'])
            and isinstance(receipt.get('kernel_commit'), str) and REVISION.fullmatch(receipt['kernel_commit']),
            'Invalid backup receipt')
    directory_input = receipt['container'] == 'directory'
    name = 'package.' + receipt['container']
    if not directory_input:
        require({p.name for p in source.iterdir()} == {name, RECEIPT}, 'Unexpected backup files')
    package = stage(source if directory_input else source / name, work, receipt['kernel_commit'],
                    receipt['image_sha256'], saved_directory=directory_input)
    require(raw == package.encoded(), 'Backup has changed since verification')
    return package


def publish(target, entries, package):
    """Reserve the new directory exclusively. Publish the receipt or boot image last."""
    expected = {path: package.receipt['members'][name] for name, path in package.files.items()}
    if package.archive:
        expected[package.archive] = package.receipt['archive']
    target.mkdir(mode=0o700)
    made = {}
    try:
        for name, staged in sorted(entries.items(), key=lambda item: item[0] in (IMAGE, RECEIPT)):
            path = target / name
            os.link(staged, path)
            made[path] = staged
            if name == RECEIPT:
                require(path.read_bytes() == package.encoded(), 'Published receipt changed')
            else:
                require(checksum(path, ARCHIVE_LIMIT) == expected[staged], 'Published copy changed')
        if os.name == 'posix':
            for directory_path in (target, target.parent):
                fd = os.open(directory_path, os.O_DIRECTORY | os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
    except BaseException:
        for path, staged in made.items():
            if os.path.samestat(path.lstat(), staged.stat()):
                path.unlink()
        target.rmdir()
        raise


def readback(path, package, full_sha):
    """Compare an already saved partition file. No direct devices are accepted."""
    length = package.receipt['image_bytes']
    with reader(path, BOOT_PARTITION) as (stream, size):
        require(size == BOOT_PARTITION and length <= size, 'Expected a full 192 MiB boot partition file')
        whole, prefix = hashlib.sha256(), hashlib.sha256()
        for pos in range(0, size, 1024**2):
            part = stream.read(min(1024**2, size - pos))
            require(len(part) == min(1024**2, size - pos), 'Short readback')
            whole.update(part)
            if pos < length:
                prefix.update(part[:length - pos])
        require(prefix.hexdigest() == package.receipt['image_sha256'], 'Readback boot prefix mismatch')
        require(full_sha is None or whole.hexdigest() == full_sha, 'Full partition digest mismatch')
    return 'full-partition-and-prefix' if full_sha else 'image-prefix-only'


def compare(left, right):
    return dict(left=left.summary(), right=right.summary(),
                same_boot=left.receipt['image_sha256'] == right.receipt['image_sha256'],
                same_kernel_revision=left.receipt['kernel_commit'] == right.receipt['kernel_commit'],
                changed_members=sorted(k for k in LIMIT if left.receipt['members'].get(k) != right.receipt['members'].get(k)))


def run(args):
    source = args.path
    private(source)
    output = getattr(args, 'out', None)
    parent = None
    if output:
        output = private(output)
        parent = output.parent
        directory(parent)
        require(not output.exists() and not args.out.is_symlink() and not output.is_relative_to(source.resolve()),
                'Select a new output directory outside the input')
    with tempfile.TemporaryDirectory(dir=parent, prefix='.sheng-recovery-') as tmp:
        work = Path(tmp)
        if args.action in ('check', 'backup'):
            package = stage(source, work, args.expected_commit, args.expected_sha256)
        else:
            package = load_backup(source, work, args.receipt_sha256)
        result = package.summary()
        if args.action == 'compare':
            right = work / 'right'
            right.mkdir()
            return compare(package, load_backup(args.other, right, args.other_receipt_sha256))
        if args.action == 'check':
            require(args.readback or not args.partition_sha256, 'A partition digest needs a saved readback file')
            if args.readback:
                result['readback'] = readback(args.readback, package, args.partition_sha256)
        elif args.action == 'backup':
            raw = package.encoded()
            receipt = work / RECEIPT
            copy_stream(io.BytesIO(raw), receipt, len(raw))
            result['receipt_sha256'] = boot.digest(raw)
            publish(output, {**package.stored(), RECEIPT: receipt}, package)
        elif args.action == 'restore':
            if package.receipt['kind'] == 'original-input-only':
                entries = {OLD_ZIP: package.archive}
            elif args.keep_archive:
                require(package.archive, 'This package was supplied as ordinary files')
                entries = package.stored()
            else:
                entries = package.files
            publish(output, entries, package)
            result['restored'] = sorted(entries)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(required=True, dest='action')
    for action in ('check', 'backup', 'verify', 'compare', 'restore'):
        cmd = modes.add_parser(action, allow_abbrev=False)
        cmd.add_argument('path', type=Path, help='Original package' if action in ('check', 'backup') else 'Backup directory')
        if action in ('check', 'backup'):
            cmd.add_argument('--expected-commit', help='Trusted 40-digit kernel revision. Required for a source build')
            cmd.add_argument('--expected-sha256', help='Trusted final image digest. Required for a source build')
        else:
            cmd.add_argument('--receipt-sha256', required=True, help='Digest saved independently at backup time')
        if action in ('backup', 'restore'):
            cmd.add_argument('--out', type=Path, required=True, help='A new directory outside the repository')
        if action == 'check':
            cmd.add_argument('--readback', type=Path, help='Already saved whole boot partition')
            cmd.add_argument('--partition-sha256', help='Trusted full partition digest')
        if action == 'restore':
            cmd.add_argument('--keep-archive', action='store_true', help='Restore the original ZIP or tar itself')
        if action == 'compare':
            cmd.add_argument('other', type=Path)
            cmd.add_argument('--other-receipt-sha256', required=True)
    args = parser.parse_args()
    try:
        result = run(args)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Refused as exc:
        print(exc, file=sys.stderr)
    except ImportError:
        print('Install the pinned scripts/maintenance-requirements.txt in a private Python environment.', file=sys.stderr)
    except Exception:
        # FAT and EFI packages have their own exception hierarchies. Their messages
        # can include paths or embedded data. Only Refused messages are public.
        print('Package, boot verification or local filesystem check failed.', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
