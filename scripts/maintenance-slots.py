#!/usr/bin/env python3
"""Read sheng A/B boot flags from one snapshot or an explicitly selected bootloader."""
import argparse
import os
import re
import subprocess
import sys


FLAGS = ('slot-successful', 'slot-unbootable', 'slot-retry-count')
NAMES = ('product', 'is-userspace', 'unlocked', 'current-slot') + tuple(
    f'{flag}:{slot}' for slot in 'ab' for flag in FLAGS)
ROW = re.compile(r'^(?:\(bootloader\)\s*)?(' + '|'.join(map(re.escape, NAMES)) + r')\s*:\s*(.*?)\s*$')


def parse(lines, names=NAMES):
    values = {}
    for line in lines:
        match = ROW.fullmatch(line.strip())
        if not match:
            continue
        name, raw = match.groups()
        if name not in names or name in values:
            raise ValueError('Unexpected or duplicate field: ' + name)
        if name == 'product':
            if raw != 'sheng':
                raise ValueError('Expected product sheng')
        elif name == 'current-slot':
            if raw not in ('a', 'b'):
                raise ValueError('Unknown active slot')
        elif name.startswith('slot-retry-count:'):
            if not re.fullmatch(r'(?:[0-9]{1,3}|0x[0-9a-fA-F]{1,2})', raw):
                raise ValueError('Invalid retry count: ' + name)
            raw = int(raw, 16 if raw.startswith('0x') else 10)
        elif raw not in ('yes', 'no'):
            raise ValueError('Invalid flag: ' + name)
        values[name] = raw
    missing = [n for n in names if n not in values]
    if missing:
        raise ValueError('Missing fields: ' + ', '.join(missing))
    return values


def collect(serial):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', serial):
        raise ValueError('Provide an explicit device serial')
    values = {}
    for name in NAMES:
        # Never ask for "all". Standard fastboot usually prints getvar to stderr.
        result = subprocess.run(['fastboot.exe' if os.name == 'nt' else 'fastboot',
                                 '-s', serial, 'getvar', name],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=10, encoding='utf-8', errors='replace')
        if result.returncode:
            raise ValueError('Cannot read ' + name)
        values.update(parse(result.stdout.splitlines(), (name,)))
    return values


def report(values):
    active = values['current-slot']
    if values['is-userspace'] != 'no' or values['unlocked'] != 'yes':
        raise ValueError('Expected an unlocked device in bootloader fastboot')
    print('product=sheng current-slot=' + active)
    for slot in 'ab':
        success, unusable, retries = (values[f'{flag}:{slot}'] for flag in FLAGS)
        if success == 'yes' and unusable == 'yes':
            raise ValueError('Conflicting boot flags on slot ' + slot)
        if unusable == 'yes':
            state = 'unbootable'
        elif success == 'yes':
            state = 'marked successful'
        else:
            state = 'unconfirmed' if retries else 'exhausted'
        print(f'{slot}: successful={success} unbootable={unusable} retries={retries} ({state})')
    print('Snapshot only. This cannot establish cold-boot reliability or identify the installed image.')
    if values['slot-successful:' + active] == 'no':
        print('Active slot is not confirmed. Avoid repeated reboot tests.')
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--snapshot', help='Offline getvar output, or - for stdin')
    mode.add_argument('--serial', help='Read only the listed getvars from this one fastboot device')
    args = parser.parse_args()
    try:
        if args.serial is not None:
            values = collect(args.serial)
        elif args.snapshot == '-':
            values = parse(sys.stdin)
        else:
            with open(args.snapshot, encoding='utf-8-sig') as source:
                values = parse(source)
        return report(values)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        print('Could not read a complete snapshot.', file=sys.stderr)
    except ValueError as exc:
        print(exc, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
