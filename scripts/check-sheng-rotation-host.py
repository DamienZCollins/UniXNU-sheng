#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the rotation policy, coordinates and real QRTR/ALS C implementation."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'package'
AGENT = ROOT / 'tools/sheng-rotation'

def function(source, signature):
    start = source.index(signature)
    end = source.index('{', start) + 1
    depth = 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


def check_als_lifetime(work):
    src = (PKG / 'ShengAlsHidService.cpp').read_text()
    code = r'''
#include <atomic>
#include <cassert>
#include <cstdint>
#include <mutex>
#include <thread>
using IOLock=std::mutex;
IOLock *IOLockAlloc() { return new IOLock; }
void IOLockFree(IOLock *l) { delete l; }
void IOLockLock(IOLock *l) { l->lock(); }
void IOLockUnlock(IOLock *l) { l->unlock(); }
volatile int32_t native_als_hid_stats[8];
static int releases, cancelled;
int sheng_rotation_request(unsigned n) { assert(!n); ++cancelled; return 1; }
int sheng_ambient_request(unsigned n) { assert(!n); return 1; }
struct Timer {
    bool stopped=false;
    void setTimeoutUS(unsigned n) { assert(n==1 && !stopped); }
    void cancelTimeout() { assert(!stopped); stopped=true; }
    void release() { assert(stopped); ++releases; }
};
struct Loop { void removeEventSource(Timer *t) { assert(t->stopped); } };
class ShengAlsHidService;
static ShengAlsHidService *volatile gAlsHidService = nullptr;
static IOLock *gAlsRegistration = nullptr;
''' + function(src, 'static IOLock *alsRegistrationLock()') + r'''
class ShengAlsHidService {
public:
    IOLock state, *stateLock=&state;
    Timer timer, *dispatchTimer=&timer;
    Loop loop, *workLoop=&loop;
    std::atomic<unsigned> refs{1};
    uint32_t pendingMlux=0;
    bool pendingValid=false;
    void retain(){ ++refs; }
    void release(){ assert(refs.fetch_sub(1)>1); }
''' + function(src, 'void unpublish()') + function(src, 'void onLuxSample(') + r'''
};
''' + function(src, 'extern "C" void sheng_als_hid_report_lux(') + r'''
int main() {
    sheng_als_hid_report_lux(3);
    auto *lock=alsRegistrationLock();
    for (unsigned round=0;round<64;++round) {
        ShengAlsHidService s;
        IOLockLock(lock);
        __atomic_store_n(&gAlsHidService,&s,__ATOMIC_RELEASE);
        IOLockUnlock(lock);
        sheng_als_hid_report_lux(42);
        assert(s.pendingValid && s.pendingMlux==42 && s.refs==1);
        IOLockLock(s.stateLock);
        std::thread sender([] { sheng_als_hid_report_lux(84); });
        while (s.refs!=2) std::this_thread::yield();
        std::thread stop([&] { s.unpublish(); });
        while (__atomic_load_n(&gAlsHidService,__ATOMIC_ACQUIRE)) std::this_thread::yield();
        sheng_als_hid_report_lux(126);
        IOLockUnlock(s.stateLock);
        sender.join();
        stop.join();
        s.unpublish();
        assert(s.refs==1 && !s.pendingValid && !s.dispatchTimer && s.timer.stopped);
    }
    assert(releases==64 && cancelled==64);
    IOLockFree(lock);
}
'''
    exe = work / 'als-lifetime'
    subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-O1', '-Wall', '-Wextra', '-Werror',
                    '-pthread', '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                    '-x', 'c++', '-', '-o', exe], input=code, text=True, check=True)
    subprocess.run([exe], timeout=30, check=True)
    print('PASS ALS retained sender, racing stop and idempotent timer teardown')


with tempfile.TemporaryDirectory(prefix='sheng-rotation-') as tmp:
    exe = Path(tmp) / 'rotation'
    subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-O1', '-Wall', '-Wextra', '-Werror',
                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                    '-I', PKG, '-I', AGENT, PKG / 'tests/sheng_rotation_host.c', '-o', exe], check=True)
    subprocess.run([exe], check=True)
    check_als_lifetime(Path(tmp))
subprocess.run([sys.executable, ROOT / 'scripts/check-qsh-als-host.py'], check=True)
subprocess.run([sys.executable, ROOT / 'scripts/check-sheng-display-override.py'], check=True)
subprocess.run(['sh', '-n', AGENT / 'manage.sh'], check=True)
