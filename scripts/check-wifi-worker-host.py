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
gcc = ''.join(line + '\n' for line in source.splitlines() if line.startswith(
    ('constexpr uint32_t kVote8 =', 'constexpr uint32_t kVote8Bits =')))
gcc += source[source.index('bool wifiGccUpdate('):source.index('// Stage 2; the step reached')]

unit = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
struct nw_wifi_status {uint8_t mac[6];};
static void nw_wifi_status_get(nw_wifi_status* s) {*s={};}
static unsigned calls, fail, awdl, awdlFail, meta, errors, attachments;
static uint64_t stamp,lastCall;
static uint64_t pNowNs(){ return stamp; }
static void native_wifi_logf(int level,const char*,...){if (level < 6) errors++;}
static bool sheng_wifi_net_start(const uint8_t*) {
  assert(!calls || stamp-lastCall>=1000000000ull); lastCall=stamp;
  if (++calls <= fail) return false;
  if (!attachments) ++attachments;  // already NetReady on any subsequent call
  return true;
}
static void (*sheng_wifi_awdl_start)(const uint8_t*)=[](const uint8_t*){awdl++;};
static bool (*sheng_wifi_awdl_try_start)(const uint8_t*)=[](const uint8_t*){return ++awdl>awdlFail;};
static struct {int stage;} nw_wifi_stats;
struct OSMetaClass {
  static void *preModLoad(const char*) {return &meta;}
  static int postModLoad(void *) {return 0;}
};
struct { const char *name; } g_kernel_kmod_info;
using OSReturn=int;
void native_wifi_net_static_init() {++meta;}
namespace {
static unsigned votes, reject_vote;
static bool update(volatile uint32_t *reg, uint32_t clear, uint32_t set) {
    if (++votes == reject_vote) return false;
    *reg = (*reg & ~clear) | set;
    return true;
}
static bool (*sm8550_gcc_update32)(volatile uint32_t *, uint32_t, uint32_t) = update;
#if XNU_TARGET_OS_OSX
static unsigned retain;
static bool PE_parse_boot_argn(const char *name, unsigned *value, unsigned bytes) {
    assert(!strcmp(name, "wifi-pcie-retain") && bytes == sizeof *value);
    *value = retain;
    return true;
}
#endif
''' + gcc + net + r'''
void checkVotes() {
    static uint32_t regs[0x80000 / 4];
    for (unsigned mode = 0; mode < 3; ++mode) {
        memset(regs, 0, sizeof regs);
        regs[0x52000 / 4] = 0x25;
        regs[0x52008 / 4] = 0x7c0000;  // simultaneous USB owners
        regs[0x52020 / 4] = 0x1f;
        regs[0x52024 / 4] = 0x1f;
        assert(wifiPcieDomains(regs) && regs[0x52020 / 4] == 0x16);
        votes = errors = 0;
        regs[0x6b004 / 4] = 0x80000040u;
        assert(!wifiPcieClocks(regs) && !votes);
        regs[0x6c000 / 4] = 0x80000020u;
#if XNU_TARGET_OS_OSX
        retain = mode;
#endif
        const bool extra = XNU_TARGET_OS_OSX && mode == 1;
        assert(wifiPcieClocks(regs) && votes == (extra ? 5u : 2u) && !errors);
        assert(regs[0x52000 / 4] == (0x481025u | (extra ? 0x100000u : 0u)));
        assert(regs[0x52008 / 4] == 0x7c007fu && regs[0x52024 / 4] == 0x1fu);
        assert(regs[0x6b004 / 4] == (0x80000040u | (extra ? 0x800u : 0u)));
        assert(regs[0x6c000 / 4] == (0x80000020u | (extra ? 0x800u : 0u)));
    }
    reject_vote = 1; votes = 0;
    assert(!wifiPcieDomains(regs));
    votes = 0;
    assert(!wifiPcieClocks(regs) && votes == 1);
#if XNU_TARGET_OS_OSX
    retain = 1; reject_vote = 3; votes = 0;
    assert(wifiPcieClocks(regs) && votes == 3 && errors == 1);
#endif
    puts("PASS: PCIe0 shared GCC votes, powered-domain checks, optional retention and USB isolation");
}
}
uint64_t previous;
int nw_wifi_step() { assert(sheng_wifi_completed_step_ns() == previous); return 0; }
void sheng_wifi_drain_step() { assert(sheng_wifi_completed_step_ns() == previous); previous = stamp; }
void exercise(unsigned failures, unsigned lateAwdl=0){
  stamp=0; lastCall=0; previous=0; lastCompletedStepNs=0;
  calls=errors=meta=awdl=attachments=0; fail=failures; awdlFail=lateAwdl;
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
  unsigned total=failures+(XNU_TARGET_OS_OSX?lateAwdl:0u);
  assert(calls==(total>=max?max:total+1));
  assert(awdl==(XNU_TARGET_OS_OSX && failures<max?calls-failures:0u));
  assert(attachments==(failures<max?1u:0u));
  assert(meta==(XNU_TARGET_OS_OSX?0u:1u));
  assert(errors==(total>=max?1u:0u));
}
int main() {
    (void)g_kernel_kmod_info;
    (void)sheng_wifi_awdl_start;
    (void)sheng_wifi_awdl_try_start;
    for (unsigned i = 0; i < 34; ++i)
        for (unsigned j = 0; j < 34; ++j) exercise(i,j);
    sheng_wifi_awdl_try_start = nullptr;
    exercise(0);
    checkVotes();
    printf("PASS WifiProbe macOS=%d, 1156 en0/awdl0 attachment scenarios, retry spacing and callback barrier\n", XNU_TARGET_OS_OSX);
}
'''
with TemporaryDirectory() as root:
    exe = Path(root) / 'wifi-probe'
    for kind in (0, 1):
        subprocess.run(['clang++', '-x', 'c++', '-std=c++17', '-Wall', '-Werror', '-Wextra', '-O1', '-g',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                        f'-DXNU_TARGET_OS_OSX={kind}', '-', '-o', exe], text=True, input=unit, check=True)
        subprocess.run([exe], check=True, timeout=20)
