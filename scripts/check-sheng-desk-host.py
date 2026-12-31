#!/usr/bin/env python3
"""Compile the desktop helper field parser in C and C++."""
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    for compiler, suffix, std in [('cc', 'c', 'c11'), ('c++', 'cpp', 'c++17')]:
        path = Path(tmp) / ('main.' + suffix)
        path.write_text('#include "status.h"\nint main(void) { return desk_status_check(); }\n')
        exe = path.with_suffix('')
        subprocess.run([compiler, '-std=' + std, '-Wall', '-Wextra', '-Werror', '-O1', '-g',
                        '-fsanitize=address,undefined', '-I', str(root / 'tools/sheng-desk'),
                        str(path), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True, timeout=10)
        print('PASS', std, 'desktop diagnostic parser and first-line filtering')
        path.write_bytes((root / 'tools/sheng-desk/history-test.c').read_bytes())
        subprocess.run([compiler, '-std=' + std, '-Wall', '-Wextra', '-Werror', '-O1', '-g',
                        '-fsanitize=address,undefined', '-I', str(root / 'tools/sheng-desk'),
                        str(path), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True, timeout=10)

display = (root / 'tools/sheng-desk/ShengDisplay.m').read_text(encoding='utf-8')
build = (root / 'tools/sheng-desk/build.sh').read_text()
helper = (root / 'tools/sheng-rotation/sheng-rotated.c').read_text()
assert display.count('child.executableURL =') == display.count('child.arguments =') == 1
assert '@"Contents/Helpers/sheng-rotated"' in display and '@[@"--set", @"0"]' in display
assert all(flag in display for flag in ['@"--ambient"', '@"--auto"', 'ShengDesktopIsActive()', 'terminationHandler'])
assert not any(flag in display for flag in ['sudo', 'AppleScript', '/bin/sh', 'system(', 'launchctl', 'sysctlbyname'])
assert 'SHENG_DESK_CHILD=1' in build and 'ShengDisplay.m' in build and 'sheng-rotated.c' in build
assert 'getppid() != desk_parent' in helper and 'LOCK_EX | LOCK_NB' in helper
assert build.index('codesign --verify --strict "$display"') < build.index('codesign --verify --deep')

subprocess.run([sys.executable, str(root / 'scripts/check-sheng-osk-host.py')], check=True)
subprocess.run([sys.executable, str(root / 'scripts/check-sheng-display-helper-host.py')], check=True)
