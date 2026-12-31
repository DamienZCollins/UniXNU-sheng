// SPDX-License-Identifier: BSD-2-Clause-Patent
// Parse only the sheng 27.3 board ABI. No app names, logs or identifying fields.
#ifndef SHENG_POWER_METER_H
#define SHENG_POWER_METER_H

typedef struct {
    int mode;           /* -1 unsupported, 0 normal, 1 low, 2 high */
    int console_ready;  /* expected running sheng governor and battery service */
    int pack_valid, pack_centi;
    int usb_valid, usb_milli;
    int external, charging;
    int hot, pressure;  /* independent of the UI mode */
    int cpu_busy_pm;
    int cpu_power;      /* most recent governor snapshot */
    int observed, timer_present;
    unsigned int tick, responses;
} PowerSample;

typedef struct {
    int known, advanced, pack_known, external;
    unsigned int last_tick, last_responses;
    double last_progress, pack_progress;
} ChargeClock;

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
                if (q == end) break;
                if (*q == ' ') continue;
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
                *out = neg ? -result : result;
                found = 1;
            }
        }
        p = *end ? end+1 : end;
    }
    return found;
}

static PowerSample power_parse(const char *charge, const char *cpu, int mode) {
    PowerSample s = {0};
    s.mode = mode >= 0 && mode <= 2 ? mode : -1;
    s.pressure = s.cpu_busy_pm = s.cpu_power = -1;
    long long x = 0, y = 0, z = 0, flags = 0;
    int live = value_in(cpu,"version=1","available",10,&x) && x == 1 &&
        value_in(cpu,"version=1","mode",10,&x) && x == 4 &&
        value_in(cpu,"version=1","age_ns",10,&x) && x >= 0 && x <= 3000000000LL &&
        value_in(cpu,"version=1","panel_off",10,&x) && x == 0 &&
        value_in(cpu,"version=1","power_mode",10,&y) && y >= 0 && y <= 2 &&
        value_in(cpu,"version=1","thermal_level",10,&z) && z >= 0 && z <= 4;
    if (live) {
        s.pressure = (int)z;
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
    s.responses = (unsigned int)x;
    s.external = !!(flags & 2);
    s.charging = s.external && (flags & 4) && !(flags & 8);
    /* Zero is a legitimate temperature AND the kernel's missing-sample placeholder.
     * Cross-check the independent raw field to disambiguate it. */
    if (value_in(charge,"battery-raw:","valid",16,&z) && (z & (1u<<5)) &&
        value_in(charge,"battery:","temp",10,&x) &&
        value_in(charge,"battery-raw:","temp",10,&y) &&
        x == y && x >= -4000 && x <= 9000) {
        s.pack_valid = 1;
        s.pack_centi = (int)x;
    }
    if (s.external && value_in(charge,"charger-thermal:","fl",16,&flags)) {
        s.hot = !!(flags & (16u | (3u << 10)));
        if (value_in(charge,"charger-thermal:","ticks",10,&x) && x > 0 && x <= 2147483647) {
            s.timer_present = 1;
            s.tick = (unsigned int)x;
            if ((flags & 3u) == 3u && (flags & (1u<<24)) &&
                value_in(charge,"charger-thermal:","usb",10,&y) &&
                y >= -40000 && y <= 125000) {
                s.usb_valid = 1;
                s.usb_milli = (int)y;
                if (s.usb_milli > 55000) s.hot = 1;
            }
        }
    }
    /* Advisory UI limits only. Do not reprogram any charging thresholds. */
    if (s.pressure >= 2 || (s.pack_valid && s.pack_centi >= 4200)) s.hot = 1;
    s.console_ready = live && s.observed && s.mode >= 0 && s.cpu_power == s.mode;
    return s;
}

/* A pack poll takes place every 60s on battery or 8-10s on power. The
 * USB timer advances every 2s on external power. Wait for a new USB
 * tick after connecting or waking instead of trusting a previous plug. */
static void power_freshness(PowerSample *s, ChargeClock *clock, double now) {
    if (!s->observed) { *clock=(ChargeClock){0}; return; }
    if (!clock->pack_known || clock->external!=s->external ||
        clock->last_responses!=s->responses || now < clock->pack_progress) {
        clock->pack_known=1;
        clock->external=s->external;
        clock->last_responses=s->responses;
        clock->pack_progress=now;
    } else if (now-clock->pack_progress > (s->external ? 25.0 : 80.0)) {
        s->pack_valid=0;
        s->console_ready=0;
    }
    if (!s->timer_present || !s->external) {
        clock->known=clock->advanced=0;
        s->usb_valid=0;
        return;
    }
    if (!clock->known || now < clock->last_progress || clock->last_tick > s->tick) {
        clock->advanced=0;
        clock->last_tick = s->tick;
        clock->last_progress = now;
        clock->known = 1;
    } else if (clock->last_tick != s->tick) {
        clock->last_tick=s->tick;
        clock->last_progress=now;
        clock->advanced=1;
    } else if (now - clock->last_progress > 7.0) {
        clock->advanced=0;
        s->timer_present = 0;
    }
    if (!clock->advanced) s->usb_valid=0;
}

static int can_switch(PowerSample s, int target) {
    if (!s.console_ready || s.hot || !s.pack_valid || s.pack_centi <= 0 || s.mode == target) return 0;
    if (target == 1) return 1;
    return target == 0 && s.mode == 1 && s.pressure == 0 &&
           (!s.external || (s.timer_present && s.usb_valid && s.usb_milli <= 55000));
}
#endif
