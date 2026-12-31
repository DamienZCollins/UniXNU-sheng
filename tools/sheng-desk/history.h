// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_DESK_HISTORY_H
#define SHENG_DESK_HISTORY_H
#include <stdint.h>
#include <string.h>
#include "../../package/WifiJoinHistory.h"

typedef enum {
    DeskNoHistory, DeskOpenStarted, DeskOpenPending, DeskOpenCancelled, DeskOpenRejected,
    DeskOpenLinked, DeskOpenAddress, DeskOpenLost, DeskOpenDelivery, DeskOpenGap
} DeskJoin;

static inline int desk_read_uint(const char **p, uint32_t *out, char end) {
    uint32_t n = 0;
    const char *s = *p;
    if (*s < '0' || *s > '9') return 0;
    while (*s >= '0' && *s <= '9') {
        uint32_t d = (uint32_t)(*s - '0');
        if (n > (UINT32_MAX - d) / 10u) return 0;
        n = n * 10u + d;
        ++s;
    }
    if (*s != end) return 0;
    *out = n;
    *p = s + 1;
    return 1;
}

// Keep the previous open attempt when the device falls back to a saved personal network.
// This only classifies the recent driver history. It cannot identify a particular network.
static inline DeskJoin desk_open_history(const char *s) {
    if (!s || strncmp(s, "join-v1 records=", 16)) return DeskNoHistory;
    s += 16;
    uint32_t n, lost;
    if (!desk_read_uint(&s, &n, ' ') || n > ShengWifiHistorySize || strncmp(s, "dropped=", 8)) return DeskNoHistory;
    s += 8;
    if (!desk_read_uint(&s, &lost, '\n')) return DeskNoHistory;
    int tracking = 0;
    DeskJoin result = DeskNoHistory;
    for (uint32_t i=0; i<n; ++i) {
        uint32_t v[6];
        for (unsigned j=0; j<6; ++j)
            if (!desk_read_uint(&s, &v[j], j==5 ? '\n' : ' ')) return DeskNoHistory;
        if (v[1]<JoinRequest || v[1]>JoinCandidate) return DeskNoHistory;
        if (v[1]==JoinRequest) {
            if (v[3]>2 || v[4]>1) return DeskNoHistory;
            tracking = !v[3];
            if (tracking) result = DeskOpenStarted;
        } else if (v[1]==JoinRefusal) {
            if (tracking && result==DeskOpenStarted) result = DeskOpenRejected;
            tracking = 0;
        } else if (tracking) {
            if (v[1]==JoinProgress && v[2]<6) result = DeskOpenPending;
            else if (v[1]==JoinCancel) { result = DeskOpenCancelled; tracking = 0; }
            else if (v[1]==JoinResult) {
                result = !v[2] && v[3]==6 ? DeskOpenLinked : DeskOpenRejected;
                if (result==DeskOpenRejected) tracking = 0;
            } else if (v[1]==JoinDelivery && v[4]) result = DeskOpenDelivery;
            else if (v[1]==JoinDhcp && !v[2] && v[3]==5 && result==DeskOpenLinked) result=DeskOpenAddress;
            else if (v[1]==JoinLost) { result=DeskOpenLost; tracking=0; }
        }
    }
    return *s ? DeskNoHistory : lost ? DeskOpenGap : result;
}

static inline int desk_revision(const char *s, char short_rev[9]) {
    static const char expected[] = "sheng/26C5035r/8gb/16k/";
    if (!s || strncmp(s,expected,sizeof(expected)-1)) return 0;
    s += sizeof(expected)-1;
    if (strlen(s)!=40 || strspn(s,"0123456789abcdef")!=40) return 0;
    memcpy(short_rev,s,8);
    short_rev[8]=0;
    return 1;
}
#endif
