#!/usr/bin/env python3
"""Exercise sheng radio handoff with the pinned QcaBluetooth core and mock UART."""
from pathlib import Path
import runpy
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
qca = root / 'drivers/QcaBluetooth'
wifi = (root / 'package/WifiAwdl.cpp').read_text()
bt = (root / 'package/BluetoothProbe.cpp').read_text()


def between(source, start, stop):
    pos = source.index(start)
    return source[pos:source.index(stop, pos)]


model = r'''
#include <cassert>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <initializer_list>
#include "nw_abi.h"
#include "qbt_internal.h"
#include "qbt_geni.h"

''' + between(bt, '#include "ShengPenBle.h"', '\n#endif').replace('weak_import', 'weak') + r'''
static bool dockKnown;
static const uint8_t dockAddress[] = {1, 2, 3, 4, 5, 6};
extern "C" int sheng_pen_ble_adv_target(uint8_t *address, uint32_t *index) {
    if (!dockKnown) return 0;
    memcpy(address, dockAddress, sizeof dockAddress);
    *index = 0;
    return 1;
}
static void penBoot(int e, int argument) {
    auto PE_parse_boot_argn = [argument](const char *name, unsigned *value, size_t size) {
        assert(!strcmp(name, "touch-pen") && size == sizeof *value);
        if (argument < 0) return false;
        *value = (unsigned)argument;
        return true;
    };
''' + between(bt, '    gPenBle = {};', '\n#endif') + r'''
}

static bool gStationReady;
static unsigned snapshots;
static nw_wifi_status station;
extern "C" void nw_wifi_status_get(nw_wifi_status *out) { ++snapshots; *out = station; }
''' + between(wifi, 'extern "C" int sheng_wifi_sta_2ghz(', 'extern "C" void sheng_wifi_awdl_sleep_quiesce') + r'''
static int (*stationProbe)() = sheng_wifi_sta_2ghz;
#define sheng_wifi_sta_2ghz stationProbe

static qbt controller;
static struct {
    qbt *core;
    qbt_geni geni;
    bool sta_coex, powered, gated, clocked, sleep_quiesced, sleep_gated_by_us, service;
    uint32_t awdl_coex_want, sleep_acked, sleep_seq;
} bt;
static int stopError, resumeError, voteError;
static unsigned clocksOff, unmasked, writes;
static bool allowGate;
static void irqMask(void *, bool masked) { if (!masked) ++unmasked; }
static void uwr(void *, uint32_t, uint32_t) {
    assert(bt.clocked && bt.geni.state == QBT_GENI_STOPPED);
    ++writes;
}
static bool serialClock(bool on) {
    assert(!on && bt.geni.state == QBT_GENI_STOPPED);
    ++clocksOff;
    if (allowGate) bt.clocked = false;
    return allowGate;
}
static int quiesce() {
    if (!stopError) bt.geni.state = QBT_GENI_STOPPED;
    return stopError;
}
extern "C" int qbt_geni_resume(qbt_geni *g) {
    assert(g->state == QBT_GENI_STOPPED && bt.clocked);
    if (resumeError) return resumeError;
    g->state = QBT_GENI_RUN;
    irqMask(nullptr, false);
    return 0;
}
static int clockVote(void *, bool on) {
    if (!on) {
        if (voteError) return voteError;
        assert(!quiesce() && serialClock(false));
        bt.gated = true;
        return 0;
    }
    if (resumeError) return resumeError;
    bt.clocked = true;
    bt.gated = false;
    return qbt_geni_resume(&bt.geni);
}
''' + between(bt, 'void setServiceOnWorker(', 'int powerOff()') + between(
    bt, 'void syncRadioCoex(', '#if defined(XNU_TARGET_OS_OSX)') + r'''
static void reset() {
    controller = {};
    controller.info.state = 2;
    gPenBle = {};
    bt = {};
    bt.core = &controller;
    setServiceOnWorker(true);
    bt.powered = bt.clocked = true;
    bt.geni.state = QBT_GENI_RUN;
    bt.sleep_seq = 8;
    allowGate = true;
    stopError = resumeError = voteError = 0;
    clocksOff = unmasked = writes = 0;
}
static void penSession() {
    reset();
    for (int error : {0, -EIO}) {
        for (int mode = -1; mode <= 7; ++mode) {
            gPenBle.connected = gPenBle.enabled = 1;
            gPenBle.handle = 7;
            penBoot(error, mode);
            assert(!gPenBle.connected && !gPenBle.handle);
            assert(gPenBle.enabled == unsigned(!error && mode >= 1 && mode <= 6));
        }
    }
    penBoot(0, 4);
    controller.ops.receive = [](void *, const uint8_t *, size_t n) { return n; };
    uint8_t link[22] = {4,0x3e,19,1,0,7,0,0,0};
    memcpy(link + 9, dockAddress, 6);
    const uint8_t request[] = {4,0x3e,11,6,7,0,6,0,24,0,0,0,100,0};
    auto send = [](const auto &packet) {
        assert(qbt_receive(&controller, packet, sizeof packet) == sizeof packet);
    };
    dockKnown = false;
    uint8_t scan[33] = {4,0x3e,30,2,1,4,0};
    memcpy(scan + 7, dockAddress, 6);
    scan[13] = 18; scan[14] = 17; scan[15] = 9;
    memcpy(scan + 16, "Xiaomi Focus Pen", 16);
    send(scan);
    send(link);
    assert(gPenBle.connected && gPenBle.rewritten == 1);
    sleepQuiesceOnWorker();
    sleepResumeOnWorker();
    send(request);
    assert(bt.service && gPenBle.adjusted == 1 && controller.wifi_coex);
    // A quick tty reopen can skip a complete power cycle.
    setServiceOnWorker(false);
    assert(!bt.service && !controller.service && !gPenBle.connected && !gPenBle.cache.next_slot);
    setServiceOnWorker(true);
    send(link);
    send(request);
    assert(!gPenBle.connected && gPenBle.adjusted == 1);
    dockKnown = true;
    send(link);
    send(request);
    assert(gPenBle.connected && gPenBle.adjusted == 2);
    const uint8_t hciReset[] = {4,14,4,1,3,12,0};
    send(hciReset);
    send(request);
    assert(!gPenBle.connected && gPenBle.enabled && gPenBle.adjusted == 2);
    puts("PASS: pen boot modes, discovery, UART sleep, service reopen, dock reconnect and HCI reset");
}
int main() {
    reset();
    station.state = NW_STA_UP;
    station.freq_mhz = 2437;
    syncRadioCoex(true);
    assert(!controller.wifi_coex && !snapshots);
    gStationReady = true;
    const uint8_t scan[] = {1,0x41,0x20,8,1,0,1,1,48,0,48,0};
    unsigned cases = 0;
    for (unsigned state = NW_STA_OFF; state <= NW_STA_UP; ++state) {
        for (unsigned freq : {0u, 2400u, 2412u, 2437u, 2484u, 2485u, 5180u, 5955u}) {
            for (unsigned awdl = 0; awdl <= 1; ++awdl) {
                reset();
                station.state = state;
                station.freq_mhz = freq;
                bt.awdl_coex_want = awdl;
                const bool inBand = state == NW_STA_UP && (freq == 2412 || freq == 2437 || freq == 2484);
                const bool wanted = awdl || inBand;
                syncRadioCoex(true);
                assert(controller.wifi_coex == wanted);
                // qbt_boot clears the core but leaves the board inputs untouched.
                controller = {};
                controller.info.state = 2;
                qbt_set_service(&controller, true);
                syncRadioCoex(false);
                assert(controller.wifi_coex == wanted);
                assert(qbt_transmit(&controller, scan, sizeof scan) == 0);
                assert(controller.tx[10] == (wanted ? 16 : 48));
                assert(controller.stats.coex_clamps == unsigned(wanted));
                bt.awdl_coex_want = 0;
                syncRadioCoex(false);
                assert(controller.wifi_coex == inBand);
                assert(controller.stats.coex_restores == unsigned(awdl && !inBand));
                station.state = NW_STA_IDLE;
                syncRadioCoex(true);
                syncRadioCoex(true);
                assert(!controller.wifi_coex && controller.stats.coex_restores == unsigned(wanted));
                if (wanted) assert(controller.coex_pending_len == sizeof scan &&
                                    !memcmp(controller.coex_pending, scan, sizeof scan));
                ++cases;
            }
        }
    }
    stationProbe = nullptr;
    syncRadioCoex(true);
    assert(!controller.wifi_coex);
#undef sheng_wifi_sta_2ghz
    stationProbe = sheng_wifi_sta_2ghz;
    station.state = NW_STA_UP;
    station.freq_mhz = 2412;
    for (unsigned scenario = 0; scenario < 8; ++scenario) {
        reset();
        if (scenario) voteError = -EBUSY;
        if (scenario == 2 || scenario == 5) allowGate = false;
        if (scenario == 3) stopError = -ETIMEDOUT;
        if (scenario == 4 || scenario == 5) resumeError = -EIO;
        if (scenario == 6) bt.geni.state = QBT_GENI_CANCEL;
        if (scenario == 7) bt.geni.state = QBT_GENI_FAILED;
        sleepQuiesceOnWorker();
        sleepQuiesceOnWorker();
        assert(bt.sleep_acked == 8 && bt.sleep_quiesced);
        const bool stopped = scenario != 3 && scenario < 6;
        assert(clocksOff == unsigned(stopped));
        assert(writes == unsigned(stopped && scenario));
        sleepResumeOnWorker();
        sleepResumeOnWorker();
        assert(!bt.sleep_quiesced && !bt.sleep_gated_by_us);
        if (scenario >= 4) {
            assert(!unmasked && controller.info.state == 3 && controller.info.error == -EIO);
        } else {
            assert(bt.clocked && !bt.gated && unmasked == 1 && controller.wifi_coex);
        }
    }
    reset();
    bt.gated = true;
    bt.clocked = false;
    sleepQuiesceOnWorker();
    sleepResumeOnWorker();
    assert(bt.gated && !bt.clocked && !clocksOff && !unmasked);
    penSession();
    printf("PASS: %u station/AWDL and controller-reset cases, 9 UART sleep/wake paths\n", cases);
}
'''

flags = ['-O1', '-g', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
         '-fno-sanitize-recover=all', '-I' + str(qca / 'include'), '-I' + str(qca / 'src'),
         '-I' + str(root / 'drivers/Ath12kWifi/include')]
with tempfile.TemporaryDirectory() as tmp:
    obj = Path(tmp) / 'core.o'
    exe = Path(tmp) / 'model'
    stage = runpy.run_path(str(root / 'scripts/build-qca-bluetooth.py'))['stage_pen_events']
    core = stage(qca / 'src/qbt_core.c', Path(tmp))
    subprocess.run(['clang', '-std=c11', *flags, '-c', core, '-o', obj], check=True)
    subprocess.run(['clang++', '-std=c++17', *flags, '-DXNU_TARGET_OS_OSX=1', '-I' + str(root / 'package'),
                    obj, '-x', 'c++', '-', '-o', exe],
                   input=model, text=True, check=True)
    subprocess.run([exe], check=True, timeout=15)
    subprocess.run(['clang', '-std=c11', *flags, qca / 'src/qbt_core.c',
                    qca / 'tests/coex_test.c', '-o', exe], check=True)
    subprocess.run([exe], check=True, timeout=15)
