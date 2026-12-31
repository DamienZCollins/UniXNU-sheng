#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Generate a sheng display override in a user-selected staging directory."""
import argparse
import json
import plistlib
import struct
from pathlib import Path

# Logical choices from sheng PR 372. Never assume that another GOP revision
# uses the same product ID. The pinned 9c23b508 EDID encodes UNX / 1.
SIZES = ((1696, 1131), (1524, 1016), (1354, 903), (1184, 790), (1016, 678))
IDENTITIES = {(0x55D8, 1), (0x610, 0x8550)}


def identity(info):
    if not isinstance(info, dict) or info.get('builtin') is not True or info.get('driver') != 'NativeLegacyDisplay':
        raise ValueError('Expected the built-in sheng NativeLegacyDisplay')
    keys = ('vendor', 'product', 'width', 'height')
    if any(type(info.get(k)) is not int for k in keys):
        raise ValueError('Missing numeric display identity')
    if (info['width'], info['height']) != (3048, 2032):
        raise ValueError('Expected the native 3048x2032 panel')
    pair = info['vendor'], info['product']
    if pair not in IDENTITIES:
        raise ValueError('The running panel identity has not been qualified')
    return pair


def stage(destination, info):
    vendor, product = identity(info)
    out = destination.resolve()
    if out == Path(out.anchor) or any(out.is_relative_to(Path(d)) for d in ('/Library', '/System', '/usr', '/etc')):
        raise ValueError('Choose a separate staging directory outside system paths')
    if out.exists() and any(out.iterdir()):
        raise ValueError('Choose an empty staging directory')
    name = f'DisplayVendorID-{vendor:x}'
    directory = out / name
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / f'DisplayProductID-{product:x}'
    data = {
        'DisplayVendorID': vendor, 'DisplayProductID': product,
        'DisplayProductName': 'Xiaomi Pad 6S Pro', 'IOGFlags': 4,
        'scale-resolutions': [struct.pack('>II', 2 * w, 2 * h) for w, h in SIZES],
    }
    path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_XML))
    report = {'directories': {f'Library/Displays/Contents/Resources/Overrides/{name}': name}}
    (out / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('output', type=Path)
    p.add_argument('--identity', required=True, type=Path, help='JSON output of sheng-rotated --panel-info')
    args = p.parse_args()
    try:
        path = stage(args.output, json.loads(args.identity.read_text(encoding='utf-8')))
    except (ValueError, OSError) as e:
        p.error(str(e))
    print(f'Generated {path}. No override has been installed.')


if __name__ == '__main__':
    main()
