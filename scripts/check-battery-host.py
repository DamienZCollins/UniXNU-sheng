#!/usr/bin/env python3
"""Battery manager codec and ShengBattery work loop with simulated IOKit events."""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'kits/sheng' if (ROOT / 'kits/sheng').is_dir() else ROOT / 'package'

REQUIRED_BATTERY_TOKENS = (
    'kIOPMSetACAdaptorConnected',
    'kIOPMSetValue',
    'sheng_battmgr_root_ac_sync',
    'sheng_battmgr_ac_debounce',
    'sheng_battmgr_should_request_user_active',
    'SHENG_PM_BIT_WAKE_ON_AC',
    'SHENG_PM_BIT_AC_CONNECTED',
    'sheng_power_policy_set_ac',
    'sheng_battery_ac_connected',
    'sheng_power_read_charge_limit',
    'bm.suspend_in_flight >= 0',
    'setAtWarnLevel(',
    'setAdapterInfo(',
    'setSerial(',
    'kIOPMPSBatteryHealthKey',
    '"PermanentFailureStatus"',
    '"MaximumCapacityPercent"',
    '"BatteryData"',
    '"ChargerData"',
    '"NotChargingReason"',
    '"SlowChargingReason"',
    '0x400000u',
    'setExternalChargeCapable(s.external && !s.charge_inhibited)',
    'BmSmartChg',
    'bm.smart_chg_mode',
)

battery_src = (PACKAGE / 'ShengBattery.cpp').read_text()
missing = [tok for tok in REQUIRED_BATTERY_TOKENS if tok not in battery_src]
if missing:
    raise SystemExit(f'FAIL battery contract: missing {missing} in ShengBattery.cpp')

battmgr_src = (PACKAGE / 'ShengBattmgr.c').read_text()
if 'put32(out + 16, SHENG_BATTMGR_INPUT_SUSPEND)' in battmgr_src or 'prop == SHENG_BATTMGR_INPUT_SUSPEND' in battmgr_src:
    raise SystemExit('FAIL battmgr contract: 0x2a (SHENG_BATTMGR_INPUT_SUSPEND) must be read-only, never written')
if 'put32(out + 16, SHENG_BATTMGR_SMART_CHG)' not in battmgr_src:
    raise SystemExit('FAIL battmgr contract: missing OP_BOARD_SET write to SHENG_BATTMGR_SMART_CHG (0x70)')

with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / 'battmgr-host'
    flags = ['-Wall', '-Wextra', '-Werror', '-O1', '-g', '-fsanitize=address,undefined', '-fno-sanitize-recover=all']
    if sys.platform != 'darwin':
        flags.append('-Dweak_import=weak')
    subprocess.run(['cc', '-std=c11', *flags,
                    str(PACKAGE / 'tests/battmgr_host.c'), str(PACKAGE / 'ShengBattmgr.c'), '-o', str(exe)], check=True)
    out = subprocess.run([str(exe)], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
    # Compile the actual driver against the test's IOKit stand-ins.
    for name in re.findall(r'^#include <((?:IOKit|libkern|pexpert|sys)/[\w+./]+)>', battery_src, re.M):
        header = Path(tmp) / name
        header.parent.mkdir(parents=True, exist_ok=True)
        header.touch()
    objects = []
    for stem in ('ShengBattmgr', 'ShengChargeAuth'):
        obj = Path(tmp) / (stem + '.o')
        subprocess.run(['cc', '-std=c11', *flags, '-c', str(PACKAGE / (stem + '.c')), '-o', str(obj)], check=True)
        objects.append(str(obj))
    service = Path(tmp) / 'battery-service'
    subprocess.run(['c++', '-std=c++17', *flags, '-I', tmp,
                    str(PACKAGE / 'tests/battery_service_host.cpp'), *objects, '-o', str(service)], check=True)
    subprocess.run([str(service)], check=True)
print(f'{out} (+ {len(REQUIRED_BATTERY_TOKENS)} ShengBattery.cpp contract checks)')
sys.exit(0 if out.startswith('PASS') else 1)
