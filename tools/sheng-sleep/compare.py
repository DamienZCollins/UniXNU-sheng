#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compare two sheng sleep snapshots and an optional awake control, entirely offline."""
import argparse
import json
import math
from pathlib import Path
import re
import sys
from uuid import UUID


FIELDS = """version stage sleeping wake_after_s hz psci lid_ready power_ready will woke
canceled prepared entries phase reason source intid asleep_ticks ticks tick_s spurious
masked unarmed cpu_off_failures attempts powerdowns inline errors tick_refused""".split()
COUNTERS = """will woke canceled prepared entries ticks spurious masked unarmed
cpu_off_failures attempts powerdowns inline errors tick_refused""".split()
UINT_MAX = (1 << 32) - 1


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fields(line):
    result = {}
    for token in line.split():
        key, sep, value = token.partition('=')
        require(sep and key and value and key not in result, 'Malformed or duplicate field')
        result[key] = value
    return result


def number(raw, maximum=UINT_MAX, base=10):
    pattern = r'[0-9]{1,20}' if base == 10 else r'[a-fA-F0-9]{1,8}'
    require(re.fullmatch(pattern, raw), 'Malformed number')
    value = int(raw, base)
    require(value <= maximum, 'Counter out of range')
    return value


def read(path):
    with Path(path).open('rb') as stream:
        text = stream.read(4097)
    require(len(text) <= 4096 and text.endswith(b'\n'), 'Truncated or oversized input')
    lines = text.decode('ascii').splitlines()
    require(len(lines) >= 2 and lines[1].startswith('sleep '), 'Missing sleep row')
    meta = fields(lines[0])
    require(set(meta) == {'capture', 'boot', 'build', 'epoch_s', 'mode'} and meta['capture'] == '1',
            'Unsupported capture format')
    require(re.fullmatch(r'sheng/26C5035r/8gb/16k/[a-f0-9]{40}', meta['build']), 'Unsupported build')
    require(str(UUID(meta['boot'])) == meta['boot'].lower() and UUID(meta['boot']).int, 'Invalid boot session')
    require(meta['mode'] in ('-1', '0', '1', '2'), 'Invalid power mode')
    row = fields(lines[1][6:])
    require(set(row) == set(FIELDS), 'Incomplete sleep counters or unsupported version')
    stats = {k: number(v, (1 << 64) - 1 if k == 'asleep_ticks' else UINT_MAX) for k, v in row.items()}
    require(stats['version'] == 1 and stats['stage'] == 2 and not stats['sleeping'], 'Sleep integration unavailable')
    require(stats['hz'] and stats['tick_s'], 'Missing counter frequency or watchdog interval')
    return dict(meta=meta, timestamp=number(meta['epoch_s'], (1 << 63) - 1), stats=stats, battery=lines[2:])


def gauge(snapshot, wall_s):
    rows = {}
    for row in snapshot['battery']:
        name, _, content = row.partition(' ')
        require(name not in rows, 'Duplicate gauge row')
        rows[name] = fields(content)
    require(set(rows) == {'battery:', 'battery-raw:', 'charger:'}, 'Missing gauge rows')
    bat, raw = rows['battery:'], rows['battery-raw:']
    flags = number(bat['fl'], 31, 16)
    require(bat['st'] == '4' and flags & 15 == 1 and rows['charger:']['on'] == '0',
            'Both samples must be unplugged with a present battery')
    # ShengBattmgr.h. Require USB, temperature and both remaining/full pairs.
    mask = (1 << 7) | (1 << 5) | (15 << 13)
    require(number(raw['valid'], base=16) & mask == mask, 'Incomplete dual-gauge sample')
    require(raw['temp'] == bat['temp'] and re.fullmatch(r'-?[0-9]{1,5}', raw['temp']),
            'Inconsistent pack temperature')
    require(raw['temp_age_ms'] != '-1', 'Battery refresh pending')
    age = number(raw['temp_age_ms'])
    require(age < wall_s * 1000, 'Battery snapshot older than the observation window')
    remaining, full = [], []
    for name in ('g1', 'g2'):
        left, right = raw[name].split('/')
        rem, total = number(left), number(right)
        require(0 <= rem <= total and total, 'Invalid gauge pair')
        remaining.append(rem)
        full.append(total)
    require(number(bat['pct'], 100) == (sum(remaining) * 100 + sum(full) // 2) // sum(full),
            'Published capacity disagrees with the gauges')
    return number(bat['cyc']), sum(remaining), full, age, int(raw['temp'])


def drain(start, end, wall_s):
    try:
        c0, r0, f0, a0, t0 = gauge(start, wall_s)
        c1, r1, f1, a1, t1 = gauge(end, wall_s)
        require(c1 > c0, 'No new battery cycle')
        require(f0 == f1 and r0 >= r1, 'Gauge recalibration or net charge gain')
        delta = 100 * (r0 - r1) / sum(f0)
        return dict(drop_percentage_points=round(delta, 6), temperature_centi_c=[t0, t1],
                    temperature_age_ms=[a0, a1], cycles=c1-c0,
                    observed_change=bool(r0-r1))
    except (KeyError, ValueError) as error:
        return dict(unavailable=str(error))


def window(start, end, idle=False):
    a, b = start['stats'], end['stats']
    for name in ('boot', 'build', 'mode'):
        require(start['meta'][name] == end['meta'][name], 'Different ' + name + ' across samples')
    wall = end['timestamp'] - start['timestamp']
    require(wall > 0, 'Observation window is empty or reversed')
    for key in ('wake_after_s', 'hz', 'psci', 'tick_s'):
        require(a[key] == b[key], 'Changed ' + key)
    require(b['wake_after_s'] == 120 and b['psci'] == 0, 'Requires the wake-after-120 WFI trial')
    delta = {k: b[k] - a[k] for k in COUNTERS}
    require(all(v >= 0 for v in delta.values()), 'Counter reset or wrap')
    result = dict(wall_s=wall, delta=delta, gauges=drain(start, end, wall))
    if idle:
        require(not any(delta.values()), 'Unexpected PM or ArmCpu activity in the awake control')
        return result

    require(delta['entries'] == 1, 'Expected exactly one completed ArmCpu wait, got %d' % delta['entries'])
    require(delta['prepared'] == delta['will'] == delta['woke'] == 1 and b['phase'] == 5,
            'Incomplete or repeated PM transition')
    require(a['power_ready'] == b['power_ready'] == 1, 'Power key fallback unconfirmed')
    for name in ('canceled', 'unarmed', 'cpu_off_failures', 'masked', 'attempts', 'powerdowns',
                 'inline', 'errors', 'tick_refused'):
        require(not delta[name], 'Unexpected ' + name + ' during WFI trial')
    require(b['reason'] != 1, 'Physical wake before or at the timer deadline')
    require(b['reason'] == 2 and b['source'] == 0 and b['intid'] == 27,
            'No confirmed ArmCpu virtual timer wake')
    hz, ticks = b['hz'], b['asleep_ticks']
    due = hz * b['wake_after_s']
    require(ticks >= due, 'Counter duration shorter than the configured deadline')
    require(ticks <= (wall + 1) * hz, 'Wall clock disagrees with the counter')
    if 'temperature_age_ms' in result['gauges']:
        # A post-wake sample cannot predate the end of the wait. Wall time
        # comes from integer seconds. Allow its one-second rounding interval.
        age_ms = result['gauges']['temperature_age_ms'][1]
        if age_ms * hz > ((wall + 1) * hz - ticks) * 1000:
            result['gauges'] = dict(unavailable='No confirmed refresh after the wait')
    # The deadline takes priority over a watchdog tick at the same instant.
    expected = (b['wake_after_s'] - 1) // b['tick_s']
    require(expected > 0 and delta['ticks'] == expected, 'Unexpected number of board ticks')
    result.update(wake='timer', hz=hz, counter_ticks=ticks, wait_ms=ticks * 1000 // hz,
                  overrun_ms=(ticks - due) * 1000 // hz)
    return result


def compare(before, after, idle=None, meter=None):
    start, end = read(before), read(after)
    report = {'sleep': window(start, end)}
    if idle:
        left, right = map(read, idle)
        require(left['meta']['boot'] == start['meta']['boot'] and left['meta']['build'] == start['meta']['build'],
                'Use an awake control from the same boot and build')
        require(left['meta']['mode'] == start['meta']['mode'] != '-1', 'Unknown or different power mode')
        require(left['stats']['hz'] == start['stats']['hz'], 'Different counter frequency')
        require(right['timestamp'] <= start['timestamp'] or left['timestamp'] >= end['timestamp'],
                'Overlapping windows')
        earlier, later = (right, start) if right['timestamp'] <= start['timestamp'] else (end, left)
        require(all(earlier['stats'][k] <= later['stats'][k] for k in COUNTERS),
                'Counters reset between the two windows')
        report['awake'] = window(left, right, idle=True)
    if meter is not None:
        require(idle and len(meter) == 2 and all(math.isfinite(mwh) and mwh > 0 for mwh in meter),
                'Use two positive, independently metered mWh totals and an awake control')
        for name, mwh in zip(('sleep', 'awake'), meter):
            mean = mwh * 3600 / report[name]['wall_s']
            require(math.isfinite(mean), 'Meter reading out of range')
            report[name]['meter_window_mw'] = round(mean, 3)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before')
    parser.add_argument('after')
    parser.add_argument('--awake', nargs=2, metavar=('START', 'END'))
    parser.add_argument('--meter-mwh', nargs=2, type=float, metavar=('SLEEP', 'AWAKE'))
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.before, args.after, args.awake, args.meter_mwh), indent=2))
    except (ValueError, OSError) as exc:
        print('Inconclusive:', exc, file=sys.stderr)
        sys.exit(2)
