#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Prepare a private, non-installable-as-maintenance trial from a verified source build."""
import argparse
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib

import recovery
boot = recovery.boot
require = recovery.require
CATALOG = b'sheng-trials/v1/pen4/panel-auto/dp-hidpi/wifi-pcie-retain/cam-af/usb-idle/wake120/eap/dp-audio-check/slot-read\0'
OPTIONS = {
    'focus-pen': 'touch-pen=4',
    'enterprise': 'wifi-eap=1',
    'adaptive-panel': 'panel-auto=1',
    'external-hidpi': 'dp-hidpi=1',
    'dp-audio-check': 'dp-audio-check=1',
    'slot-read': 'sheng-slot-read=1',
    'wifi-retention': 'wifi-pcie-retain=1',
    'rear-autofocus': 'sheng-cam-af=1',
    'idle-usb': 'disp-standby=3 usb-idle=1',
    'wake-after-120': 'platform-sleep-wake-after=120 platform-sleep-psci=0',
}


def menu(config, feature):
    require(feature in OPTIONS, 'Unknown trial option')
    boot.verify_menu(config)
    initial = boot.profile()
    option = OPTIONS[feature]
    keys = {token.partition('=')[0] for token in option.split()}
    require(not any(a.partition('=')[0] in keys for a in initial.split()), 'Option already set')
    args = initial + ' ' + option
    require(len(args.encode('ascii')) <= 994 and initial.count('vsync=120') == 1, 'Invalid trial profile')
    marker = ('"' + initial + '"').encode()
    require(config.count(marker) == 1, 'Unrecognized maintenance menu encoding')
    updated = config.replace(marker, ('"' + args + '"').encode(), 1).rstrip(b' ')
    require(len(updated) <= len(config), 'Insufficient space in the maintenance menu')
    updated = updated.ljust(len(config), b' ')
    expected = tomllib.loads(config.decode())
    expected['entry'][0]['args'] = args
    require(tomllib.loads(updated.decode()) == expected, 'Only the selected switch may change')
    return updated


def trial_kernel(kernel):
    # A fixed OTA loader can select a bank before reading its embedded
    # menu. Do not let a temporary option consume an OTA boot attempt.
    require(b'sheng-ota-boot/' not in kernel and b'sheng-ota-floor/' not in kernel,
            'Use an ordinary maintenance image without the OTA selector for temporary options')
    require(kernel.count(CATALOG)==1,'Kernel does not advertise this trial catalog')


def prepare(image, feature, trusted_commit, trusted_digest):
    require(boot.digest(image) == trusted_digest and trusted_commit != boot.OLD_COMMIT,
            'Only the selected verified source build can be used')
    header, shim, dtb, chunks, raw = boot.unpack(image)
    config, _, files, commit = boot.inspect(raw)
    require(commit == trusted_commit and files[boot.KERNEL] != boot.OLD_KERNEL, 'Kernel revision mismatch')
    # A source SHA alone does not say which drivers the kernel contains.
    from pyfatfs.PyFatFS import PyFatFS
    with tempfile.TemporaryDirectory() as td:
        volume = Path(td, 'volume.fat')
        with volume.open('xb') as fp:
            fp.write(raw)
        with PyFatFS(str(volume), read_only=True) as fs:
            kernel = fs.readbytes(boot.KERNEL)
            trial_kernel(kernel)
            del kernel
    new = menu(config, feature)
    result = boot._replace_menu(header, shim, dtb, chunks, raw, config, new, files, commit)
    require(boot.PAGE < len(result) <= boot.MAX and boot.digest(result) != trusted_digest, 'Invalid trial size or menu')
    return result, {
        'schema': 1, 'kind': 'temporary-trial', 'device': 'sheng', 'ram_gb': 8,
        'profile': boot.PROFILE, 'kernel_commit': commit, 'source_sha256': trusted_digest,
        'trial_sha256': boot.digest(result), 'trial_argument': OPTIONS[feature],
        'kernel_sha256': files[boot.KERNEL], 'menu_sha256': boot.digest(new)
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='Decrypted source-build bundle or directory')
    parser.add_argument('feature', choices=OPTIONS)
    parser.add_argument('--expected-commit', required=True)
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--out', type=Path, required=True, help='New folder outside the checkout')
    args = parser.parse_args()
    recovery.private(args.out)
    recovery.directory(args.out.parent)
    require(not os.path.lexists(args.out), 'Use a new output directory')
    require(not args.out.resolve().is_relative_to(args.source.resolve()), 'Keep the source package separate')
    with tempfile.TemporaryDirectory(dir=args.out.parent, prefix='.trial-') as temp:
        work = Path(temp)
        package = recovery.stage(args.source, work, args.expected_commit, args.expected_sha256)
        require(package.receipt['kind'] == 'source', 'Historical images do not include the new drivers')
        image, receipt = prepare(package.files[boot.NAME].read_bytes(), args.feature,
                                 args.expected_commit, args.expected_sha256)
        name = 'trial-' + args.feature + '.img'
        line = f'{receipt["trial_sha256"]}  {name}\n'
        items = [(name + '.json', (json.dumps(receipt, indent=2, sort_keys=True) + '\n').encode('ascii')),
                 (name + '.sha256', line.encode('ascii')), (name, image)]
        # Only complete verified files become visible. No overwrite or device transport.
        for filename, data in items:
            recovery.copy_stream(io.BytesIO(data), work / filename, len(data))
        args.out.mkdir(mode=0o700)
        for filename, data in items:
            target = args.out / filename
            os.link(work / filename, target)
            require(recovery.checksum(target, boot.MAX)['sha256'] == boot.digest(data), 'Trial readback mismatch')
        print(line.rstrip())
        print('Private temporary-boot candidate. Contains installation data. No flash or boot performed.')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, RuntimeError, ImportError) as exc:
        sys.exit(f'Trial unavailable ({type(exc).__name__}). Check the trusted base, dependencies and destination.')
