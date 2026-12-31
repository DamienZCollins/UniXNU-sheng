#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Bundle reviewed text tools only. This command never compiles, boots or connects to a device."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MEMBERS = (
    'LICENSE', 'tools/README.md', 'package/ShengRotation.h',
    'scripts/maintenance-sample.sh', 'scripts/maintenance-wifi.sh', 'scripts/maintenance-verify.sh',
    'scripts/sheng_adt.py', 'scripts/analyze-sheng-frame-timing.py', 'scripts/build-display-override.py',
    'tools/sheng-audio/settings.sh', 'tools/sheng-audio/README.md',
    'tools/sheng-apple/services.sh', 'tools/sheng-apple/README.md', 'tools/sheng-pen/README.md',
    'tools/sheng-desk/README.md', 'tools/sheng-osk/README.md', 'tools/sheng-power/README.md',
    'tools/sheng-linux/sheng-linux.sh', 'tools/sheng-linux/sheng_rm.py', 'tools/sheng-linux/README.md',
    'tools/sheng-rotation/manage.sh', 'tools/sheng-rotation/RotationPolicy.h',
    'tools/sheng-rotation/sheng-rotated.c', 'tools/sheng-rotation/README.md',
    'tools/sheng-torch/torch.sh', 'tools/sheng-torch/README.md',
    'tools/sheng-sleep/capture.sh', 'tools/sheng-sleep/compare.py', 'tools/sheng-sleep/README.md',
    'tools/sheng-video/README.md', 'tools/sheng-video/acceptance.h', 'tools/sheng-video/verify.mm',
    'tools/sheng-compute/README.md', 'tools/sheng-compute/probe.mm', 'tools/sheng-compute/check.py',
    'tools/sheng-compute/ggml.cpp', 'tools/sheng-compute/build.sh', 'tools/sheng-compute/reference.h',
)
INDEX = 'Sheng-Tools/manifest.json'


def content(root, revision):
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Expected a device commit')
    files = {}
    for name in MEMBERS:
        path = root / name
        if (path.resolve() != root.resolve() / name or not path.is_file() or path.is_symlink() or
                not 0 < path.stat().st_size <= 512 * 1024):
            raise ValueError('Unexpected tool input: ' + name)
        data = path.read_bytes()
        if b'\0' in data:
            raise ValueError('Expected text input: ' + name)
        data.decode('utf-8')
        files['Sheng-Tools/' + name] = data
    manifest = dict(schema=1, device='sheng', revision=revision, os='26C5035r', files={
        name: hashlib.sha256(data).hexdigest() for name,data in files.items()})
    files[INDEX] = (json.dumps(manifest,sort_keys=True,indent=2)+'\n').encode()
    return files


def bundle(root, revision, output):
    files = content(root, revision)
    if output.exists() or output.is_symlink():
        raise FileExistsError('Choose a new archive path')
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        temp = Path(work)/'tools.zip'
        with zipfile.ZipFile(temp, 'x', compression=zipfile.ZIP_DEFLATED) as z:
            for name, data in sorted(files.items()):
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | (0o755 if name.endswith('.sh') else 0o644)) << 16
                z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(temp) as z:
            if z.namelist()!=sorted(files) or any(z.read(n)!=data for n,data in files.items()):
                raise ValueError('Archive readback mismatch')
        output.hardlink_to(temp)
    return hashlib.sha256(output.read_bytes()).hexdigest()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    # Reject dirty tracked files and untracked copies instead of stamping them with a stale revision.
    for name in MEMBERS:
        expected = subprocess.check_output(['git','show',revision+':'+name],cwd=ROOT)
        if expected != (ROOT/name).read_bytes():
            raise SystemExit('Tool differs from selected revision: ' + name)
    print(bundle(ROOT,revision,args.output),args.output.name)
