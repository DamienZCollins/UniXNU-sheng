#!/usr/bin/env python3
"""Compile the desktop helper field parser in C and C++."""
import subprocess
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
