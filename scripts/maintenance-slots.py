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
EXTRA = ('serialno', 'slot-count', 'has-slot:boot', 'partition-size:boot_a', 'partition-size:boot_b')
BOOT_BYTES = 192 * 1024**2
ROW = re.compile('(' + '|'.join(map(re.escape, NAMES + EXTRA)) + r')\s*:\s*(.*)')
FAILURE = re.compile(r'(?:(?:getvar:\s*\S+\s+)?FAILED\b|fastboot(?:\.exe)?:\s*error\b)', re.I)
SLOT_ROW = re.compile(r'(?:slot-(?:successful|unbootable|retry-count|count)|current-slot|'
                      r'has-slot:boot|partition-size:boot_[a-z])\b', re.I)


def parse_snapshot(lines, names=NAMES, *, boot_bytes=BOOT_BYTES):
    """Validate optional topology when present. Keep private identity out of the report."""
    values, extra = {}, {}
    for line in lines:
        line = line.strip().removeprefix('(bootloader)').lstrip()
        if FAILURE.match(line):
            raise ValueError('Fastboot reported a failed command')
        match = ROW.fullmatch(line)
        if not match:
            if SLOT_ROW.match(line):
                raise ValueError('Malformed slot field or unsupported slot')
            continue
        name, raw = match.groups()
        if name in EXTRA:
            if names != NAMES or name in extra:
                raise ValueError('Unexpected or duplicate field: ' + name)
            if name == 'serialno':
                if not raw:
                    raise ValueError('Empty device serial')
            elif name == 'has-slot:boot':
                if raw != 'yes':
                    raise ValueError('Boot does not support slots')
            elif (not re.fullmatch(r'(?:[0-9]{1,12}|0x[0-9a-fA-F]{1,16})', raw)
                  or int(raw, 16 if raw.startswith('0x') else 10) != (2 if name == 'slot-count' else boot_bytes)):
                raise ValueError('Unsupported slot count or boot size')
            extra[name] = raw
            continue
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
            if raw > 7:
                raise ValueError('Retry count exceeds the three-bit Qualcomm field: ' + name)
        elif raw not in ('yes', 'no'):
            raise ValueError('Invalid flag: ' + name)
        values[name] = raw
    missing = [n for n in names if n not in values]
    if missing:
        raise ValueError('Missing fields: ' + ', '.join(missing))
    return values, extra


def parse(lines, names=NAMES):
    return parse_snapshot(lines, names)[0]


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


def validate(values):
    """Check the whole snapshot before emitting a report or comparing it with a GPT."""
    if values['is-userspace'] != 'no' or values['unlocked'] != 'yes':
        raise ValueError('Expected an unlocked device in bootloader fastboot')
    for slot in 'ab':
        if values[f'slot-successful:{slot}'] == values[f'slot-unbootable:{slot}'] == 'yes':
            raise ValueError('Conflicting boot flags on slot ' + slot)


def report(values):
    validate(values)
    active = values['current-slot']
    print('product=sheng current-slot=' + active)
    for slot in 'ab':
        success, unusable, retries = (values[f'{flag}:{slot}'] for flag in FLAGS)
        if unusable == 'yes':
            state = 'unbootable'
        elif success == 'yes':
            state = 'marked successful'
        else:
            state = 'unconfirmed' if retries else 'exhausted'
        print(f'{slot}: successful={success} unbootable={unusable} retries={retries} ({state})')
    print('Snapshot only. This cannot establish cold-boot reliability or identify the installed image.')
    if values['slot-successful:' + active] == 'no':
        if all(values['slot-unbootable:' + slot] == 'yes'
               or (values['slot-successful:' + slot] == 'no' and not values['slot-retry-count:' + slot])
               for slot in 'ab'):
            print('Neither slot has a success flag or a usable retry. Stop and preserve the recovery session.')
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
