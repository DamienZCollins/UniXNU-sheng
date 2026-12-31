#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Use synthetic rows and read-only command doubles. No device or PM access."""
from pathlib import Path
import subprocess
import tempfile
import unittest

import compare


ROOT = Path(__file__).resolve().parent
BOOT = '00000000-0000-4000-8000-000000000001'
TAG = 'sheng/26C5035r/8gb/16k/' + 'b' * 40
START = ('version=1 stage=2 sleeping=0 wake_after_s=120 hz=1234567 psci=0 lid_ready=0 power_ready=1 '
         'will=0 woke=0 canceled=0 prepared=0 entries=0 phase=0 reason=0 source=0 intid=0 asleep_ticks=0 '
         'ticks=0 tick_s=10 spurious=0 masked=0 unarmed=0 cpu_off_failures=0 attempts=0 powerdowns=0 '
         'inline=0 errors=0 tick_refused=0')
END = START.replace('will=0 woke=0', 'will=1 woke=1').replace(
    'prepared=0 entries=0 phase=0 reason=0 source=0 intid=0 asleep_ticks=0 ticks=0',
    'prepared=1 entries=1 phase=5 reason=2 source=0 intid=27 asleep_ticks=148149275 ticks=11')


def sample(epoch, row, cycle, remaining):
    return (f'capture=1 boot={BOOT} build={TAG} epoch_s={epoch} mode=0\nsleep {row}\n'
            f'battery: st=4 pct=60 temp=2500 fl=11 cyc={cycle}\n'
            f'battery-raw: g1={remaining}/5000 g2=3000/5000 temp=2500 valid=1e0a0 temp_age_ms=20\n'
            'charger: on=0\n')


class Samples(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a, self.b, self.c, self.d = (self.root / x for x in 'abcd')
        self.a.write_text(sample(1000, START, 20, 3000))
        self.original = sample(1130, END, 21, 2998)
        self.b.write_text(self.original)
        self.c.write_text(sample(1150, END, 22, 2998))
        self.d.write_text(sample(1280, END, 24, 2990))

    def change(self, old, new):
        self.assertIn(old, self.original)
        self.b.write_text(self.original.replace(old, new))

    def test_timer_and_control(self):
        report = compare.compare(self.a, self.b, [self.c, self.d], [13.0, 26.0])
        self.assertEqual(report['sleep']['wait_ms'], 120001)
        self.assertEqual(report['sleep']['overrun_ms'], 1)
        self.assertEqual(report['sleep']['delta']['ticks'], 11)
        self.assertEqual(report['sleep']['gauges']['drop_percentage_points'], 0.02)
        self.assertEqual(report['awake']['gauges']['drop_percentage_points'], 0.08)
        self.assertEqual(report['sleep']['meter_window_mw'], 360)
        self.assertEqual(report['awake']['meter_window_mw'], 720)
        self.assertNotIn('meter_window_mw', compare.compare(self.a, self.b)['sleep'])
        self.change('2998/5000', '3000/5000')
        self.assertFalse(compare.compare(self.a, self.b)['sleep']['gauges']['observed_change'])

    def test_no_false_timer(self):
        for old, new in [(BOOT, BOOT[:-1]+'2'), (TAG, TAG[:-1]+'c'), ('mode=0', 'mode=1'),
                         ('epoch_s=1130', 'epoch_s=1100'), ('wake_after_s=120', 'wake_after_s=0'),
                         ('psci=0', 'psci=1073741828'), ('hz=1234567', 'hz=0'),
                         ('power_ready=1', 'power_ready=0'), ('woke=1', 'woke=2'),
                         ('entries=1', 'entries=0'), ('entries=1', 'entries=2'),
                         ('prepared=1', 'prepared=0'), ('phase=5', 'phase=3'),
                         ('reason=2', 'reason=1'), ('reason=2', 'reason=3'), ('reason=2', 'reason=4'),
                         ('source=0', 'source=1'), ('intid=27', 'intid=1023'),
                         ('148149275', '148148039'), ('148149275', '18446744073709551616'),
                         (' ticks=11', ' ticks=10'), (' ticks=11', ' ticks=11 ticks=11'),
                         (' ticks=11', ' ticks=11extra'), ('hz=1234567', '')] + [
                             (k+'=0', k+'=1') for k in ('canceled', 'unarmed', 'masked', 'cpu_off_failures',
                                                         'attempts', 'powerdowns', 'inline', 'errors', 'tick_refused')]:
            with self.subTest(old=old, new=new):
                self.change(old, new)
                with self.assertRaises(ValueError):
                    compare.compare(self.a, self.b)
        for invalid in (self.original[:-1], self.original + 'x' * 4097 + '\n'):
            self.b.write_text(invalid)
            with self.assertRaises(ValueError):
                compare.compare(self.a, self.b)

    def test_bad_battery_preserves_sleep(self):
        for old, new in [('on=0', 'on=1'), ('st=4', 'st=3'), ('fl=11', 'fl=13'), ('cyc=21', 'cyc=20'),
                         ('valid=1e0a0', 'valid=1e020'), ('valid=1e0a0', 'valid=0'),
                         ('temp_age_ms=20', 'temp_age_ms=-1'), ('temp_age_ms=20', 'temp_age_ms=130000'),
                         ('temp_age_ms=20', 'temp_age_ms=12000'),
                         ('pct=60', 'pct=-1'), ('2998/5000', '2998/0'), ('2998/5000', '3001/5000'),
                         ('2998/5000', '2998/4999'), ('charger: on=0\n', '')]:
            with self.subTest(old=old, new=new):
                self.change(old, new)
                report = compare.compare(self.a, self.b)['sleep']
                self.assertEqual(report['wake'], 'timer')
                self.assertIn('unavailable', report['gauges'])

    def test_bad_controls(self):
        for meter in ([1, -1], [float('inf'), 2], [2, float('nan')], [0, 2]):
            with self.assertRaises(ValueError):
                compare.compare(self.a, self.b, [self.c, self.d], meter)
        with self.assertRaises(ValueError):
            compare.compare(self.a, self.b, [self.a, self.b])
        self.d.write_text(sample(1280, END.replace('will=1', 'will=2'), 24, 2990))
        with self.assertRaises(ValueError):
            compare.compare(self.a, self.b, [self.c, self.d])

    def test_shell_capture(self):
        helpers = {
            'uname': 'case "$1" in -s) echo Darwin;; -m) echo arm64;; *) exit 1;; esac',
            'sw_vers': 'echo 26C5035r',
            'date': 'echo 1130',
            'sysctl': r'''
test "$#" = 2 && test "$1" = -n || exit 2
case "$2" in
    hw.pagesize) echo 16384 ;;
    kern.unixnu_sheng_build) echo "$TAG" ;;
    kern.bootsessionuuid) echo "$BOOT" ;;
    kern.unixnu_power_mode) echo 0 ;;
    kern.unixnu_sleep_diag) echo "$ROW" ;;
    kern.unixnu_charger_diag) echo "$GAUGES"; echo 'charger-auth: omitted=1' ;;
    *) exit 2 ;;
esac'''}
        for name, body in helpers.items():
            stub = self.root / name
            stub.write_text('#!/bin/sh\n' + body + '\n')
            stub.chmod(0o755)
        env = dict(PATH=f'{self.root}:/usr/bin:/bin', TAG=TAG, BOOT=BOOT,
                   GAUGES=self.original.split('\n', 2)[2].strip())
        def capture(row):
            return subprocess.run(['/bin/bash', str(ROOT / 'capture.sh')], env=dict(env, ROW=row),
                                  capture_output=True, text=True)
        result = capture(END)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, self.original)
        for part in ('stage=2', 'power_ready=1', 'wake_after_s=120', 'psci=0', 'hz=1234567'):
            bad = capture(END.replace(part, part.split('=')[0]+'=-1'))
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout, '')


if __name__ == '__main__':
    unittest.main()
