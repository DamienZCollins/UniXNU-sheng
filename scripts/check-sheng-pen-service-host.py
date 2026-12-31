#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Inject failures at real pen HID event boundaries. No IOKit or device required."""
from pathlib import Path
import os
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
package = root/'package'
service = (package/'ShengPenHidService.cpp').read_text(encoding='utf-8')
touch = (package/'TouchProbe.cpp').read_text(encoding='utf-8')


def section(source, start, end):
    first = source.index(start)
    return source[first:source.index(end, first)]


with tempfile.TemporaryDirectory() as folder:
    out = Path(folder)
    (out/'sample.inc').write_text(section(service, 'struct ShengPenSample {', 'class ShengPenHidService :'))
    dispatch = section(service, '    unsigned penMode =', '    const char *resolveDisplayUUID(')
    dispatch += section(service, '    IOHIDEvent *buildDigitizerEvent(', '\npublic:')
    dispatch += section(service, '    void handleStop(', '    void free()')
    (out/'dispatch.inc').write_text(dispatch)
    diag = section(touch, 'struct PenDiagState {', '\n}\n// Only the touch worker')
    diag += '\n' + section(touch, 'static void penLinkObserved(', '\n#endif')
    assert 'native_hid_pen_ble_' not in diag
    (out/'diag.inc').write_text(diag)
    exe = out/'service'
    subprocess.run([os.environ.get('CXX','clang++'), '-std=c++17', '-O1', '-g', '-Wall', '-Wextra',
                    '-Werror', '-Wno-pointer-bool-conversion', '-fsanitize=address,undefined',
                    '-fno-sanitize-recover=all', '-I',out, '-I',package,
                    package/'tests/sheng_pen_service_host.cpp','-o',exe], check=True)
    subprocess.run([exe], check=True, timeout=20)
