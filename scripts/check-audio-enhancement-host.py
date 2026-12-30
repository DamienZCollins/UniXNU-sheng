#!/usr/bin/env python3
"""Test the board volume mapping, DSP and actual HAL property contract without audio I/O."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

DEVICE = Path(__file__).resolve().parents[1]
results = []
with tempfile.TemporaryDirectory(prefix='sheng-audio-host-') as tmp:
    for name in ('audio_enhancement', 'audio_hal'):
        if sys.platform != 'darwin' and name == 'audio_hal':
            results.append(dict(name=name, skipped='requires macOS CoreFoundation and IOKit'))
            continue
        compiler = ['xcrun', 'clang'] if sys.platform == 'darwin' else ['clang']
        command = [*compiler, '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                   '-fsanitize=address,undefined', '-I', str(DEVICE / 'package'),
                   str(DEVICE / 'package/tests' / (name + '_host.c')),
                   '-o', str(Path(tmp) / name)]
        if name == 'audio_hal':
            command += ['-framework', 'CoreFoundation', '-framework', 'IOKit']
        elif sys.platform != 'darwin':
            command += ['-lm']
        subprocess.run(command, check=True)
        result = subprocess.run([str(Path(tmp) / name)], capture_output=True, text=True)
        results.append(dict(name=name, exit=result.returncode, stdout=result.stdout, stderr=result.stderr))
        if result.returncode:
            print(json.dumps(results, indent=2))
            raise SystemExit(result.returncode)
print(json.dumps(dict(results=results, audio_device_opened=False), indent=2))
