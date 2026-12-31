#!/usr/bin/env python3
"""Synthetic A/B state checks. No platform-tools binary or physical device is used."""
from contextlib import redirect_stderr, redirect_stdout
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
            result = slots.report(slots.parse(lines + ['serialno: PRIVATE', *extra.splitlines()]))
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
metadata = ('slot-count: 0x2\n(bootloader) has-slot:boot: yes\n'
            'partition-size:boot_a: 0x0C000000\npartition-size:boot_b: 201326592')
assert 'marked successful' in sample(0, extra=metadata + '\nFinished. Total time: 0.01s')
assert 'serialno' not in slots.parse([f'{k}: {v}' for k, v in base.items()] + ['serialno: PRIVATE'])
for conflict in ('slot-count: 1', 'slot-count: 3', 'slot-count: PRIVATE', 'has-slot:boot: no',
                 'partition-size:boot_a: 0x0C100000', 'partition-size:boot_b: 0',
                 'slot-retry-count:c: 1', 'slot-successful:c: yes', 'slot-unbootable:PRIVATE: no',
                 'partition-size:boot_c: 201326592', 'slot-successful:a', 'slot-count=3', 'serialno: PRIVATE',
                 'FAILED (remote: PRIVATE)', 'fastboot: error: PRIVATE', 'fastboot.exe: error: PRIVATE',
                 'getvar:current-slot                    FAILED (remote: PRIVATE)',
                 metadata + '\nslot-count: 2'):
    sample(2, extra='(bootloader) ' + conflict)
for field, invalid in [('is-userspace', 'yes'), ('product', 'other'), ('unlocked', 'no'), ('current-slot', 'aa'),
                       ('slot-successful:a', 'maybe'), ('slot-retry-count:b', '-1'), ('slot-retry-count:a', 'PRIVATE')]:
    sample(2, {field: invalid})
for field in base:
    sample(2, omit=field)
    sample(2, extra=f'{field}: {base[field]}')

for extra, expected in [('', 0), (metadata, 0), ('getvar:slot-count FAILED (remote: PRIVATE)', 2)]:
    text = ''.join(f'{k}: {v}\n' for k, v in base.items()) + 'serialno: PRIVATE\n' + extra
    output = StringIO()
    with patch.object(slots.sys, 'argv', ['maintenance-slots.py', '--snapshot', '-']), \
            patch.object(slots.sys, 'stdin', StringIO(text)), redirect_stderr(output), redirect_stdout(output), \
            patch.object(slots.subprocess, 'run', side_effect=AssertionError('offline snapshot invoked fastboot')):
        assert slots.main() == expected
    assert 'PRIVATE' not in output.getvalue()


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
with patch.object(slots.subprocess, 'run', return_value=subprocess.CompletedProcess(
        [], 0, 'product: sheng\nFAILED (remote: PRIVATE)')) as run:
    try:
        slots.collect('TEST')
    except ValueError as exc:
        assert 'PRIVATE' not in str(exc)
    else:
        raise AssertionError('failed getvar accepted')
    assert run.call_count == 1
print('PASS: offline A/B flags and topology, failed commands, no identifiers, getvar-only command list')
