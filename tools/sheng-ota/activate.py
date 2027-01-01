#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Record the first verified fixed bootstrap on the enrolled macOS desktop.

Mode zero only identifies the embedded payload. It cannot distinguish a
temporary boot from a fixed cold boot. The owner must separately verify the
actual fixed slot, desktop and persistence across restarts.
"""
import argparse
import os
from pathlib import Path
import stat
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import channel
from channel import require
import ota_state

NAME = 'bootstrap.json'
GENESIS = 2


def _digest(value):
    return type(value) is str and channel.SHA.fullmatch(value) and value != '0' * 64


def _system(system, owner):
    require(type(system) is dict and system.keys() == {'key', 'mode', 'count', 'revision', 'floor'} and
            type(system['mode']) is int and 0 <= system['mode'] <= 4 and
            type(system['floor']) is int and 0 <= system['floor'] < channel.MAX_SEQ and
            type(system['count']) is int and GENESIS <= system['count'] < 2**63 and
            system['key'] == channel.fingerprint(channel.binary(owner['pin']['key'], 32)),
            'Invalid bootstrap handoff or owner')
    channel.check_head(1, system['revision'])


def require_bound(state: ota_state.State, system: dict) -> str:
    """Read the private receipt under the caller's lock. Never invoke the helper."""
    _system(system, state.read())
    path = state.directory / NAME
    try:
        require(stat.S_IMODE(path.lstat().st_mode) == 0o600, 'Unsafe bootstrap receipt permissions')
        raw = ota_state.private_read(path, 2048)
    except OSError:
        raise ValueError('Missing or inaccessible fixed bootstrap receipt') from None
    document = channel.decode(raw)
    record = document.get('binding')
    # The checksum catches accidental damage. This owner-controlled receipt
    # records an operator assertion and cannot attest the bootloader's history.
    require(document.keys() == {'binding', 'sha256'} and type(record) is dict and
            document['sha256'] == channel.generation(record) and raw == channel.encode(document),
            'Invalid bootstrap receipt')
    require(record.keys() == {'schema', 'target', 'key', 'revision', 'floor', 'count', 'slot',
                              'image_sha256', 'evidence_sha256', 'fixed_cold_boot', 'persistent_data',
                              'ota_transport_sha256'} and
            type(record['schema']) is int and record['schema'] == 1 and record['target'] == channel.PROFILE and
            record['key'] == system['key'] and record['slot'] in ('a', 'b') and
            record['fixed_cold_boot'] is True and record['persistent_data'] is True and
            _digest(record['image_sha256']) and _digest(record['evidence_sha256']) and
            _digest(record['ota_transport_sha256']) and
            type(record['floor']) is int and record['floor'] == system['floor'] and
            type(record['count']) is int and record['count'] == GENESIS and
            system['count'] >= record['count'], 'Unrelated fixed bootstrap')
    channel.check_head(1, record['revision'])
    if system['mode'] == 0:
        require(system['revision'] == record['revision'], 'Unexpected embedded bootstrap revision')
    else:
        require(system['count'] > record['count'], 'Bank boot predates activation')
    return record['ota_transport_sha256']


def _evidence(args, state, system):
    # Keep the existing sheng-slots readers and their 15-field schema. Only
    # signed-in activation needs the extra source files. Normal boots do not.
    sys.path.insert(0, str(HERE.parent / 'sheng-slots'))
    import slots
    import kernel_update

    for path in (args.snapshot, args.desktop, args.manifest):
        slots.local_path(path)
        require(not path.resolve(strict=True).is_relative_to(slots.ROOT), 'Keep private evidence outside the checkout')
    snapshot = slots.read_file(args.snapshot, 128 * 1024)
    lines = snapshot.decode('utf-8-sig').splitlines()
    require(len(lines) == len(slots.fastboot.NAMES) + len(slots.EXTRA) == 15 and
            all(slots.fastboot.ROW.fullmatch(row.strip().removeprefix('(bootloader)').lstrip()) for row in lines),
            'Require the complete successful-slot snapshot')
    values = slots.snapshot(args.snapshot, bound=True)
    require(slots.read_file(args.snapshot, 128 * 1024) == snapshot, 'Snapshot changed')
    active = values['current-slot']
    require(values['slot-successful:' + active] == 'yes' and values['slot-unbootable:' + active] == 'no' and
            args.confirm == 'fixed-cold-boot-' + active and args.persistent_data_survived_reboot is True,
            'Require an independent fixed cold boot and persistent Data observation')
    channel.check_head(1, args.expected_commit)
    require(_digest(args.expected_sha256) and args.expected_commit == system['revision'],
            'Untrusted bootstrap digest or running revision')
    desktop = slots.read_file(args.desktop, 4096)
    observed = channel.decode(desktop)
    expected = dict(device_tag=values['device_tag'], slot=active, source='fixed', desktop=True,
                    persistent_data=True, image_sha256=args.expected_sha256,
                    sheng_build=channel.PROFILE + '/' + args.expected_commit)
    require(channel.encode(observed) == channel.encode(expected), 'Fixed desktop observation mismatch')
    # Use one private copy of the exact record for both the schema and the
    # installed-file comparison. No boot image or raw seed is read here.
    manifest = slots.read_file(args.manifest, 16384)
    with tempfile.TemporaryDirectory(dir=state.directory, prefix='.activate-') as temp:
        path = Path(temp) / slots.boot.MANIFEST
        with path.open('xb') as handle:
            require(handle.write(manifest) == len(manifest), 'Short verification copy')
        build = slots.manifest(path)
        require(build['schema'] == 2 and build['features']['encoder'] is False and
                _digest(build['features'].get('ota_transport_sha256')) and
                build['files'][slots.boot.DATA] == slots.boot.SEED_SHA and
                build['image_sha256'] == args.expected_sha256 and build['kernel_commit'] == args.expected_commit,
                'Wrong installation seed, profile or bootstrap')
        kernel_update.verify_installed(path)
        require(slots.read_file(path, 16384) == manifest, 'Manifest changed during verification')
    evidence = channel.generation([slots.digest(value) for value in (snapshot, desktop, manifest)])
    return dict(schema=1, target=channel.PROFILE, key=system['key'], floor=system['floor'], count=GENESIS,
                revision=args.expected_commit, image_sha256=args.expected_sha256, slot=active,
                ota_transport_sha256=build['features']['ota_transport_sha256'],
                evidence_sha256=evidence, fixed_cold_boot=True, persistent_data=True)


def activate(args):
    import kernel_update

    system = kernel_update.device()
    state = ota_state.State(ota_state.real_home())
    with ota_state.locked(state.directory):
        owner = state.read()
        _system(system, owner)
        path = state.directory / NAME
        require(not os.path.lexists(path) and not os.path.lexists(state.directory / 'transaction.json') and
                not owner['active'] and not owner['prior'] and
                (owner['kernel'] is None or owner['kernel']['state'] == 'downloaded'),
                'An existing bootstrap or kernel transaction needs independent review')
        require(system['mode'] == 0 and system['count'] == GENESIS, 'Expected a newly provisioned baseline')
        binding = _evidence(args, state, system)
        expected = dict(count=GENESIS, high=system['floor'], good=kernel_update.NONE, pending=kernel_update.NONE,
                        previous=kernel_update.NONE, attempts=0, matched=1)
        require(channel.encode(kernel_update.status()) == channel.encode(expected) and
                kernel_update.device() == system and state.read() == owner and
                not os.path.lexists(state.directory / 'transaction.json'), 'Inconsistent first boot state')
        receipt = channel.encode(dict(binding=binding, sha256=channel.generation(binding)))
        ota_state.save(path, receipt)
        require_bound(state, system)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'Invalid activation arguments. See --help for the required inputs.\n')


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    for name in ('snapshot', 'desktop', 'manifest'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--expected-commit', required=True, help='Independently verified bootstrap source revision')
    parser.add_argument('--expected-sha256', required=True, help='Independently verified bootstrap image SHA-256')
    parser.add_argument('--confirm', choices=('fixed-cold-boot-a', 'fixed-cold-boot-b'), required=True)
    parser.add_argument('--persistent-data-survived-reboot', action='store_true', required=True)
    args = parser.parse_args(argv)
    old = os.umask(0o077)
    try:
        activate(args)
    except (Exception, KeyboardInterrupt):
        print('Activation not confirmed. Verify the fixed cold boot, successful slot, Data and enrolled owner.',
              file=sys.stderr)
        return 2
    finally:
        os.umask(old)
    print('Fixed bootstrap observation recorded locally. No boot changes or restart.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
