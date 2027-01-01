# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Install the three authenticated desktop ZIPs for the current macOS user.

The caller verifies the signed release, target, sequence and ZIP bytes. Ad hoc
code signatures below check integrity and identifiers, not publisher identity.
No downloaded executable or script is run. Each version stays at its own path.
"""
from contextlib import contextmanager
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
import zlib
from xml.parsers.expat import ExpatError


DESK = 'Sheng Desk.app'
POWER = 'Sheng Power.app'
HELPERS = DESK + '/Contents/Helpers/'
EMBEDDED = HELPERS + POWER
DISPLAY = HELPERS + 'sheng-rotated'
DESK_ID = 'io.github.DamienZCollins.ShengDesk'
POWER_ID = 'local.sheng.powerpanel'
BUNDLES = {
    DESK: ('ShengDesk', DESK_ID),
    POWER: ('ShengPower', POWER_ID),
    EMBEDDED: ('ShengPower', POWER_ID),
}
BINARIES = {app + '/Contents/MacOS/' + exe for app, (exe, _) in BUNDLES.items()} | {DISPLAY}
TOOLS_INDEX = 'Sheng-Tools/manifest.json'
# Keep this installer self-contained. The fixture checks the packager's full list.
TOOLS = {'Sheng-Tools/' + name for name in """
LICENSE tools/README.md package/ShengRotation.h
scripts/maintenance-sample.sh scripts/maintenance-wifi.sh scripts/maintenance-verify.sh
scripts/sheng_adt.py scripts/analyze-sheng-frame-timing.py scripts/build-display-override.py
tools/sheng-audio/settings.sh tools/sheng-audio/README.md
tools/sheng-apple/services.sh tools/sheng-apple/README.md tools/sheng-pen/README.md
tools/sheng-desk/README.md tools/sheng-osk/README.md tools/sheng-power/README.md
tools/sheng-linux/sheng-linux.sh tools/sheng-linux/sheng_rm.py tools/sheng-linux/README.md
tools/sheng-rotation/manage.sh tools/sheng-rotation/RotationPolicy.h
tools/sheng-rotation/sheng-rotated.c tools/sheng-rotation/README.md
tools/sheng-torch/torch.sh tools/sheng-torch/README.md
tools/sheng-sleep/capture.sh tools/sheng-sleep/compare.py tools/sheng-sleep/README.md
tools/sheng-video/README.md tools/sheng-video/acceptance.h tools/sheng-video/verify.mm
tools/sheng-compute/README.md tools/sheng-compute/probe.mm tools/sheng-compute/check.py
tools/sheng-compute/ggml.cpp tools/sheng-compute/build.sh tools/sheng-compute/reference.h
""".split()}
APP_FILES = BINARIES | {app + '/Contents/' + name for app in BUNDLES
                        for name in ('Info.plist', '_CodeSignature/CodeResources')}
PACKAGES = {
    'Sheng-Desk.zip': {name for name in APP_FILES if name.startswith(DESK + '/')},
    'Sheng-Power.zip': {name for name in APP_FILES if name.startswith(POWER + '/')},
    'Sheng-Tools.zip': TOOLS | {TOOLS_INDEX},
}
FILES = APP_FILES | TOOLS | {TOOLS_INDEX}
RECEIPT = '.receipt.json'
VERSION = re.compile(r'\.v([1-9][0-9]{0,18})-([a-f0-9]{64})')
ROLLBACK = re.compile(r'\.rollback([1-9][0-9]{0,18})-(\.v[1-9][0-9]{0,18}-[a-f0-9]{64})')
MIB = 1024 * 1024
MAX_SEQUENCE = (1 << 53) - 1


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _digest(data):
    return sha256(data).hexdigest()


def _hashes(files):
    return {name: _digest(data) for name, data in files.items()}


def _directories(files):
    return {str(parent) for name in files for parent in PurePosixPath(name).parents if parent.parts}


def _limit(name):
    if name in BINARIES:
        return 16 * MIB
    if name.endswith('Info.plist') or name in (RECEIPT, TOOLS_INDEX):
        return 64 * 1024
    return MIB // 2


def _unpack(data, allowed):
    """Use only canonical, predeclared names. Never restore archive attributes."""
    _require(type(data) is bytes and 22 <= len(data) <= 32 * MIB, 'Invalid desktop ZIP size')
    # Bound the central directory before ZipFile allocates one object per name.
    magic, disk, start, count, total, size, offset, comment = struct.unpack_from('<4s4H2IH', data, -22)
    _require(magic == b'PK\x05\x06' and data[-42:-38] != b'PK\x06\x07' and disk == start == comment == 0 and
             0 < count == total <= 200 and size <= 128 * 1024 and offset + size == len(data) - 22,
             'Unexpected ZIP directory')
    dirs = _directories(allowed)
    metadata = set()
    if TOOLS_INDEX not in allowed:
        # ditto can include AppleDouble sidecars. Discard their contents and
        # resource forks. Only adjacent, known objects may have a sidecar.
        metadata = {'__MACOSX/' + str(p.with_name('._' + p.name))
                    for p in map(PurePosixPath, dirs | allowed)}
        dirs |= _directories(metadata)
    files = {}
    seen = set()
    unpacked = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as handle:
            _require(len(handle.infolist()) == total, 'Inconsistent ZIP member count')
            for item in handle.infolist():
                name = item.filename
                mode = item.external_attr >> 16
                kind = stat.S_IFDIR if item.is_dir() else stat.S_IFREG
                _require(name == item.orig_filename and name not in seen and
                         stat.S_IFMT(mode) in (0, kind) and not mode & 0o7000 and
                         not item.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT and
                         not item.flag_bits & ~0x80e and item.compress_type in
                         (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), 'Unsafe ZIP entry')
                seen.add(name)
                if item.is_dir():
                    _require(name[:-1] in dirs and item.file_size == 0, 'Unexpected ZIP folder')
                    continue
                unpacked += item.file_size
                _require((name in allowed or name in metadata) and
                         0 < item.file_size <= _limit(name) and unpacked <= 32 * MIB,
                         'Unexpected or oversized ZIP file')
                if name in allowed:
                    # A central directory can understate a deflate stream's size.
                    # Bound the decompressor's read as well as the declared size.
                    with handle.open(item) as member:
                        files[name] = member.read(item.file_size + 1)
                    _require(len(files[name]) == item.file_size, 'Truncated desktop ZIP member')
    except (zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error, struct.error) as exc:
        raise ValueError('Invalid desktop ZIP') from exc
    _require(files.keys() == allowed, 'Incomplete desktop package')
    return files


class _Unique(dict):
    def __setitem__(self, key, value):
        _require(key not in self, 'Duplicate metadata field')
        super().__setitem__(key, value)


def _pairs(items):
    result = _Unique()
    for key, value in items:
        result[key] = value
    return result


def _json(raw):
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        raise ValueError('Invalid desktop metadata') from None


def _universal(data):
    # Both build.sh scripts produce universal Mach-O executables. Avoid lipo,
    # which may require installation of Xcode Command Line Tools on the tablet.
    _require(len(data) >= 48 and data[:8] == b'\xca\xfe\xba\xbe\0\0\0\2',
             'Expected a universal executable')
    architectures = set()
    for pos in (8, 28):
        cpu, _, offset, size, _ = struct.unpack_from('>5I', data, pos)
        _require(offset >= 48 and size >= 32 and offset + size <= len(data) and
                 struct.unpack_from('<II', data, offset) == (0xfeedfacf, cpu) and
                 struct.unpack_from('<I', data, offset + 12)[0] == 2, 'Invalid Mach-O slice')
        architectures.add(cpu)
    _require(architectures == {0x0100000c, 0x01000007}, 'Expected arm64 and x86_64')


def _validate(files, revision):
    for name in BINARIES:
        _universal(files[name])
    power = None
    for app, (exe, identity) in BUNDLES.items():
        try:
            info = plistlib.loads(files[app + '/Contents/Info.plist'], fmt=plistlib.FMT_XML, dict_type=_Unique)
        except (plistlib.InvalidFileException, ExpatError, TypeError, ValueError, OverflowError,
                RecursionError, IndexError, KeyError):
            raise ValueError('Invalid application plist') from None
        _require(isinstance(info, dict) and info.get('CFBundleIdentifier') == identity and
                 info.get('CFBundleExecutable') == exe and info.get('CFBundlePackageType') == 'APPL',
                 'Incorrect application identity')
        if identity == POWER_ID:
            _require(power is None or info == power, 'Inconsistent embedded and standalone Power')
            power = info
    for name in TOOLS:
        _require('\0' not in files[name].decode('utf-8'), 'Non-text desktop tool')
    index = _json(files[TOOLS_INDEX])
    _require(isinstance(index, dict) and type(index.get('schema')) is int and
             index == dict(schema=1, device='sheng', os='26C5035r', revision=revision,
                           files={name: _digest(files[name]) for name in TOOLS}),
             'Wrong Sheng Tools target, revision or file digests')


def _command(*args):
    try:
        subprocess.run(args, check=True, timeout=30, env={'PATH': '/usr/bin:/bin'},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise ValueError('Desktop verification failed in ' + args[0]) from None


def _signatures(folder):
    verify = ('/usr/bin/codesign', '--verify', '--strict', '--all-architectures')
    for app, identity in [(DISPLAY, DESK_ID + '.display'), (EMBEDDED, POWER_ID),
                          (POWER, POWER_ID), (DESK, DESK_ID)]:
        _command(*verify, '-R', f'=identifier "{identity}"', str(folder / app))
    _command(*verify, '--deep', str(folder / DESK))


def _owner(root):
    _require(sys.platform == 'darwin' and os.geteuid() == os.getuid() != 0,
             'Desktop updates require an unprivileged macOS user')
    import pwd
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    _require(home.is_absolute() and home.resolve(strict=True) == home and
             root == home / 'Applications' / 'Sheng OTA', 'Unexpected desktop installation root')
    return os.getuid()


def _directory(path, uid, *, private=True):
    entry = path.lstat()
    _require(stat.S_ISDIR(entry.st_mode) and entry.st_uid == uid and
             not entry.st_mode & (0o077 if private else 0o022), 'Unsafe desktop directory')


def _root(root, create):
    uid = _owner(root)
    _directory(root.parent.parent, uid, private=False)
    for path in (root.parent, root):
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        try:
            _directory(path, uid, private=path == root)
        except FileNotFoundError:
            if not create:
                return None
            raise
    return uid


@contextmanager
def _locked(root):
    import fcntl
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mode(name):
    return 0o700 if name in BINARIES or name.endswith('.sh') else 0o600


def _write(path, data, name):
    with path.open('xb') as handle:
        handle.write(data)
        path.chmod(_mode(name))
        handle.flush()
        os.fsync(handle.fileno())


def _read(path, uid, name):
    entry = path.lstat()
    _require(stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 and entry.st_uid == uid and
             stat.S_IMODE(entry.st_mode) == _mode(name) and 0 < entry.st_size <= _limit(name),
             'Unsafe installed desktop file')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as handle:
        _require(os.path.samestat(entry, os.fstat(handle.fileno())), 'Desktop file changed')
        data = handle.read(entry.st_size + 1)
        _require(len(data) == entry.st_size, 'Desktop file size changed')
        return data


def _sequence(version):
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    _require(match and int(match[1]) <= MAX_SEQUENCE, 'Invalid desktop version path')
    return int(match[1])


def _pointer(root):
    path = root / 'current'
    try:
        target = os.readlink(path)
    except FileNotFoundError:
        return None, None, 0
    # One atomic replacement publishes both the rollback floor and the target.
    rollback = ROLLBACK.fullmatch(target)
    if rollback:
        floor, version = int(rollback[1]), rollback[2]
        _require(MAX_SEQUENCE >= floor > _sequence(version) and os.readlink(root / target) == version,
                 'Invalid desktop rollback link')
        return target, version, floor
    return target, target, _sequence(target)


def _receipt(root, version, uid):
    sequence = _sequence(version)
    folder = root / version
    _directory(folder, uid)
    raw = _read(folder / RECEIPT, uid, RECEIPT)
    _require(version == f'.v{sequence}-{_digest(raw)}', 'Desktop receipt changed')
    record = _json(raw)
    _require(isinstance(record, dict) and set(record) == {'sequence', 'revision', 'previous', 'archives', 'files'}
             and type(record['sequence']) is int and record['sequence'] == sequence
             and isinstance(record['revision'], str) and re.fullmatch('[0-9a-f]{40}', record['revision'])
             and record['revision'] != '0' * 40
             and (record['previous'] is None or _sequence(record['previous']) < sequence),
             'Invalid desktop receipt')
    for field, names in (('archives', PACKAGES.keys()), ('files', FILES)):
        table = record[field]
        _require(isinstance(table, dict) and table.keys() == names and
                 all(type(v) is str and re.fullmatch('[0-9a-f]{64}', v) for v in table.values()),
                 'Incomplete desktop receipt')
    return record


def _inspect(root, version, uid):
    record = _receipt(root, version, uid)
    folder = root / version
    dirs = _directories(FILES)
    files = {}
    for rel in ['', *sorted(dirs)]:
        directory = folder / rel
        _directory(directory, uid)
        for item in directory.iterdir():
            name = item.relative_to(folder).as_posix()
            if name in dirs or name == RECEIPT:
                continue
            if item.name == '.DS_Store' and '.app/' not in name:
                entry = item.lstat()
                _require(stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 and entry.st_uid == uid,
                         'Unexpected Finder metadata link')
                continue
            _require(name in FILES, 'Unexpected installed desktop file')
            files[name] = _read(item, uid, name)
    _require(files.keys() == FILES and _hashes(files) == record['files'], 'Desktop files changed')
    _validate(files, record['revision'])
    return record


def _info(root, *, recovery):
    uid = _root(root, False)
    pointer, version, _ = _pointer(root) if uid is not None else (None, None, 0)
    if version is None:
        return dict(sequence=None, revision=None, previous=None, current=None)
    if recovery:
        record = _receipt(root, version, uid)
        if record['previous'] is not None:
            _inspect(root, record['previous'], uid)
    else:
        record = _inspect(root, version, uid)
    _require(_pointer(root)[0] == pointer, 'Desktop selection changed during verification')
    return dict(sequence=record['sequence'], revision=record['revision'],
                previous=_sequence(record['previous']) if record['previous'] else None,
                current=str(root / 'current'))


def status(root: Path) -> dict:
    """Read and check the active version without creating files or invoking tools."""
    return _info(root, recovery=False)


def rollback_info(root: Path) -> dict:
    """Verify the active receipt and retained target, even if the active app broke."""
    return _info(root, recovery=True)


def rollback_token(root: Path) -> str | None:
    """The active pointer binds the full receipt digest, including its predecessor."""
    return _pointer(root)[0] if _root(root, False) is not None else None


def active_sequence(root: Path) -> int:
    """Read only the active receipt for release selection. Do not inspect app data."""
    uid = _root(root, False)
    if uid is None:
        return 0
    pointer, version, _ = _pointer(root)
    if version is None:
        return 0
    result = _receipt(root, version, uid)['sequence']
    _require(_pointer(root)[0] == pointer, 'Desktop selection changed during verification')
    return result


def _publish(root, target):
    link = root / ('.next-' + uuid.uuid4().hex)
    link.symlink_to(target, target_is_directory=True)
    try:
        os.replace(link, root / 'current')
    finally:
        link.unlink(missing_ok=True)


def _activate(root, old, target, version):
    _require(_pointer(root)[0] == old, 'Desktop selection changed')
    try:
        _publish(root, target)
        _sync(root)
        result = status(root)
        _require(result['sequence'] == _sequence(version) and _pointer(root)[:2] == (target, version),
                 'Desktop switch readback failed')
        return result
    except BaseException:
        if (root / 'current').is_symlink() and os.readlink(root / 'current') == target:
            if old is None:
                (root / 'current').unlink()
            else:
                _publish(root, old)
            _sync(root)
        raise


def install(root: Path, sequence: int, revision: str, archives: dict[str, bytes]) -> dict:
    """Publish all three ZIPs together. Retry only the identical authenticated release."""
    _require(type(sequence) is int and 0 < sequence <= MAX_SEQUENCE and isinstance(revision, str)
             and re.fullmatch('[0-9a-f]{40}', revision) and revision != '0' * 40 and isinstance(archives, dict)
             and archives.keys() == PACKAGES.keys(),
             'Invalid desktop release')
    files = {}
    for name, allowed in PACKAGES.items():
        files.update(_unpack(archives[name], allowed))
    _validate(files, revision)
    uid = _root(root, True)
    with _locked(root):
        old, current, floor = _pointer(root)
        _require(sequence >= floor and (sequence > floor or old == current), 'Desktop release replay')
        previous = current
        if current:
            active = _inspect(root, current, uid)
            if sequence == floor:
                previous = active['previous']
        receipt = json.dumps(dict(sequence=sequence, revision=revision, previous=previous,
                                  archives=_hashes(archives), files=_hashes(files)),
                             sort_keys=True, separators=(',', ':')).encode()
        version = f'.v{sequence}-{_digest(receipt)}'
        folder = root / version
        for item in root.iterdir():
            if VERSION.fullmatch(item.name) and _sequence(item.name) >= sequence:
                _require(item.name == version, 'Desktop sequence already reserved')
        if not os.path.lexists(folder):
            with tempfile.TemporaryDirectory(dir=root, prefix='.prepare-') as work:
                stage = Path(work) / version
                stage.mkdir(mode=0o700)
                for rel in sorted(_directories(FILES)):
                    (stage / rel).mkdir(mode=0o700)
                for name, data in files.items():
                    _write(stage / name, data, name)
                _write(stage / RECEIPT, receipt, RECEIPT)
                _inspect(Path(work), version, uid)
                _command('/usr/bin/xattr', '-rw', 'com.apple.quarantine',
                         f'0081;{int(time.time()):x};Sheng OTA;',
                         *(str(stage / name) for name in (DESK, POWER, 'Sheng-Tools')))
                _signatures(stage)
                for rel in sorted(_directories(FILES), reverse=True):
                    _sync(stage / rel)
                _sync(stage)
                stage.rename(folder)
                _sync(root)
        else:
            _inspect(root, version, uid)
            _signatures(folder)
        if version == current:
            return status(root)
        return _activate(root, old, version, version)


def rollback(root: Path, *, expected: str | None = None) -> dict:
    """Recheck a retained release before switching. Preserve the replay floor."""
    uid = _root(root, False)
    _require(uid is not None, 'No desktop installation')
    with _locked(root):
        old, current, floor = _pointer(root)
        _require(current, 'No current desktop release')
        _require(expected is None or old == expected, 'Desktop rollback selection changed')
        # A damaged active executable must not prevent recovery from a good receipt.
        previous = _receipt(root, current, uid)['previous']
        _require(previous, 'No previous desktop release')
        _inspect(root, previous, uid)
        _signatures(root / previous)
        target = f'.rollback{floor}-{previous}'
        try:
            (root / target).symlink_to(previous, target_is_directory=True)
        except FileExistsError:
            _require(os.readlink(root / target) == previous, 'Conflicting desktop rollback link')
        _sync(root)
        return _activate(root, old, target, previous)
