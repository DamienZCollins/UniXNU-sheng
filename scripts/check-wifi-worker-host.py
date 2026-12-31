#!/usr/bin/env python3
"""Verify the isolated WifiProbe worker step, clock publication and attachment retry policy."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess

source = (Path(__file__).resolve().parents[1] / 'package/WifiProbe.cpp').read_text()
net = source[source.index('uint64_t lastCompletedStepNs;'):source.index('// ---- the endpoint')]
policy = source.index('// Only macOS uses an external controller')
attempts = source[source.index('#if defined(XNU_TARGET_OS_OSX)', policy):source.index('// The loop runs on interrupts once')]
begin = source.index('const uint64_t began = pNowNs();\n        const int busy = nw_wifi_step();')
step = source[begin:source.index('if (!busy)', begin)]

unit = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
struct nw_wifi_status {uint8_t mac[6];};
static void nw_wifi_status_get(nw_wifi_status* s) {*s={};}
static unsigned calls, fail, awdl, meta, errors;
static uint64_t stamp,lastCall;
static uint64_t pNowNs(){ return stamp; }
static void native_wifi_logf(int,const char*,...){errors++;}
static bool sheng_wifi_net_start(const uint8_t*) {
  assert(!calls || stamp-lastCall>=1000000000ull); lastCall=stamp;
  return ++calls>fail;
}
static void (*sheng_wifi_awdl_start)(const uint8_t*)=[](const uint8_t*){awdl++;};
static struct {int stage;} nw_wifi_stats;
struct OSMetaClass {
  static void *preModLoad(const char*) {return &meta;}
  static int postModLoad(void *) {return 0;}
};
struct { const char *name; } g_kernel_kmod_info;
using OSReturn=int;
void native_wifi_net_static_init() {++meta;}
namespace {
''' + net + r'''
}
uint64_t previous;
int nw_wifi_step() { assert(sheng_wifi_completed_step_ns() == previous); return 0; }
void sheng_wifi_drain_step() { assert(sheng_wifi_completed_step_ns() == previous); previous = stamp; }
void exercise(unsigned failures){
  stamp=0; lastCall=0; previous=0; lastCompletedStepNs=0;
  calls=errors=meta=awdl=0; fail=failures;
  uint64_t activeNs=0,rounds=0,longestStep=0;
''' + attempts + r'''
  for(unsigned i=0;i<142;i++) {
    stamp=250000000ull*i;
    nw_wifi_stats.stage=i<6?3:4;
''' + step + r'''
    (void)busy;
    assert(sheng_wifi_completed_step_ns()==stamp && previous==stamp);
    if (i<6) assert(!calls);
  }
  assert(rounds==142 && activeNs==0);
  const unsigned max=XNU_TARGET_OS_OSX?31:1;
  assert(calls==(failures>=max?max:failures+1));
  assert(awdl==(XNU_TARGET_OS_OSX && failures<max?1u:0u));
  assert(meta==(XNU_TARGET_OS_OSX?0u:1u));
  assert(errors==(failures>=max?1u:0u));
}
int main() {
    (void)g_kernel_kmod_info;
    (void)sheng_wifi_awdl_start;
    for (unsigned i = 0; i < 34; ++i) exercise(i);
    printf("PASS WifiProbe macOS=%d, 34 attachment scenarios, retry spacing and callback barrier\n", XNU_TARGET_OS_OSX);
}
'''
with TemporaryDirectory() as root:
    exe = Path(root) / 'wifi-probe'
    for kind in (0, 1):
        subprocess.run(['clang++', '-x', 'c++', '-std=c++17', '-Wall', '-Werror', '-Wextra', '-O1', '-g',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                        f'-DXNU_TARGET_OS_OSX={kind}', '-', '-o', exe], text=True, input=unit, check=True)
        subprocess.run([exe], check=True, timeout=20)
