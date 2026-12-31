#!/usr/bin/env python3
"""Synthetic A/B state checks. No platform-tools binary or physical device is used."""
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
from pathlib import Path
import subprocess
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('slots', Path(__file__).with_name('maintenance-slots.py'))
slots = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slots)
base = dict(zip(slots.NAMES, ('sheng', 'no', 'yes', 'a', 'yes', 'no', '0', 'no', 'no', '0x07'), strict=True))


def sample(expected, updates=None, omit=None, extra=''):
    lines = ['(bootloader) ' + k + ': ' + v + '\r\n' for k, v in {**base, **(updates or {})}.items() if k != omit]
    output = StringIO()
    try:
        with redirect_stdout(output):
            result = slots.report(slots.parse(lines + ['serialno: PRIVATE', extra]))
    except ValueError as exc:
        assert 'PRIVATE' not in str(exc)
        result = 2
    assert result == expected and 'PRIVATE' not in output.getvalue(), output.getvalue()
    return output.getvalue()


assert 'marked successful' in sample(0)  # zero retry count alone is not a failure
assert 'unconfirmed' in sample(1, {'current-slot': 'b'})
assert 'exhausted' in sample(1, {'slot-successful:a': 'no'})
assert 'unbootable=yes' in sample(1, {'slot-successful:a': 'no', 'slot-unbootable:a': 'yes'})
sample(2, {'slot-unbootable:a': 'yes'})
for field, invalid in [('is-userspace', 'yes'), ('product', 'other'), ('unlocked', 'no'), ('current-slot', 'aa'),
                       ('slot-successful:a', 'maybe'), ('slot-retry-count:b', '-1'), ('slot-retry-count:a', 'PRIVATE')]:
    sample(2, {field: invalid})
for field in base:
    sample(2, omit=field)
    sample(2, extra=f'{field}: {base[field]}')


def mock(cmd, **options):
    assert cmd[0] in ('fastboot', 'fastboot.exe') and cmd[1:4] == ['-s', 'TEST', 'getvar'] and len(cmd) == 5
    assert not options.get('shell') and options['timeout'] > 0 and options['stdin'] is subprocess.DEVNULL
    return subprocess.CompletedProcess(cmd, 0, f'{cmd[-1]}: {base[cmd[-1]]}\nFinished. Total time: 0.01s')


with patch.object(slots.subprocess, 'run', side_effect=mock) as run:
    assert slots.collect('TEST')['slot-retry-count:b'] == 7 and run.call_count == len(base)
    for serial in ('', '-a', 'x 1', 'a\nb'):
        try:
            slots.collect(serial)
        except ValueError:
            continue
        raise AssertionError('bad serial accepted')
    assert run.call_count == 10
print('PASS: offline A/B evidence, missing and conflicting flags, no identifiers, getvar-only command list')
