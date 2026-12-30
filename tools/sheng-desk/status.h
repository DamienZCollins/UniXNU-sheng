// SPDX-License-Identifier: BSD-2-Clause-Patent
// Only the first line of a board diagnostic is public in the desktop UI.
#ifndef SHENG_DESK_STATUS_H
#define SHENG_DESK_STATUS_H
#include <limits.h>
#include <stddef.h>
#include <string.h>

// Parse complete decimal fields. Never copy arbitrary diagnostic text into a view.
static inline int desk_field(const char *record, const char *name, int *out) {
    if (!record || !name || !*name || !out) return 0;
    size_t len = strlen(name);
    int seen = 0, value = 0;
    const char *p = record;
    while (*p && *p != '\n' && *p != '\r') {
        while (*p == ' ' || *p == '\t') ++p;
        const char *end = p + strcspn(p, " \t\r\n");
        if ((size_t)(end - p) > len && !memcmp(p, name, len) && p[len] == '=') {
            if (seen) return 0;
            const char *q = p + len + 1;
            int negative = q < end && *q == '-';
            if (negative) ++q;
            if (q == end) return 0;
            for (; q < end; ++q) {
                if (*q < '0' || *q > '9' || value > (INT_MAX - (*q - '0')) / 10) return 0;
                value = value * 10 + (*q - '0');
            }
            if (negative) value = -value;
            seen = 1;
        }
        p = end;
    }
    if (seen) *out = value;
    return seen;
}

static inline int desk_status_check(void) {
    const char *wifi = "wifi: st=17 ep=09fe nw_st=3 scans=64 bss=9 err=-16\nnote: err=88 bss=71";
    const char *store = "enabled=1 stage=3 lock_state=0 per_user_not_found=1\nrecent: lock_state=4";
    int n = 723;
    if (!desk_field(wifi, "st", &n) || n != 17) return 1;
    if (!desk_field(wifi, "err", &n) || n != -16) return 2;
    if (!desk_field(wifi, "bss", &n) || n != 9) return 3;
    if (!desk_field(store, "lock_state", &n) || n != 0) return 4;
    if (desk_field("nw_st=3\nst=9", "st", &n) || n != 0) return 5;
    if (desk_field("bss=5 bss=2", "bss", &n)) return 6;
    if (desk_field("bss=2147483648", "bss", &n)) return 7;
    if (desk_field("bss=5a", "bss", &n)) return 8;
    if (desk_field("bss=-", "bss", &n)) return 9;
    if (desk_field("\t\r\nbss=5", "bss", &n)) return 10;
    if (desk_field("bss= \t", "bss", &n)) return 11;
    if (!desk_field("bss=0\r\n", "bss", &n) || n) return 12;
    return 0;
}
#endif
