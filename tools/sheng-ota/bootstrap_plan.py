#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check a sheng first-install handover using saved regular files only."""
import argparse
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import stat
import sys

HERE = Path(__file__).resolve().parent
if __name__ == '__main__':
    sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
try:
    import provision
    from provision import geo, need, repair, slots
    import ota_package
except ImportError:
    if __name__ == '__main__':
        raise SystemExit('Missing local OTA tools or verification dependencies. See ota/HANDOVER.md.') from None
    raise

boot = slots.boot
CHUNK = 1024 * 1024


def _path(path, directory=False):
    slots.local_path(path)
    need(path.is_absolute() and '..' not in path.parts, 'Expected an absolute local path')
    for part in (*reversed(path.parents), path):
        st = part.lstat()
        need(not stat.S_ISLNK(st.st_mode) and
             not getattr(st, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             'Unexpected link in input path')
    need((stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
         and path.resolve(strict=True) == path and not path.is_relative_to(slots.ROOT),
         'Use independent regular files outside the checkout')
    return path


def _checked(path, maximum, expected):
    data = slots.read_file(_path(path), maximum)
    need(slots.digest(data) == expected, 'Independent digest mismatch')
    return data


def _snapshot(path):
    raw = slots.read_file(_path(path), 128 * 1024)
    rows = raw.decode('utf-8-sig').splitlines()
    need(len(rows) == len(slots.fastboot.NAMES) + len(slots.EXTRA) == 15 and
         all(slots.fastboot.ROW.fullmatch(row.strip().removeprefix('(bootloader)').lstrip()) for row in rows),
         'Expected the complete bootloader snapshot')
    values = slots.snapshot(path, bound=True)
    s = values['current-slot']
    need(values['slot-successful:' + s] == 'yes' and values['slot-unbootable:' + s] == 'no'
         and slots.read_file(path, 128 * 1024) == raw, 'Expected a stable successful slot')
    return values


def _original(args):
    _path(args.folder, directory=True)
    for path in (args.seed, args.public_key, args.desktop, args.folder / 'current.sgpt',
                 args.folder / 'boot_a.full', args.folder / 'boot_b.full'):
        _path(path)
    if args.manifest:
        _path(args.manifest)
    values = _snapshot(args.snapshot)
    sidecar = slots.read_file(_path(args.folder / 'current.sgpt.sha256'), 65)
    need(sidecar == (args.backup_sha256 + '\n').encode('ascii'), 'Original backup checksum mismatch')
    # Never pass CLI flags through to any live branch of the provisioner.
    offline = argparse.Namespace(**vars(args))
    offline.prepare = offline.inspect = offline.apply = offline.recover = False
    offline.isolated_recovery = offline.data_backed_up = False
    offline.confirm = offline.backup = None
    proof = provision.evidence(offline)
    need(values == _snapshot(args.snapshot) and values['device_tag'] == proof.meta['device_tag']
         and values['current-slot'] == proof.meta['slot'], 'Original snapshot changed')
    slots.match(proof.window, proof.meta['blocks'], values)
    return proof


class _ReadOnly(io.BytesIO):
    def writable(self):
        return False


def _inspect_payload(image, proof):
    # Avoid the temporary FAT file used by maintenance-boot.visit_payload.
    from pyfatfs.PyFatFS import PyFatBytesIOFS
    decoded = boot.unpack(image)
    transport = boot.ota_transport_sha256(decoded[1], decoded[2])
    payload = _ReadOnly(decoded[-1])
    del decoded
    details = {}
    with payload as stream, PyFatBytesIOFS(stream) as fs:
        config, seed, hashes, revision = boot.inspect_files(fs, details)
        boot.verify_menu(config)
        need(details.get('ota') is True and geo.seed_identity(seed) == proof.seed and
             ota_package.verify_kernel(fs.readbytes(boot.KERNEL), proof.key, revision) == proof.floor,
             'Wrong bootstrap owner, floor or Data seed')
        boot.check_board_addon(fs.readbytes(boot.KERNEL + '.gpuaddon'))
        details['ota_transport_sha256'] = transport
    return boot.record(image, config, hashes, revision, details)


def _target(args, proof):
    directory = _path(args.bootstrap, directory=True)
    need({p.name for p in directory.iterdir()} == {boot.NAME, boot.NAME + '.sha256', boot.MANIFEST},
         'Expected exactly the three bootstrap files')
    target = slots.manifest(_path(directory / boot.MANIFEST))
    need(target['schema'] == 2 and target['features']['encoder'] is False and
         target['kernel_commit'] == args.bootstrap_commit and target['image_sha256'] == args.bootstrap_sha256
         and target['image_sha256'] != proof.meta['image_sha256'], 'Wrong bootstrap target')
    sidecar = slots.read_file(_path(directory / (boot.NAME + '.sha256')), 256)
    need(sidecar.decode('ascii').strip() == args.bootstrap_sha256 + '  ' + boot.NAME,
         'Wrong bootstrap checksum')
    image = _checked(directory / boot.NAME, slots.BOOT_BYTES, args.bootstrap_sha256)
    need(len(image) == target['image_bytes'] and _inspect_payload(image, proof) == target,
         'Target manifest does not match the payload')
    return target, image


def _initialization(args, proof):
    names = (provision.INTENT, provision.COMPLETE)
    entries = {p.name for p in args.folder.iterdir()}
    if not entries.intersection(names):
        need(args.action == 'plan' and not args.init_sha256 and not args.metadata, 'No initialization receipts')
        return 'not-recorded'
    need(set(names) <= entries, 'Unfinished initialization requires independent review')
    first, last = (slots.read_file(_path(args.folder / name), 65) for name in names)
    need(first == last and len(first) == 65 and first.endswith(b'\n') and
         slots.DIGEST.fullmatch(first[:-1].decode('ascii')), 'Invalid initialization receipts')
    if args.init_sha256 is None:
        need(args.action == 'plan' and not args.metadata, 'Missing independent initialization digest')
        return 'matching-receipts-only'
    need(first == (args.init_sha256 + '\n').encode('ascii'), 'Independent initialization digest mismatch')
    if not args.metadata:
        return 'pinned-receipts-only'
    b = geo.BLOCK
    raw = _checked(args.metadata, 15 * b, args.metadata_sha256)
    need(len(raw) == 15 * b, 'Incomplete LUN 0 metadata')
    identity = geo.inspect(raw[:6*b], raw[6*b:11*b], geo.BLOCKS, raw[11*b:12*b], raw[12*b:13*b])
    before = identity, hashlib.sha256(raw[:13*b]).digest()
    need(identity[16:] == proof.seed and raw[13*b:] == b''.join(provision._genesis(proof, before))
         and provision._intent(args, proof, before) == first, 'Wrong setup, Data identity or journal')
    return 'recomputed-with-genesis'


def _compare(original, target, size, expected_old, observed=None, expected_observed=None):
    """Model target + retained old tail. A single forward tear is never a boot approval."""
    need(0 < len(target) <= size, 'Unexpected target extent')
    old_hash, new_hash, seen_hash = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    cut_seen, plausible = False, True
    for offset in range(0, size, CHUNK):
        length = min(CHUNK, size - offset)
        prior = original.read(length)
        need(len(prior) == length, 'Short original partition')
        part = target[offset:offset+length]
        new = part + prior[len(part):]
        old_hash.update(prior)
        new_hash.update(new)
        if observed is None:
            continue
        actual = observed.read(length)
        need(len(actual) == length, 'Short readback')
        seen_hash.update(actual)
        # The first difference from the target is the latest possible cut.
        # Everything after it, including data beyond the image, must be old.
        if cut_seen:
            plausible = plausible and actual == prior
        elif actual != new:
            cut = next(i for i, (a, n) in enumerate(zip(actual, new)) if a != n)
            cut_seen, plausible = True, actual[cut:] == prior[cut:]
    old, new = old_hash.hexdigest(), new_hash.hexdigest()
    need(not original.read(1) and old == expected_old and old != new, 'Changed or indistinguishable source')
    if observed is None:
        return new, None
    seen = seen_hash.hexdigest()
    need(not observed.read(1) and seen == expected_observed, 'Readback does not match the independent capture')
    state = 'original' if seen == old else 'target' if seen == new else 'possible-prefix' if plausible else 'unknown'
    return new, state


def _readback(args, proof, target, image):
    need(args.readback != args.folder / 'current.sgpt' and
         (args.action != 'verify' or (args.after_snapshot != args.snapshot and args.after_desktop != args.desktop)),
         'Supply separate observations for the two boots')
    raw = _checked(args.readback, slots.PACK_SIZE, args.readback_sha256)
    meta, window = slots.unpack(raw)
    slot = proof.meta['slot']
    active = f'boot_{slot}_sha256'
    invariant = set(meta) - {active, 'image_bytes', 'image_sha256'}
    need(window == proof.window and all(meta[k] == proof.meta[k] for k in invariant),
         'Changed boot GPT, device, slot or other partition')
    full = meta['image_bytes'] == slots.BOOT_BYTES and meta['image_sha256'] == meta[active]
    bound = (meta['image_bytes'], meta['image_sha256']) == (len(image), args.bootstrap_sha256)
    need(full or bound, 'Need a full-length or target-bound capture')
    if args.active_copy:
        _path(args.active_copy)
    copy = slots.regular(args.active_copy, slots.BOOT_BYTES) if args.active_copy else nullcontext()
    with slots.regular(args.folder / f'boot_{slot}.full', slots.BOOT_BYTES) as old, copy as observed:
        expected, state = _compare(old, image, slots.BOOT_BYTES, proof.meta[active], observed, meta[active])
    if state is None:
        state = ('target' if meta[active] == expected else 'original' if meta[active] == proof.meta[active]
                 else 'unknown')
    need(not bound or state == 'target', 'Target prefix with inconsistent full partition')
    if args.action == 'verify':
        need(state == 'target' and bound, 'Expected a target-bound full match')
        values = _snapshot(args.after_snapshot)
        need(not repair.evidence(meta, window, values, target), 'New slot is not successful')
        after = argparse.Namespace(original_2a3fb9c=False, expected_commit=args.bootstrap_commit,
                                   expected_sha256=args.bootstrap_sha256, desktop=_path(args.after_desktop))
        repair.authorized(after, target, values)
    return state


def check(args):
    need(bool(args.metadata) == bool(args.metadata_sha256), 'Supply both LUN 0 metadata and its digest')
    need(all((field is not None) == (args.action != 'plan') for field in (args.readback, args.readback_sha256))
         and all((field is not None) == (args.action == 'verify') for field in (args.after_snapshot, args.after_desktop))
         and (not args.active_copy or args.action == 'assess'), 'Wrong evidence for this action')
    proof = _original(args)
    target, image = _target(args, proof)
    initialization = _initialization(args, proof)
    slot = proof.meta['slot']
    report = dict(action=args.action, slot=slot, target_bytes=len(image), tail_policy='preserve',
                  from_revision=args.expected_commit[:12], to_revision=args.bootstrap_commit[:12],
                  retained_tail_bytes=slots.BOOT_BYTES-len(image), initialization=initialization,
                  original_backups='both-verified', writable=False, hardware_verified=False)
    if args.action == 'plan':
        with slots.regular(args.folder / f'boot_{slot}.full', slots.BOOT_BYTES) as old:
            _compare(old, image, slots.BOOT_BYTES, proof.meta[f'boot_{slot}_sha256'])
        return dict(report, result='offline-plan-only', must_preserve=['other-boot', 'boot-gpt', 'data'])
    state = _readback(args, proof, target, image)
    return dict(report, result=state, fixed_boot_evidence=args.action == 'verify')


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'Invalid offline handover arguments. See --help.\n')


def parser():
    cli = _Parser(description=__doc__, allow_abbrev=False)
    cli.add_argument('action', choices=('plan', 'verify', 'assess'))
    for name in ('folder', 'snapshot', 'desktop', 'public-key', 'seed', 'bootstrap'):
        cli.add_argument('--' + name, type=Path, required=True)
    current = cli.add_mutually_exclusive_group(required=True)
    current.add_argument('--manifest', type=Path)
    current.add_argument('--original-2a3fb9c', action='store_true')
    for name in ('expected-commit', 'expected-sha256', 'fingerprint', 'backup-sha256',
                 'bootstrap-commit', 'bootstrap-sha256'):
        cli.add_argument('--' + name, required=True)
    cli.add_argument('--floor', type=int, required=True)
    for name in ('readback', 'active-copy', 'after-snapshot', 'after-desktop', 'metadata'):
        cli.add_argument('--' + name, type=Path)
    for name in ('readback-sha256', 'metadata-sha256', 'init-sha256'):
        cli.add_argument('--' + name)
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        # The shared package verifier has its own progress output. Keep a
        # single redacted JSON object on stdout, even with a verbose reader.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            report = check(args)
        print(json.dumps(report, sort_keys=True))
        if args.action == 'assess' and report['result'] in ('possible-prefix', 'unknown'):
            print('Unconfirmed installation. Preserve the session and both backups. No retry or restart.', file=sys.stderr)
            return 3
        return 0
    except provision.Refusal as error:
        # Refusal messages are fixed strings from the handover and provisioner.
        print(f'Handover unverified. {error}. Preserve evidence and stop.', file=sys.stderr)
    except ImportError:
        print('Missing offline verification dependencies. See ota/HANDOVER.md.', file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print('Handover unverified. Preserve evidence and stop. No retry or restart.', file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
