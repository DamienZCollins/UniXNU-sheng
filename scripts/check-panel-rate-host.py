#!/usr/bin/env python3
"""Host tests of the panel's 60 Hz mode: package/ShengPanelRate.h with package/tests/panel_rate_host.c, then the wiring that keeps the
switch apart from flips and standby and off without its boot argument."""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'package'


def fail(message):
    raise SystemExit(f'FAIL: {message}')


def body(source, start):
    at = source.index(start)
    return source[at:source.index('\n}\n', at)]


with tempfile.TemporaryDirectory() as tmp:
    for compiler, extra in (('cc', ['-std=c11']), ('c++', ['-x', 'c++', '-std=c++17'])):
        exe = Path(tmp) / f'panel-rate-host-{compiler}'
        subprocess.run([compiler, *extra, '-Wall', '-Wextra', '-Werror', '-O1', '-g', '-fsanitize=address,undefined',
                        str(PACKAGE / 'tests/panel_rate_host.c'), '-o', str(exe)], check=True)
        result = subprocess.run([str(exe)], capture_output=True, text=True)
        sys.stderr.write(result.stderr)
        if result.returncode != 0:
            fail(f'panel rate host tests ({compiler})')
        print(f'{compiler}: {result.stdout.strip()}')

rate = (PACKAGE / 'ShengPanelRate.cpp').read_text()
probe = body(rate, 'extern "C" void sheng_panel_rate_probe(')
if not probe.index('PE_parse_boot_argn("panel-hz"') < probe.index('return;') < probe.index('IOMallocZero'):
    fail('without an explicit rate policy nothing may be allocated')
if 'vsync != 60' not in probe:
    fail('panel-hz needs clients paced at 60 Hz')
if '->flips' in rate or 'sheng_panel_rate_flip_lock' in rate:
    fail('do not add another lock to the compositor')

# Run the production probe with an allocator and thread launcher that can fail.
startup = r'''
#include <cassert>
#include <cstdlib>
#include <cstring>
#include <cstdint>
using IOLock = int;
using thread_t = int *;
struct PanelRate { IOLock *lock; uint32_t want; struct { uint32_t want_hz; } shown; bool adaptive; };
static PanelRate *volatile gRate;
static unsigned panel, vsync, automatic, failure, allocations, launches;
static bool paired;
static bool sheng_dpu9_cadence_supported() { return paired; }
static int lock, threadHandle;
#define IOLog(...) ((void)0)
static int PE_parse_boot_argn(const char *key, unsigned *out, size_t) {
    *out = !strcmp(key, "panel-auto") ? automatic : strcmp(key, "vsync") ? panel : vsync;
    return *out != 0;
}
static void *IOMallocZero(size_t sz) { if (failure == 1) return nullptr; ++allocations; return calloc(1, sz); }
static void IOFree(void *g, size_t) { assert(allocations); --allocations; free(g); }
static IOLock *IOLockAlloc() { if (failure == 2) return nullptr; ++allocations; return &lock; }
static void IOLockFree(IOLock *l) { assert(l == &lock && allocations); --allocations; }
static void rateThread() {}
enum { KERN_SUCCESS = 0 };
static int kernel_thread_start(void(*)(), PanelRate *g, thread_t *thread) {
    assert(!gRate && g->lock && g->want == panel); ++launches;
    *thread = &threadHandle;
    return failure == 3 ? 1 : KERN_SUCCESS;
}
static void thread_deallocate(thread_t t) { assert(t == &threadHandle); }
''' + probe + r'''
}
int main() {
    sheng_panel_rate_probe();
    vsync = 120; panel = 60; sheng_panel_rate_probe();
    assert(!allocations && !launches && !gRate);
    vsync = 60;
    for (failure = 1; failure <= 3; ++failure) {
        sheng_panel_rate_probe();
        assert(!allocations && !gRate);
    }
    failure = 0;
    sheng_panel_rate_probe(); sheng_panel_rate_probe();
    assert(gRate && gRate->shown.want_hz == 60 && launches == 2 && allocations == 2);
    IOLockFree(gRate->lock); IOFree(gRate, sizeof(PanelRate)); gRate = nullptr;
    automatic = 1; vsync = 120;
    sheng_panel_rate_probe(); /* conflicting boot arguments */
    assert(!gRate && !allocations);
    panel = 0;
    sheng_panel_rate_probe(); /* no work-loop cadence bridge */
    assert(!gRate && !allocations);
    paired = true; vsync = 60;
    sheng_panel_rate_probe();
    assert(!gRate && !allocations);
    vsync = 120;
    sheng_panel_rate_probe();
    assert(gRate && gRate->adaptive && gRate->want == 0 && allocations == 2);
    IOLockFree(gRate->lock); IOFree(gRate, sizeof(PanelRate)); gRate = nullptr;
}
'''
with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / 'startup'
    subprocess.run(['c++', '-x', 'c++', '-std=c++17', '-Wall', '-Wextra', '-Werror',
                    '-O1', '-fsanitize=address,undefined', '-', '-o', str(exe)], text=True, input=startup, check=True)
    subprocess.run([str(exe)], check=True)

standby = (PACKAGE / 'ShengDisplayStandby.cpp').read_text()
live = body(standby, 'extern "C" int sheng_display_live_enter(')
for marker in ('SHENG_DISP_STATE_AWAKE', '!st->clocksGated', '!st->inSystemSleep', 'sheng_system_sleeping', 'sheng_disp_mmio_clocks_ready',
               'SHENG_DISP_CC_MDP_CBCR'):
    if marker not in live:
        fail(f'sheng_display_live_enter() does not check {marker}')
for name in ('extern "C" void sheng_display_standby_wake_async(', 'extern "C" void sheng_ext_vblank_enable(', 'void standbyWorkerThread('):
    if 'sheng_panel_rate_recheck();' not in body(standby, name):
        fail(f'{name} does not have the panel rate checked again')
if 'sheng_panel_rate_probe();' not in body(standby, 'extern "C" void sheng_display_standby_probe('):
    fail('the panel rate probe does not run')

backend = (PACKAGE / 'ShengDpu9Backend.cpp').read_text()
flushes = ('sm8550_dpu9::kCtlFlush, ', 'programCtl0Mixers(')   # a write of the register, and the function that ends in one
# The four-layer DPU also flushes on stop and DMA4/5 hand-off. All share the same hardware lock.
held = [body(backend, name) for name in (
    'static bool dpu9PresentWithBackground(', 'static bool dpu9Blank(', 'static void dpu9Stop(',
    'bool sheng_dpu9_release_dma45(', 'static bool dpu9RunDeferredStop(Dpu9State *', 'static bool dpu9PollLatched(')]
for text in held:
    ops = [text.index(f) for f in (*flushes, 'pollDeferredDetachLocked(') if f in text]
    if not ops or 'hwLock();' not in text or text.index('hwLock();') > min(ops):
        fail(f'{text.splitlines()[0]} needs hwLock before programming the panel')
for flush in (*flushes, 'pollDeferredDetachLocked('):
    sections = [*held, body(backend, 'static void programCtl0Mixers('),
                body(backend, 'static bool pollDeferredDetachLocked(')]
    if backend.count(flush) != sum(text.count(flush) for text in sections):
        fail('unaccounted CTL 0 flush or deferred detach')

# Use the actual gate and standby wrappers, including every contended and refused transition.
unit = r'''
#include <cassert>
#include <cstdio>
struct State {
    bool started, blanked, blankPendingClear, stopPendingClear, stopNeedsDetach;
    unsigned pendingFlushMask;
    bool dma45DetachPending;
    struct { bool pending; } video;
} gDpu9{};
bool idle, live, locked, busy, have;
int hw;
int *gDpu9HwLock;
bool IOLockTryLock(int *lock) {
    assert(live && !locked && lock == &hw && have);
    locked = !busy; return locked;
}
void hwUnlock() { assert(locked && live); locked = false; }
int sheng_display_live_enter() { assert(!live); live = !idle; return live; }
void sheng_display_live_leave() { assert(live && !locked); live = false; }
'''
for source, marker in ((backend, 'bool sheng_dpu9_panel_try_enter(void) {'),
                       (backend, 'void sheng_dpu9_panel_leave(void) {'),
                       (rate, 'int enter(void *, int exclusive) {'),
                       (rate, 'void leave(void *, int exclusive) {')):
    unit += body(source, marker) + '\n}\n'
unit += r'''
int main() {
    unsigned attempts = 0;
    for (unsigned bits = 0; bits < 2048; ++bits) {
        idle = bits & 1;
        busy = bits & 2;
        have = !(bits & 4);
        gDpu9HwLock = have ? &hw : nullptr;
        gDpu9 = {!(bits & 8), !!(bits & 16), !!(bits & 32), !!(bits & 64),
                 !!(bits & 128), (bits & 256) ? 2u : 0u, !!(bits & 512), {!!(bits & 1024)}};
        for (int exclusive = 0; exclusive <= 1; ++exclusive) {
            const bool ok = enter(nullptr, exclusive) == 0;
            assert(ok == (exclusive ? bits == 0 : !idle));
            assert(live == ok && locked == (exclusive && ok));
            if (ok) leave(nullptr, exclusive);
            assert(!live && !locked);
            ++attempts;
        }
    }
    std::printf("PASS: %u panel / DPU gate transitions\n", attempts);
}
'''
with tempfile.TemporaryDirectory() as tmp:
    src, exe = Path(tmp) / 'gate.cpp', Path(tmp) / 'gate'
    src.write_text(unit)
    subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-O1',
                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                    str(src), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True)

export = (PACKAGE / 'BootDiagExport.c').read_text()
if 'unixnu_panel_hz, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,' not in export:
    fail('kern.unixnu_panel_hz must be root-only')
builder = (ROOT / 'scripts/build-gop-legacy-display-27.py').read_text()
for marker in ("('ShengPanelRate', ())", "'ShengPanelRate.cpp', 'ShengPanelRate.h'"):
    if marker not in builder:
        fail(f'build-gop-legacy-display-27.py missing {marker}')
print('PASS: panel rate host tests and wiring')
