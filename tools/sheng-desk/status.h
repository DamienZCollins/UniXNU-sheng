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

typedef enum { DeskPenUnknown, DeskPenOff, DeskPenScan, DeskPenService, DeskPenUnpaired,
               DeskPenIdle, DeskPenWaiting, DeskPenPressure, DeskPenReports } DeskPen;

static inline DeskPen desk_pen_status(const char *row, int *frames, int *reports) {
    int version, mode, cmd, svc, ble, decoded, pressure;
    if (!frames || !reports || !desk_field(row, "version", &version) || version != 1 ||
        !desk_field(row, "mode", &mode) || mode < 0 || mode > 6) return DeskPenUnknown;
    if (!mode) return DeskPenOff;
    if (mode < 4 || !desk_field(row, "cmd", &cmd) ||
        !desk_field(row, "svc", &svc) || svc < 0 || svc > 1 ||
        !desk_field(row, "ble", &ble) || ble < 0 || ble > 2 ||
        !desk_field(row, "dec", &decoded) || decoded < 0 ||
        !desk_field(row, "r5", &pressure) || pressure < 0) return DeskPenUnknown;
    if (cmd) return DeskPenScan;
    if (!svc) return DeskPenService;
    if (ble == 2) return DeskPenIdle;
    if (!ble) return DeskPenUnpaired;
    if (!decoded) return DeskPenWaiting;
    if (!pressure) return DeskPenPressure;
    *frames = decoded;
    *reports = pressure;
    return DeskPenReports;
}

// The mounted filesystem, backend and local authentication service have
// independent startup states. Successful reads never assert account status.
static inline int desk_store_state(const char *row) {
    int version, state, fault;
    if (!desk_field(row,"version",&version) || version!=1 ||
        !desk_field(row,"state",&state) || state<0 || state>7 ||
        !desk_field(row,"fault",&fault) || fault<0 || fault>1) return -1;
    return fault ? 5 : state;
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
    int frames = 0, reports = 0;
#define PEN_TEST(row, expected, code) do { if (desk_pen_status((row), &frames, &reports) != (expected)) return (code); } while (0)
    PEN_TEST("version=1 mode=0", DeskPenOff, 13);
    PEN_TEST("version=1 mode=4 cmd=0 svc=1 ble=1 dec=12 r5=4", DeskPenReports, 14);
    if (frames != 12 || reports != 4) return 15;
    PEN_TEST("version=1 mode=4 cmd=-11 svc=1 ble=1 dec=12 r5=4", DeskPenScan, 16);
    PEN_TEST("version=1 mode=4 cmd=0 svc=0 ble=1 dec=0 r5=0", DeskPenService, 17);
    PEN_TEST("version=1 mode=4 cmd=0 svc=1 ble=0 dec=12 r5=4", DeskPenUnpaired, 18);
    PEN_TEST("version=1 mode=4 cmd=0 svc=1 ble=2 dec=12 r5=4", DeskPenIdle, 19);
    PEN_TEST("version=1 mode=4 cmd=0 svc=1 ble=1 dec=0 r5=4", DeskPenWaiting, 20);
    PEN_TEST("version=1 mode=4 cmd=0 svc=1 ble=1 dec=12 r5=0", DeskPenPressure, 21);
    PEN_TEST("version=1 mode=4 cmd=0 svc=1 ble=1 dec=2 r5=4 r5=0", DeskPenUnknown, 22);
    PEN_TEST("version=1 mode=4 cmd=0 svc=1 ble=1 dec=1\nr5=1", DeskPenUnknown, 23);
#undef PEN_TEST
    if (desk_store_state("version=1 state=2 fault=0")!=2 ||
        desk_store_state("version=1 state=2 fault=1")!=5 ||
        desk_store_state("version=1 state=2 state=7 fault=0")!=-1 ||
        desk_store_state("version=1 state=7 fault=0")!=7 ||
        desk_store_state("version=1 state=8 fault=0")!=-1) return 24;
    return 0;
}
#endif
