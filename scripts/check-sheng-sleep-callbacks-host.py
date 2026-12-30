#!/usr/bin/env python3
"""Exercise real board power-request, wake and display readiness code without MMIO."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
package = root / 'package'
bt = (package / 'BluetoothProbe.cpp').read_text()
display = (package / 'ShengDisplayStandby.cpp').read_text()


def between(text, first, following):
    start = text.index(first)
    end = text.index(following, start)
    return text[start:end]


unit = r'''
#include <cassert>
#include <cstdint>
#include <cerrno>
#include <cstdio>
struct State {
    uint32_t pending, power_request, sleep_requested;
    bool powered, sleep_quiesced, sleep_gated_by_us;
} bt{};
using event_t = void *;
constexpr int THREAD_UNINT = 0, THREAD_AWAKENED = 1, THREAD_CONTINUE_NULL = 2;
static unsigned waits, blocks, clears, wakes, off_calls, replies;
static bool enabled_result, inject_request;
static int result, off_error;
static void thread_wakeup(event_t) { ++wakes; }
static int current_thread() { return 0; }
static void clear_wait(int, int) { ++clears; }
static void thread_block(int) { ++blocks; }
static void nanoseconds_to_absolutetime(uint64_t n, uint64_t *d) { *d = n; }
static void assert_wait_deadline(event_t, int, uint64_t) { ++waits; }
static int requestPower(void *, bool);
static void assert_wait(event_t, int) {
    ++waits;
    if (inject_request) {
        inject_request = false;
        assert(requestPower(nullptr, true) == 0);
    }
}
static int powerOff() { ++off_calls; bt.powered = false; return off_error; }
static void powerResult(bool on, int error) { ++replies; enabled_result = on; result = error; }
static void sleepQuiesceOnWorker() { bt.sleep_quiesced = true; }
''' + between(bt, 'void wake(void *)', 'uint32_t urd(') + between(bt, 'int requestPower(', 'void powerResult(')
unit += '''
static void iteration() {
    int e = 0;
    do {
''' + between(bt, '        if (__atomic_load_n(&bt.sleep_requested,', '        if (bt.sleep_quiesced) sleepResumeOnWorker();') + '''
    } while (false);
}
static unsigned gMmioReady, gStandbyWaitNeeded, sheng_system_sleeping;
''' + between(display, 'extern "C" bool sheng_display_standby_mmio_ready(void) {',
              'extern "C" void sheng_display_standby_sleep_quiesce(void) {')
unit += r'''
int main() {
    bt.sleep_requested = 1;
    bt.powered = bt.sleep_gated_by_us = true;
    assert(requestPower(nullptr, true) == 0);
    assert(requestPower(nullptr, false) == EBUSY);
    iteration();
    assert(replies == 1 && enabled_result && result == 0 && !off_calls);
    assert(bt.sleep_quiesced && bt.sleep_gated_by_us && !bt.power_request && !blocks && !waits);
    assert(requestPower(nullptr, false) == 0);
    iteration();
    assert(replies == 2 && !enabled_result && !result && off_calls == 1 && !bt.sleep_gated_by_us);
    assert(!bt.powered && !bt.power_request && !blocks && !waits);
    inject_request = true;
    iteration();
    assert(bt.power_request == 1 && waits == 1 && clears == 1 && !blocks && replies == 2);
    iteration();
    assert(replies == 3 && result == -EAGAIN && enabled_result && !bt.power_request);
    assert(!bt.powered && blocks == 1 && waits == 2 && off_calls == 1);
    off_error = -EIO;
    assert(requestPower(nullptr, false) == 0);
    iteration();
    assert(replies == 4 && !enabled_result && result == -EIO && off_calls == 2 && wakes == 4);
    for (unsigned bits = 0; bits < 8; ++bits) {
        gMmioReady = bits & 1u;
        sheng_system_sleeping = (bits >> 1) & 1u;
        gStandbyWaitNeeded = (bits >> 2) & 1u;
        const bool allowed = bits == 1 || bits == 3 || bits == 5;
        assert(sheng_display_standby_mmio_ready() == allowed);
    }
    puts("PASS: quiesced Bluetooth request and wake ordering, eight display MMIO readiness states");
}
'''
with tempfile.TemporaryDirectory() as tmp:
    src, exe = Path(tmp) / 'sleep.cpp', Path(tmp) / 'sleep'
    src.write_text(unit)
    subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-O1', '-g',
                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all', str(src), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
