#!/usr/bin/env python3
"""Exercise the production sheng battery export, the panel parser and the read-only build ID."""
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'package'
diag = (PACKAGE / 'BootDiagExport.c').read_text()
handler = diag[diag.index('extern volatile int32_t native_battery_stats[16]'):
               diag.index('static const char d_chg_diag')]
stamp = (PACKAGE / 'ShengMaintenanceId.c').read_text()
revision = 'ab' * 20

# Keep the same callable functions and byte counts, replacing only XNU's sysctl plumbing.
source = r'''
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#ifndef __APPLE__
#define weak_import weak
#endif
#define BDE_DC
#define SYSCTL_HANDLER_ARGS (int oidp, int arg1, int arg2, char *req)
static int copy_text(char *out, const char *src, size_t n) {
    assert(n <= 2048 && n > 0 && n == strlen(src) + 1);
    memcpy(out, src, n);
    return (int)n;
}
#define SYSCTL_OUT(r,p,n) copy_text(r,p,n)
#define SYSCTL_DECL(...)
#define SYSCTL_PROC(...)
''' + handler + '\n' + stamp[stamp.index('SYSCTL_DECL('):] + r'''
int charger_sysctl(char *buf) { return unixnu_charger_diag(0,0,0,buf); }
int build_sysctl(char *buf) { (void)sheng_build_desc; return unixnu_sheng_build(0,0,0,buf); }
int trial_sysctl(char *buf) { (void)sheng_trials_desc; return unixnu_sheng_trials(0,0,0,buf); }
int variant_sysctl(char *buf) { return unixnu_sheng_variant(0,0,0,buf); }
'''

base = (PACKAGE / 'tests/battery_service_host.cpp').read_text().split('int main()')[0]
fixture = base.replace('"../ShengBattery.cpp"', '"ShengBattery.cpp"') + r'''
#include <initializer_list>
#include "power.h"
extern "C" {
volatile uint32_t native_usb_stats[54];
int charger_sysctl(char *);
int build_sysctl(char *);
int trial_sysctl(char *);
int variant_sysctl(char *);
}
static PowerSample read_sample(ChargeClock &clock) {
    const char *cpu = "version=1 available=1 mode=4 panel_off=0 age_ns=8000000 power_mode=0 thermal_level=0\n";
    char data[2048];
    int n = charger_sysctl(data);
    assert(n > 0 && power_text_valid(data, n, sizeof data));
    PowerSample s = power_parse(data, cpu, 0);
    power_freshness(&s, &clock, (double)nowMs/1000.0);
    return s;
}
int main() {
    char data[2048];
    assert(build_sysctl(data) > 0);
    assert(!strcmp(data, "sheng/26C5035r/8gb/16k/" SHENG_MAINTENANCE_COMMIT));
    assert(trial_sysctl(data) > 0);
    assert(!strcmp(data, "sheng-trials/v1/pen4/panel-auto/dp-hidpi/wifi-pcie-retain/cam-af/usb-idle/wake120/eap/dp-audio-check/slot-read"));
    assert(variant_sysctl(data) > 0 && !strcmp(data, "sheng-features/v1/encoder=0"));
    Fixture d;
    assert(d.startBattery());
    d.link(true); d.drain();
    nowMs = 20000;
    d.temperature(3100); d.drain();
    d.sample(BmStatus,1); d.sample(BmUsbOnline,1); d.sample(BmPresent,1);
    d.sample(BmCurrent,-83000); d.sample(BmCapacity,8000); d.sample(BmSmartChg,2);
    d.publish(); d.counters();
    ChargeClock clock = {};
    PowerSample s = read_sample(clock);
    assert(s.source_known && s.pack_valid && s.external && s.charging && can_switch(s,1));
    d.bm.valid &= ~(UINT64_C(1) << BmCapacity);
    d.publish(); s = read_sample(clock);
    assert(charger_sysctl(data) > 0 && strstr(data, " pct=-1 ") && strstr(data, " inhibited=-1\n"));
    assert(d.lastCapacity == 80 && !d.critical && s.source_known && s.pack_valid);
    assert(!s.capacity_known && !can_switch(s,1));
    d.sample(BmGauge1Remaining,2000); d.sample(BmGauge1Full,4000);
    d.sample(BmGauge2Remaining,2000); d.sample(BmGauge2Full,4000);
    d.publish(); s = read_sample(clock);
    assert(d.lastCapacity == 50 && s.capacity_known && can_switch(s,1));
    nowMs += 25000; d.bm.responses++; d.counters();
    assert(read_sample(clock).pack_valid);
    nowMs++; d.bm.responses++; d.counters(); s = read_sample(clock);
    assert(!s.pack_valid && !can_switch(s,1));
    for (auto msg : {kIOMessageSystemWillSleep, kIOMessageSystemWillNotSleep}) {
        d.power(msg); d.drain(); s = read_sample(clock);
        assert(!s.pack_valid && !can_switch(s,1));
    }
    d.link(false); d.drain(); s = read_sample(clock);
    assert(!s.pack_valid && !can_switch(s,1));
    // Use long counters to detect silent truncation in the last exported row.
    for (auto &v : native_battery_stats) v = INT32_MIN;
    for (auto &v : native_battery_raw) v = INT32_MIN;
    for (auto &v : native_charger_stats) v = INT32_MIN;
    for (auto &v : native_charger_auth_stats) v = INT32_MIN;
    for (auto &v : native_charge_thermal_stats) v = INT32_MIN;
    for (auto &v : native_usb_stats) v = UINT32_MAX;
    int n = charger_sysctl(data);
    assert(n > 0 && n < (int)sizeof data && strstr(data, "dev=4294967295\n"));
    puts("PASS: battery work loop -> charger sysctl -> Power, bounds and maintenance build ID");
}
'''

with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp)
    for header in re.findall(r'^#include <((?:IOKit|libkern|pexpert|sys)/[\w+./]+)>',
                             (PACKAGE / 'ShengBattery.cpp').read_text(), re.M):
        path = out / header
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    flags = ['-O1', '-g', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
             '-fno-sanitize-recover=all', f'-DSHENG_MAINTENANCE_COMMIT="{revision}"']
    (out / 'diag.c').write_text(source)
    (out / 'bridge.cpp').write_text(fixture)
    objects = []
    for path in (out / 'diag.c', PACKAGE / 'ShengBattmgr.c', PACKAGE / 'ShengChargeAuth.c'):
        obj = out / (path.stem + '.o')
        subprocess.run(['clang', '-std=c11', *flags, '-c', path, '-o', obj], check=True)
        objects.append(obj)
    exe = out / 'bridge'
    subprocess.run(['clang++', '-std=c++17', *flags, '-Wno-unused-parameter', '-Wno-unused-function',
                    '-Wno-missing-field-initializers', '-I', out, '-I', PACKAGE, '-I', ROOT / 'tools/sheng-power',
                    out / 'bridge.cpp', *objects, '-o', exe], check=True)
    subprocess.run([exe], check=True, timeout=30)
