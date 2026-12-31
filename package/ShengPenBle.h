/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* The controller worker serializes boot, complete HCI events and delivery. */
#ifndef SHENG_PEN_BLE_H
#define SHENG_PEN_BLE_H
#include "ShengPenAdvertising.h"

typedef struct {
    qbt_stylus_adv_cache cache;
    unsigned enabled, connected, handle, rewritten, adjusted;
} ShengPenBle;

static inline unsigned sheng_pen_le16(const uint8_t *p) {
    return p[0] | ((unsigned)p[1] << 8);
}

/* The worker may reopen the native service before the delayed power-off.
 * Discard the previous session's peer state, preserving the boot option and counters. */
static inline void sheng_pen_ble_reset(ShengPenBle *s) {
    s->connected = s->handle = 0;
    s->cache.next_slot = 0;
    for (unsigned i = 0; i < QBT_STYLUS_CACHE_SLOTS; ++i) s->cache.entries[i].valid = false;
}

/* Called before the H4 queue is exposed to partial writes. Zero means keep the original event. */
static inline unsigned sheng_pen_ble_fix(ShengPenBle *s, const qbt_stylus_adv_target *dock,
                                         const uint8_t *e, unsigned n, uint8_t *out, unsigned cap) {
    static const qbt_stylus_adv_profile pen = {
        "Xiaomi Focus Pen", 0x03c2u, 0x1812u, 0x06u, QBT_STYLUS_ADDR_TYPE_ANY, {0,0,0}, "Xiaomi Focus Pen"
    };
    if (!s->enabled || !e || !out || n < 3u || n != 2u + e[1] || cap < n) return 0;
    /* Successful HCI Reset, hardware error, disconnect, or handle reuse by BR/EDR. */
    if ((e[0] == 0x0eu && n == 6u && sheng_pen_le16(e + 3) == 0x0c03u && !e[5]) ||
        (e[0] == 0x10u && n == 3u)) {
        sheng_pen_ble_reset(s);
        return 0;
    }
    if (((e[0] == 0x05u && n == 6u) || (e[0] == 0x03u && n == 13u) ||
         (e[0] == 0x2cu && n == 19u)) && !e[2] && sheng_pen_le16(e + 3) == s->handle)
        s->connected = s->handle = 0;
    if (e[0] != 0x3eu) return 0;
    if (e[2] == 0x02u || e[2] == 0x0du) {
        unsigned length = 0;
        if (qbt_ble_adv_fixup_event(e, n, out, cap, &pen, 1u, dock, &s->cache, &length)) {
            ++s->rewritten;
            return length;
        }
    } else if (((e[2] == 0x01u && n == 21u) || (e[2] == 0x0au && n == 33u) ||
                (e[2] == 0x29u && n == 36u)) && !e[3]) {
        const unsigned handle = sheng_pen_le16(e + 4);
        if (handle == s->handle) s->connected = s->handle = 0;
        if (handle > 0xeffu || e[6] != 0 || e[7] > (e[2] == 0x01u ? 1u : 3u)) return 0;
        bool matched = qbt_adv_match_profile(&pen, 1, dock, &s->cache, e[7], e + 8, NULL, 0) != NULL;
        /* Enhanced completion v1/v2 may resolve a random address seen during discovery.
         * Only the controller's peer RPA can link that sighting to the reported identity. */
        if (!matched && (!dock || !dock->has_mac) && n >= 33u && e[7] >= 2u && (e[25] & 0xc0u) == 0x40u &&
            qbt_adv_match_profile(&pen, 1, NULL, &s->cache, 1u, e + 20, NULL, 0)) {
            qbt_adv_cache_learn(&s->cache, e[7], e + 8, 0);
            matched = true;
        }
        if (matched) {
            s->handle = handle;
            s->connected = 1;
        }
    } else if (e[2] == 0x06u && n == 13u && s->connected && sheng_pen_le16(e + 3) == s->handle) {
        /* Raise the floor only inside the peer's requested interval range.
         * A 15 ms preference must never change another peripheral or its supervision timeout. */
        const unsigned low = sheng_pen_le16(e + 5), high = sheng_pen_le16(e + 7);
        const unsigned latency = sheng_pen_le16(e + 9), timeout = sheng_pen_le16(e + 11);
        if (low >= 6u && low < 12u && high >= 12u && high <= 3200u && latency <= 499u &&
            timeout >= 10u && timeout <= 3200u && 4u * timeout > (1u + latency) * high) {
            qbt_adv_copy(out, e, n);
            out[5] = 12u;
            out[6] = 0u;
            ++s->adjusted;
            return n;
        }
    }
    return 0;
}
#endif
