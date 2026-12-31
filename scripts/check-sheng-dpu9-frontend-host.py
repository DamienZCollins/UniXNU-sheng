#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the pinned GOP swap tests and the sheng video, cursor and wake cases."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from sheng_dpu9_frontend import INPUTS, OUTPUTS, stage_frontend

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DISPLAY = ROOT / 'package/display'
TESTS = ROOT / 'package/tests'


def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f'Unexpected public test fixture near {old!r}')
    return text.replace(old, new)


def check_staging(gop, target):
    original = {name: (gop / name).read_bytes() for name in INPUTS}
    stage_frontend(gop, DISPLAY, target)
    staged = {name: (target / name).read_bytes() for name in OUTPUTS}
    source = target.parent / 'changed'
    source.mkdir()
    for name, data in original.items():
        (source / name).write_bytes(data)
    for name, data in original.items():
        (source / name).write_bytes(data + b'\n')
        try:
            stage_frontend(source, DISPLAY, target)
        except ValueError as exc:
            assert name in str(exc)
        else:
            raise AssertionError(f'Accepted a changed {name}')
        (source / name).write_bytes(data)
    try:
        stage_frontend(source, DISPLAY, source)
    except ValueError:
        pass
    else:
        raise AssertionError('Allowed writing into the shared driver')
    assert all((target / key).read_bytes() == staged[key] for key in OUTPUTS)
    assert all((gop / key).read_bytes() == data for key, data in original.items())
    print('PASS isolated sheng staging and changed input refusal', flush=True)


def run_cadence(target):
    source = (target / 'NativeLegacyDisplay.cpp').read_text()
    start = source.index('    bool getRefreshAttributes(uint64_t *words,bool fixed) override')
    method = source[start:source.index('\n    }', start) + 6]
    unit = r'''
#include <cassert>
#include <cstdint>
struct IOMobileFramebufferLegacy {
    virtual bool getRefreshAttributes(uint64_t *,bool) { return true; }
};
struct Test : IOMobileFramebufferLegacy {
    bool primary=true, directOn=true, vsyncTimer=true, gopHwVblank=true, panelPowerOff=false;
    bool asleep=false, refuse=false;
    unsigned vsyncHz=120, reports=0;
    uint64_t vsyncInterval=8333333, vsyncNext=1, vsyncPllAnchor=2, measuredPeriod=3, lastConfirmedLatchAbs=4;
    struct { int n; void reset(){ ++n; } } periodEst{};
    bool systemSleepingNow() { return asleep; }
    bool native_legacy_set_refresh_properties(void *) { ++reports; return !refuse; }
    void native_legacy_vsync_observed(unsigned, unsigned) {}
    unsigned native_legacy_refresh_hz() { return 120; }
    void PE_parse_boot_argn(const char *, unsigned *, unsigned) {}
    void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *ticks) { *ticks=ns; }
    uint64_t mach_absolute_time() { return 123; }
#include "ShengPanelCadence.inc"
''' + method + r'''
};
int main() {
    Test d;
    assert(!d.setShengCadence(90));
    d.gopHwVblank=false; assert(!d.setShengCadence(60)); d.gopHwVblank=true;
    d.asleep=true; assert(!d.setShengCadence(60)); d.asleep=false;
    d.panelPowerOff=true; assert(!d.setShengCadence(60)); d.panelPowerOff=false;
    assert(!d.reports && !d.shengCadence);
    d.refuse=true; assert(!d.setShengCadence(60));
    assert(d.reports==2 && d.vsyncHz==120 && !d.shengCadence && !d.periodEst.n);
    d.refuse=false;
    for (unsigned hz : {60u,120u,60u}) {
        assert(d.setShengCadence(hz) && d.vsyncHz==hz && d.shengCadence==hz);
        assert(d.vsyncInterval==1000000000ull/hz && d.vsyncNext==d.vsyncInterval+123);
        assert(!d.vsyncPllAnchor && !d.measuredPeriod && !d.lastConfirmedLatchAbs);
        uint64_t words[4]={};
        assert(d.getRefreshAttributes(words,false) && words[0]==(1ull<<32)/hz);
        assert(words[0]==words[2] && words[1]==words[3]);
    }
    assert(d.periodEst.n==3 && d.reports==5);
    assert(d.setShengCadence(60) && d.periodEst.n==3 && d.reports==5);
}
'''
    exe = target / 'cadence'
    subprocess.run([os.environ.get('CXX', 'clang++'), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                    '-include', 'initializer_list', '-fsanitize=address,undefined', '-I', target,
                    '-x', 'c++', '-', '-o', exe], input=unit, text=True, check=True)
    subprocess.run([exe], check=True)
    print('PASS paired cadence, fixed refresh intervals, refusal and restore', flush=True)


def run_layers(gop, target):
    tests = target / 'Test'
    tests.mkdir()
    shutil.copyfile(gop / 'Test/test_dpu_backend.cpp', tests / 'test_dpu_backend.cpp')
    for source in [TESTS / 'sheng_dpu9_layers_host.cpp', tests / 'test_dpu_backend.cpp']:
        exe = target / source.stem
        subprocess.run([os.environ.get('CXX', 'clang++'), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                        '-Wno-pointer-bool-conversion', '-Wno-tautological-pointer-compare',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-O1', '-g',
                        '-I', target, source, '-o', exe], check=True)
        subprocess.run([exe], check=True)


def run_swaps(gop, target):
    # Use the existing display, queue, latch and producer mocks. Extend only
    # the test doubles and add board cases after the public assertions.
    for header in gop.glob('*.h'):
        if header.name not in OUTPUTS:
            shutil.copyfile(header, target / header.name)
    source = (gop / 'Test/check-multilayer.py').read_text()
    # The stock source checks also cover methods kept in the board includes.
    source = once(source, 'text = source.read_text()', '''text = source.read_text()
for inc in repo.glob('ShengDpu9*.inc'):
    text = text.replace(f'#include "{inc.name}"', inc.read_text())''')
    source = once(source, 'struct IOMemoryDescriptor : OSObject {', '''
#include "ShengDpu9Motion.h"
enum { kIOMemoryRemote = 1, kIOMemoryIncoherentIOStore = 2 };
static uint64_t splitSample;
extern "C" uint64_t native_dpu_wake_counters(const NativeDpuBackendOps *) { return splitSample; }
static volatile uint64_t native_legacy_video_store[8];
static volatile uint32_t native_legacy_plane_stats[28];
struct IOMemoryDescriptor : OSObject {
    unsigned flags = 0, calls = 0, failAt = 0;
    uint64_t stored = 0, first = 0, last = 0;
    void (*onStore)() = nullptr;
    unsigned getFlags() const { return flags; }
    IOReturn performOperation(unsigned op, uint64_t off, uint64_t n) {
        assert(prepared && op == kIOMemoryIncoherentIOStore && n && n <= 4096 - (off & 4095));
        assert(off + n <= len);
        if (!calls) first = off;
        if (++calls == failAt) return -1;
        stored += n;
        last = off + n;
        if (onStore) onStore();
        return kIOReturnSuccess;
    }''')
    source = once(source, 'static bool nativeReadSurfaceVideo(OSObject *, uint32_t, const native_dpu::Geometry &, native_dpu::VideoInfo &) { return false; }', '''
static bool nativeReadSurfaceVideo(OSObject *obj, uint32_t format, const native_dpu::Geometry &geom,
                                   native_dpu::VideoInfo &out) {
    auto *s = static_cast<FakeSurface *>(obj);
    const uint64_t row = s->stride, plane = row * s->h, elem = row / s->w;
    const native_dpu::VideoPlane p[2] = {{0,row,s->w,s->h,elem,plane},
                                       {plane,row,s->w/2,s->h/2,elem*2,plane/2}};
    return native_dpu::validateVideo(format, geom, p, s->alloc, 709, out);
}''')
    source = once(source, '    /* Cleanup allocated mock slots cleanly for LeakSanitizer. */',
                  '    #include "sheng_dpu9_frontend_host.inc"\n    /* Cleanup allocated mock slots cleanly for LeakSanitizer. */')
    shutil.copyfile(TESTS / 'sheng_dpu9_frontend_host.inc', target / 'sheng_dpu9_frontend_host.inc')
    script = target / 'swaps.py'
    script.write_text(source)
    subprocess.run([sys.executable, script, target / 'NativeLegacyDisplay.cpp'], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gop', type=Path, default=ROOT.parent / 'UniXNU/drivers/GopFramebuffer')
    parser.add_argument('--kit', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='sheng-dpu9-host-') as tmp:
        target = Path(tmp) / 'frontend'
        check_staging(args.gop, target)
        run_cadence(target)
        run_layers(args.gop, target)
        run_swaps(args.gop, target)
        backend = [sys.executable, HERE / 'check-dpu9-backend-host.py', '--gop', target]
        if args.kit:
            backend.extend(['--kit', args.kit])
        subprocess.run(backend, check=True)


if __name__ == '__main__':
    main()
