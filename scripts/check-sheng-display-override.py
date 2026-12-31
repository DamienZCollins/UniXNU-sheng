#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the optional sheng override's identity gate, sizes and output paths."""
import json
import plistlib
import runpy
import struct
import tempfile
from pathlib import Path

module = runpy.run_path(str(Path(__file__).with_name('build-display-override.py')))
stage = module['stage']
info = dict(driver='NativeLegacyDisplay', builtin=True, width=3048, height=2032, vendor=0x55d8, product=1)


def reject(path, candidate):
    try:
        stage(path, candidate)
    except ValueError:
        return
    raise AssertionError(f'Unexpected override accepted for {path} and {candidate}')


with tempfile.TemporaryDirectory(prefix='sheng-panel-') as tmp:
    root = Path(tmp)
    for change in (dict(vendor=0x610), dict(product=0x8550), dict(product=True), dict(width=1920),
                   dict(height=0), dict(builtin=False), dict(driver='ShengExternalDisplay')):
        reject(root / 'invalid', {**info, **change})
    assert not (root / 'invalid').exists()
    for vendor, product in ((0x55d8, 1), (0x610, 0x8550)):
        dest = root / f'stage-{vendor}'
        file = stage(dest, {**info, 'vendor': vendor, 'product': product})
        name = f'DisplayVendorID-{vendor:x}'
        assert file == dest.resolve() / name / f'DisplayProductID-{product:x}'
        obj = plistlib.loads(file.read_bytes())
        assert obj['DisplayVendorID'] == vendor and obj['DisplayProductID'] == product
        sizes = [struct.unpack('>II', raw) for raw in obj['scale-resolutions']]
        assert sizes == [(3392, 2262), (3048, 2032), (2708, 1806), (2368, 1580), (2032, 1356)]
        assert all(w * h * 4 <= 64 << 20 for w, h in sizes)
        report = json.loads((dest / 'report.json').read_text())
        assert report['directories'] == {f'Library/Displays/Contents/Resources/Overrides/{name}': name}
        reject(dest, info)
    assert sorted(p.name for p in root.iterdir()) == sorted([f'stage-{0x55d8}', f'stage-{0x610}'])
print('PASS built-in panel identity, external rejection, 2x sizes and non-destructive staging')
