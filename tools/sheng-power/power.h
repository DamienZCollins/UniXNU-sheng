// SPDX-License-Identifier: BSD-2-Clause-Patent
// Parse only the sheng 27.3 board ABI. No app names, logs or identifying fields.
#ifndef SHENG_POWER_METER_H
#define SHENG_POWER_METER_H
#include <string.h>

typedef struct {
    int mode;           /* -1 unsupported, 0 normal, 1 low, 2 high */
    int console_ready;  /* expected running sheng governor and battery service */
    int pack_age_supported, pack_stale, pack_valid, pack_centi;
    int usb_valid, usb_milli;
    int source_known, external, charging, capacity_known;
    int hot, pressure;  /* independent of the UI mode */
    int cpu_busy_pm;
    int cpu_live, cpu_power; /* most recent governor snapshot */
    int cpu_temp_valid, gpu_temp_valid, mem_temp_valid;
    int cpu_mc, gpu_mc, mem_mc, soc_incomplete;
    int observed;
    unsigned int tick;  /* nonzero only for a valid USB reading */
} PowerSample;

typedef struct {
    int known, advanced;
    unsigned int last_tick;
    double last_progress;
} ChargeClock;

/* Both sheng CTLTYPE_STRING exports count one trailing NUL. */
static int power_text_valid(const char *buf, size_t length, size_t capacity) {
    return buf && length > 1 && length <= capacity && !buf[length-1] && !memchr(buf,0,length-1);
}

static int same_field(const char *p, const char *end, const char *name) {
    while (*name && p < end && *name == *p) { ++name; ++p; }
    return !*name && p == end;
}

/* No substring matches, nonnumeric suffixes, duplicate fields or overflow. */
static int value_in(const char *data, const char *row, const char *key,
                    unsigned int radix, long long *out) {
    if (!data || !row || !key || !out || (radix != 10 && radix != 16)) return 0;
    int nrow = 0, found = 0;
    for (const char *p = data; *p;) {
        const char *end = p;
        while (*end && *end != '\n') ++end;
        const char *k = p;
        while (k < end && *k != ' ') ++k;
        if (same_field(p,k,row)) {
            if (++nrow > 1) return 0;
            const char *q = k;
            while (q < end) {
                while (q < end && *q == ' ') ++q;
                const char *a = q;
                while (q < end && *q!='=' && *q!=' ') ++q;
                if (q == end || *q == ' ') {
                    if (same_field(a,q,key)) return 0;
                    continue;
                }
                const char *name_end = q++;
                const char *num = q;
                while (q < end && *q!=' ') ++q;
                if (!same_field(a,name_end,key)) continue;
                if (found || num == q) return 0;
                unsigned int neg = (radix == 10 && *num == '-');
                num += neg;
                if (num == q) return 0;
                long long result = 0;
                for (; num < q; ++num) {
                    unsigned int d = 16;
                    if (*num >= '0' && *num <= '9') d = (unsigned int)(*num - '0');
                    else if (*num >= 'a' && *num <= 'f') d = 10u+(unsigned int)(*num-'a');
                    else if (*num >= 'A' && *num <= 'F') d = 10u+(unsigned int)(*num-'A');
                    if (d >= radix || result > (0xffffffffLL-d)/radix) return 0;
                    result = result*radix + d;
                }
                if (neg && !result) return 0;
                *out = neg ? -result : result;
                found = 1;
            }
        }
        p = *end ? end+1 : end;
    }
    return found;
}

/* Readback is independent of whether another mode change is currently allowed. */
static int power_mode_confirmed(PowerSample s) {
    return s.cpu_live && s.mode >= 0 && s.cpu_power == s.mode;
}

static PowerSample power_parse(const char *charge, const char *cpu, int mode) {
    PowerSample s = {0};
    s.soc_incomplete = 1;
    s.mode = mode >= 0 && mode <= 2 ? mode : -1;
    s.pressure = s.cpu_busy_pm = s.cpu_power = -1;
    long long x = 0, y = 0, z = 0, flags = 0;
    s.cpu_live = value_in(cpu,"version=1","available",10,&x) && x == 1 &&
        value_in(cpu,"version=1","mode",10,&x) && x == 4 &&
        value_in(cpu,"version=1","age_ns",10,&x) && x >= 0 && x <= 3000000000LL &&
        value_in(cpu,"version=1","panel_off",10,&x) && x == 0 &&
        value_in(cpu,"version=1","power_mode",10,&y) && y >= 0 && y <= 2 &&
        value_in(cpu,"version=1","thermal_level",10,&z) && z >= 0 && z <= 4;
    if (s.cpu_live) {
        s.pressure = (int)z;
        s.hot = s.pressure >= 2;
        s.cpu_power = (int)y;
        if (value_in(cpu,"version=1","busy_valid",10,&x) && x == 1 &&
            value_in(cpu,"d0","busy_pm",10,&x) && x >= 0 && x <= 1000 &&
            value_in(cpu,"d1","busy_pm",10,&y) && y >= 0 && y <= 1000 &&
            value_in(cpu,"d2","busy_pm",10,&z) && z >= 0 && z <= 1000)
            s.cpu_busy_pm = (int)(x > y ? (x > z ? x : z) : (y > z ? y : z));
    }
    if (!value_in(charge,"battery:","st",10,&x) || x != 4 ||
        !value_in(charge,"battery:","fl",16,&flags) || !(flags & 1) || flags > 31 ||
        !value_in(charge,"battery:","ans",10,&x) || x <= 0 || x > 2147483647) return s;
    s.observed = 1;
    /* The battery snapshot can retain a previous USB state after a failed
     * poll. Require BmUsbOnline and the matching current charger record. */
    if (!value_in(charge,"battery-raw:","valid",16,&z)) return s;
    /* Older drivers may report 0 when both capacity sources failed. The
     * current driver reports -1. Neither permits a mode change. */
    const unsigned int gauges = 15u << 13; /* BmGauge1Remaining through BmGauge2Full */
    s.capacity_known = value_in(charge,"battery:","pct",10,&x) && x >= 0 && x <= 100 &&
                       ((z & (1u << 2)) || (z & gauges) == gauges);
    s.source_known = ((flags & 2) || !(flags & (4 | 8))) &&
                     (z & (1u<<7)) && value_in(charge,"charger:","on",10,&x) &&
                     x == !!(flags & 2);
    long long age = 0, inhibited = -1;
    s.pack_age_supported = value_in(charge,"battery-raw:","temp_age_ms",10,&age);
    if (s.pack_age_supported &&
        (!value_in(charge,"battery-raw:","inhibited",10,&inhibited) || inhibited < -1 || inhibited > 1 ||
         (inhibited == 1 && (!(flags & 2) || (flags & 4)))))
        s.source_known = 0;
    s.external = s.source_known && (flags & 2);
    s.charging = s.external && (z & 1) && (flags & 4) && !(flags & 8);
    /* Only the kernel knows when BmTemperature last succeeded. ans includes
     * unrelated and failed replies. A completed cycle may lack a temperature.
     * Older exports have no age, so keep their other readings read-only. */
    s.pack_stale = s.source_known && s.pack_age_supported && age > (s.external ? 25000 : 80000);
    if (s.source_known && s.pack_age_supported && age >= 0 && !s.pack_stale && (z & (1u<<5)) &&
        value_in(charge,"battery:","temp",10,&x) &&
        value_in(charge,"battery-raw:","temp",10,&y) &&
        x == y && x >= -4000 && x <= 9000) {
        s.pack_valid = 1;
        s.pack_centi = (int)x;
    }
    if (s.external && value_in(charge,"charger-thermal:","fl",16,&flags)) {
        if (flags & (16u | (3u << 10))) s.hot = 1;
        if ((flags & 3u) == 3u && (flags & (1u<<24)) &&
            value_in(charge,"charger-thermal:","ticks",10,&x) && x > 0 && x <= 2147483647 &&
            value_in(charge,"charger-thermal:","usb",10,&y) && y >= -40000 && y <= 125000) {
            if (flags & 4u) s.tick = (unsigned int)x;
            s.usb_milli = (int)y;
            if (s.usb_milli > 55000) s.hot = 1;
        }
    }
    /* Advisory UI limits only. Do not reprogram any charging thresholds. */
    if (s.pack_valid && s.pack_centi >= 4200) s.hot = 1;
    s.console_ready = s.pack_valid && s.capacity_known && power_mode_confirmed(s);
    return s;
}

/* Never synthesize a zero-degree reading from a missing domain. Use the
 * higher of governor pressure and the sensor snapshot while they converge. */
static inline void power_soc(PowerSample *s, const char *row) {
    long long age,pressure,over,v;
    s->cpu_temp_valid=s->gpu_temp_valid=s->mem_temp_valid=0;
    s->soc_incomplete=1;
    if (!row || !value_in(row,"version=1","age_ms",10,&age) || age<0 || age>1000 ||
        !value_in(row,"version=1","pressure",10,&pressure) || pressure<0 || pressure>4 ||
        !value_in(row,"version=1","over",10,&over) || over<0 || over>1) {
        if (!s->pressure) s->pressure=-1;
        return;
    }
    if (pressure>s->pressure) s->pressure=(int)pressure;
    if (pressure>=2 || over) s->hot=1;
    if (value_in(row,"version=1","cpu_mc",10,&v) && v>=-40000 && v<=150000) {
        s->cpu_mc=(int)v; s->cpu_temp_valid=1;
    }
    if (value_in(row,"version=1","gpu_mc",10,&v) && v>=-40000 && v<=150000) {
        s->gpu_mc=(int)v; s->gpu_temp_valid=1;
    }
    if (value_in(row,"version=1","mem_mc",10,&v) && v>=-40000 && v<=150000) {
        s->mem_mc=(int)v; s->mem_temp_valid=1;
    }
    s->soc_incomplete=!(s->cpu_temp_valid && s->gpu_temp_valid && s->mem_temp_valid);
}

/* The USB timer advances every 2s on external power. A gap, failed
 * sample or counter reset requires observing a new tick. */
static void power_freshness(PowerSample *s, ChargeClock *clock, double now) {
    if (!s->external || !s->tick) {
        *clock=(ChargeClock){0};
        s->usb_valid=0;
        return;
    }
    if (!clock->known || now < clock->last_progress || now - clock->last_progress > 7.0 ||
        clock->last_tick > s->tick) {
        clock->advanced=0;
        clock->last_tick = s->tick;
        clock->last_progress = now;
        clock->known = 1;
    } else if (clock->last_tick != s->tick) {
        clock->last_tick=s->tick;
        clock->last_progress=now;
        clock->advanced=1;
    }
    s->usb_valid = clock->advanced;
}

static inline int can_switch(PowerSample s, int target) {
    if (!s.console_ready || !s.source_known || s.hot || !s.pack_valid || s.pack_centi <= 0 || s.mode == target) return 0;
    if (target == 1) return 1;
    return target == 0 && s.mode == 1 && s.pressure == 0 && !s.soc_incomplete &&
           (!s.external || (s.usb_valid && s.usb_milli <= 55000));
}

enum { PowerTimedOut = -1, PowerWaiting, PowerConfirmed };

static inline int power_confirmation(PowerSample s, int target, double elapsed) {
    if (elapsed < 0 || elapsed >= 12.0) return PowerTimedOut;
    return power_mode_confirmed(s) && s.mode == target ? PowerConfirmed : PowerWaiting;
}
#endif
