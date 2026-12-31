#!/usr/bin/env python3
"""Run the external display's pipe start, stop and mode changes against a model of the DPU's registers and of a dock."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'package'
source = (PACKAGE / 'ShengDp.cpp').read_text()
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--with-usb', action='store_true', help='Link the staged QcomDwc3 combo PHY implementation')
args = parser.parse_args()


def function(signature):
    start = source.index(signature)
    opening = source.index('{', start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


types = [function(s) + ';' for s in ('struct MmioWin {', 'struct ShengDpState {')]
code = [function(s) for s in ('bool waitMask(', 'void dpDpuWriteSsppFrame(', 'void dpDpuResetUbwcPipe(', 'void dpDpuObserveUbwcErrors(',
                              'void dpDpuProgramSspp(', 'void dpScalePipe(', 'void dpScaleRoute(', 'bool dpDpuStopLocked(', 'bool dpQuiesceLinkLocked(ShengDpState *st, bool keepAux) {', 'bool dpDpuStartLocked(',
                              'bool dpDpuFlipLocked(', 'void clearSinkInfo(', 'void notifyHotplugUnlocked(',
                              'void dpHandoffTargetLocked(', 'bool teardownDpLocked(', 'int dpSettleIrqLocked(',
                              'bool dpKeepRunningLocked(', 'uint32_t dpMsSince(', 'bool dpRunPendingTeardown(',
                              'void dpHandoffCableLocked(', 'size_t sheng_dp_format_report(', 'bool sheng_dp_is_ready(',
                              'bool sheng_dp_is_active(',
                              'bool sheng_dp_set_mode(', 'bool sheng_dp_hotplug_owner(',
                              'uint64_t sheng_dp_hotplug_token(', 'bool sheng_dp_hotplug_current(',
                              'void sheng_dp_set_hotplug_cb_ex(', 'void sheng_dp_set_hotplug_cb(',
                              'void sheng_dp_clear_hotplug_cb(',
                              'bool sheng_dp_get_resume_mode(', 'int sheng_dp_dpu_start_checked(', 'bool sheng_dp_dpu_start(',
                              'bool sheng_dp_dpu_stop(', 'void sheng_dp_sleep_quiesce(',
                              'void sheng_dp_sleep_wake(')]
with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp)
    (out / 'sheng-dp-types.inc').write_text('\n\n'.join(types) + '\n')
    (out / 'sheng-dp-pipe.inc').write_text('\n\n'.join(code) + '\n')
    exe = out / 'sheng-dp-pipe-host'
    extra = []
    if args.with_usb:
        usb = runpy.run_path(str(ROOT / 'scripts/check-sheng-usb-host.py'))
        source_usb = usb['stage_phy'](usb['component'], usb['patch'], out).read_text()
        names = ('void selectUtmiClock() {', 'void selectPipeClock() {', 'bool superSpeedInit(bool hostMode = false) {',
                 'void restoreUsb3Phy(', 'void setCoreRole(int role) {', 'void followOrientation(bool hostMode) {',
                 'extern "C" int qcom_ps5169_set_mode(', 'extern "C" int qcom_qmp_set_dp_mode(')
        (out / 'phy-mode.inc').write_text('\n'.join(usb['function'](source_usb, s) for s in names))
        # Use the USB suite's register/clock model in a separate translation
        # unit. Neither the DP caller nor the DWC3 exit path is reimplemented.
        companion = out / 'combined-usb.cpp'
        model = (PACKAGE / 'tests/sheng_usb_phy_host.cpp').read_text()
        model = model[:model.index('int main() {')]
        model = model.replace('#include "phy-mode.inc"', r'''
static uint16_t gRetimerId = 0x6987;
static bool retimerApplyModeLocked(uint8_t mode, bool) {
    CHECK(lock.depth == 1);
    gRetimerPowered = mode != 0u;
    gRetimerMode = mode;
    return true;
}
#include "phy-mode.inc"''')
        companion.write_text('#define IOLock UsbMockLock\n' + model + r'''
void dp_test_usb_begin(bool failRestart, bool powered) {
    boot(true);
    role(kRoleHost);
    dp(true, true, true);
    CHECK(gDpModeActive && gDpFourLane && !pipeClock());
    mockResume = -1;
    initWorks = !failRestart;
    gRetimerPowered = powered;
}
int dp_test_usb_retimer(uint8_t mode, bool reverse, uint16_t *id) {
    return qcom_ps5169_set_mode(mode, reverse, id);
}
void dp_test_usb_resume() {
    CHECK(gDpModeActive && gDpFourLane && !inits && !lock.depth);
    mockResume = 0;
}
int dp_test_usb_release(bool reverse) {
    const int result = qcom_qmp_set_dp_mode(false, false, reverse);
    settle();
    return result;
}
void dp_test_usb_end(bool failRestart) {
    CHECK(!gDpModeActive && !gDpFourLane && clockRuns() && inits == 1u);
    CHECK(gSuperSpeed == !failRestart && pipeClock() == !failRestart);
    role(kRoleDevice);
    role(kRoleHost);
    CHECK(ready && !lock.depth);
}
''')
        extra = ['-DSHENG_DP_TEST_USB=1', '-I', str(usb['component']), str(companion)]
    subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-Wno-tautological-pointer-compare',
                    '-Wno-pointer-bool-conversion', '-Wno-address', '-Wno-unknown-warning-option', '-O1', '-g',
                    '-fsanitize=address,undefined', '-I', str(PACKAGE), '-I', str(out),
                    *extra, str(PACKAGE / 'tests/sheng_dp_pipe_host.cpp'), '-o', str(exe)], check=True)
    raise SystemExit(subprocess.run([str(exe)], env={**os.environ, 'UBSAN_OPTIONS': 'halt_on_error=1'}).returncode)
