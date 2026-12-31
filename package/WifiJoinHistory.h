// SPDX-License-Identifier: BSD-2-Clause-Patent
// Independent of the verbose scan ring. No variable-length fields, SSIDs,
// addresses, credentials, key material, or user-supplied packets are stored.
#ifndef SHENG_WIFI_JOIN_HISTORY_H
#define SHENG_WIFI_JOIN_HISTORY_H
#include <stdint.h>
enum { ShengWifiHistorySize = 64 };
enum sheng_join_event {
    JoinRequest = 1, JoinRefusal, JoinProgress, JoinComplete, JoinCancel,
    JoinResult, JoinDelivery, JoinDhcp, JoinLost, JoinCandidate
};
struct sheng_join_record {
    uint32_t time_ms, event, a, b, c, d;
};
struct sheng_join_history {
    uint32_t busy, dropped, count, next;
    struct sheng_join_record rows[ShengWifiHistorySize];
};
struct sheng_join_snapshot {
    uint32_t count, dropped;
    struct sheng_join_record rows[ShengWifiHistorySize];
};

static inline void sheng_join_record_event(struct sheng_join_history *history, uint64_t now,
                                            enum sheng_join_event event, uint32_t a,
                                            uint32_t b, uint32_t c, uint32_t d) {
    // The wireless worker must never block on a reader, even when re-entered.
    if (__atomic_exchange_n(&history->busy, 1u, __ATOMIC_ACQUIRE)) {
        __atomic_add_fetch(&history->dropped, 1u, __ATOMIC_RELAXED);
        return;
    }
    const struct sheng_join_record row = {(uint32_t)now, (uint32_t)event, a, b, c, d};
    history->rows[history->next] = row;
    history->next = (history->next + 1u) % ShengWifiHistorySize;
    if (history->count < ShengWifiHistorySize) ++history->count;
    __atomic_store_n(&history->busy, 0u, __ATOMIC_RELEASE);
}

static inline int sheng_join_read(struct sheng_join_history *history, struct sheng_join_snapshot *out) {
    if (__atomic_exchange_n(&history->busy, 1u, __ATOMIC_ACQUIRE)) return 0;
    out->dropped = __atomic_load_n(&history->dropped, __ATOMIC_RELAXED);
    out->count = history->count;
    unsigned start = history->next + ShengWifiHistorySize - out->count;
    for (unsigned i = 0; i < out->count; ++i)
        out->rows[i] = history->rows[(start + i) % ShengWifiHistorySize];
    __atomic_store_n(&history->busy, 0u, __ATOMIC_RELEASE);
    return 1;
}
#endif
