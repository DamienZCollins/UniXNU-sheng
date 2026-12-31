// SPDX-License-Identifier: BSD-2-Clause-Patent
// Shared read-only interface for the menu bar and the separate Power process.
#ifndef SHENG_POWER_READINGS_H
#define SHENG_POWER_READINGS_H
#import <Foundation/Foundation.h>
#include <sys/sysctl.h>
#include "power.h"

static inline void readText(const char *key, char *buf, size_t cap) {
    size_t n = cap;
    if (sysctlbyname(key,buf,&n,NULL,0) || !power_text_valid(buf,n,cap))
        buf[0] = 0;
}

static inline PowerSample sample(void) {
    char charger[2048], cpu[3072];
    int mode = -1;
    size_t n = sizeof(mode);
    if (sysctlbyname("kern.unixnu_power_mode",&mode,&n,NULL,0) || n != sizeof(mode)) mode = -1;
    readText("kern.unixnu_charger_diag",charger,sizeof(charger));
    readText("kern.unixnu_cpufreq",cpu,sizeof(cpu));
    PowerSample s = power_parse(charger,cpu,mode);
    char soc[192];
    readText("kern.unixnu_soc_thermal",soc,sizeof(soc));
    power_soc(&s,soc);
    return s;
}

static inline NSString *dieTemperature(int valid, int milli) {
    return valid ? [NSString stringWithFormat:@"%.1f °C",milli/1000.0] : @"—";
}

static inline NSString *modeTitle(int mode) {
    switch (mode) {
        case 0: return @"标准";
        case 1: return @"低功耗";
        case 2: return @"高性能";
        default: return @"不可用";
    }
}

static inline NSString *modeStatus(PowerSample s) {
    if (s.mode < 0 || power_mode_confirmed(s)) return modeTitle(s.mode);
    return [NSString stringWithFormat:@"%@ · 未确认", modeTitle(s.mode)];
}

static inline NSString *powerSource(PowerSample s) {
    if (!s.source_known) return @"供电未知";
    return s.charging ? @"正在充电" : s.external ? @"外接电源" : @"电池供电";
}

static inline NSString *packTemperature(PowerSample s) {
    return s.pack_valid ? [NSString stringWithFormat:@"%.1f °C", s.pack_centi / 100.0] : @"—";
}

static inline NSString *usbTemperature(PowerSample s) {
    return s.usb_valid ? [NSString stringWithFormat:@"%.1f °C", s.usb_milli / 1000.0] : @"—";
}
#endif
