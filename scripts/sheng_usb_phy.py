# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Integrate QcomDwc3#6 with the locked #8 source without editing the checkout."""
from pathlib import Path
import hashlib
import subprocess
import tempfile

BEFORE = '57ef38c836a4ac82fbf25ebd22bb5d55d8eac6d158d00f4026ed6621eda56ed5'
AFTER = 'e7f04d884b82d87a018b18f7566c248ef78ab36250e39f918d8f7319c22a4076'


def stage_phy(component, patch, output):
    original = (component / 'QcomDwc3.cpp').read_text(encoding='utf-8').encode()
    if hashlib.sha256(original).hexdigest() != BEFORE:
        raise ValueError('Review the USB 3 restore patch for the new QcomDwc3 revision')
    target = output / 'QcomDwc3.cpp'
    if target.is_symlink() or target.resolve().is_relative_to(component.resolve()):
        raise ValueError('Refusing to modify the USB component tree')
    with tempfile.TemporaryDirectory(prefix='sheng-phy-') as tmp:
        path = Path(tmp) / target.name
        path.write_bytes(original)
        # Both input and overlay use LF. Do not let a global checkout
        # preference change the reviewed bytes in the staging directory.
        subprocess.run(['git', '-c', 'core.autocrlf=false', 'apply', '--no-index',
                        '--whitespace=error-all', '--include=QcomDwc3.cpp', '-'],
                       cwd=tmp, input=patch.read_text(encoding='utf-8').encode(), check=True)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != AFTER:
            raise ValueError('Unreviewed USB 3 source after patching')
        # Camera and other APSS clients may retain xo.lvl while logically
        # idle. Isolate DWC3 sleep to its own fabric vote. The two-phase
        # state machine still sees the full ordered transaction including
        # the unchanged XO slot. USB power-up establishes XO separately.
        call = b'        const RpmhSendRc rc = sendOneRpmhLocked(pairs[p].address, pairs[p].value);'
        if data.count(call) != 1:
            raise ValueError('Unexpected DWC3 RPMh transaction')
        data = data.replace(call, b'''        if (pairs[p].address == gSleepState.xo_addr) {
            if (!gSleepState.rails_saved || gSleepState.sn2_addr == gSleepState.xo_addr ||
                (pairs[p].value != QCOM_DWC3_RPMH_XO_SLEEP && pairs[p].value != QCOM_DWC3_RPMH_XO_ACTIVE))
                return kRpmhPreFail;
            if (sentOut) *sentOut = p + 1u;
            continue;
        }
        if (!gSleepState.rails_saved || !gSleepState.sn2_addr || pairs[p].address != gSleepState.sn2_addr ||
            (pairs[p].value != 0x40000000u && pairs[p].value != gSleepState.sn2_active_cmd))
            return kRpmhPreFail;
''' + call)
        with tempfile.NamedTemporaryFile(dir=output, delete=False) as dest:
            staged = Path(dest.name)
            dest.write(data)
        staged.replace(target)
    return target
