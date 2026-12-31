/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure-C, board-agnostic BLE Advertising Report (LE Meta Subevents 0x02 & 0x0D)
 * discoverability fixup engine for styluses whose raw advertising packets omit
 * standard AD fields (Flags 0x01, HID UUID 0x1812, Appearance, Local Name 0x09)
 * required by macOS System Settings -> Bluetooth.
 *
 * The board supplies the profile table only when pen input is enabled.
 *
 * Supports two complementary matching paths when enabled:
 *   1. Exact 6-byte MAC from an optional board dock callback.
 *   2. Profile-driven raw AD local-exact name match (and optional OUI filter)
 *      with automatic 4-slot MAC learning so a match on SCAN_RSP immediately
 *      enables rewriting of subsequent nameless ADV_IND packets from that pen.
 *
 * Zero OS/XNU dependencies: shared between qbt_core.c and host ASan tests. */
#ifndef QBT_BLE_ADV_FIXUP_H
#define QBT_BLE_ADV_FIXUP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define QBT_STYLUS_ADDR_TYPE_ANY 0xffu
#define QBT_STYLUS_CACHE_SLOTS 4u

/*
 * Board-supplied BLE Stylus Advertising Profile.
 *
 * The board passes the selected profiles to qbt_ble_adv_fixup_event().
 */
typedef struct {
    const char *name;        /* Local Name exposed to host Bluetooth UI */
    uint16_t appearance;     /* AD Type 0x19 Appearance (e.g. 0x03C2 HID Pointing/Mouse) */
    uint16_t service_uuid16; /* AD Type 0x03 Complete 16-bit Service UUID (e.g. 0x1812 HID) */
    uint8_t flags;           /* AD Type 0x01 Flags (0x06 = LE General Discoverable | BR/EDR Not Supported) */
    uint8_t addr_type;       /* Expected HCI Address_Type, or QBT_STYLUS_ADDR_TYPE_ANY (0xFF) */
    uint8_t match_oui[3];    /* Optional 3-byte display-order OUI filter; {0,0,0} = disabled */
    const char *match_name;  /* Optional raw AD local exact name filter (works without dock MAC) */
} qbt_stylus_adv_profile;

typedef struct {
    bool has_mac;
    uint8_t mac_le[6];    /* 6-byte BD_ADDR in HCI little-endian wire order */
    uint32_t profile_idx; /* Index into profiles[] when has_mac is true */
} qbt_stylus_adv_target;

typedef struct {
    bool valid;
    uint8_t addr_type;
    uint8_t mac_le[6];
    uint32_t profile_idx;
} qbt_stylus_adv_cache_entry;

typedef struct {
    qbt_stylus_adv_cache_entry entries[QBT_STYLUS_CACHE_SLOTS];
    unsigned next_slot;
} qbt_stylus_adv_cache;

static inline unsigned qbt_adv_cstrlen(const char *s) {
    unsigned n = 0;
    if (!s) return 0;
    while (s[n] != '\0') ++n;
    return n;
}

static inline bool qbt_adv_eq(const uint8_t *a, const uint8_t *b, unsigned n) {
    for (unsigned i = 0; i < n; ++i) {
        if (a[i] != b[i]) return false;
    }
    return true;
}

static inline void qbt_adv_copy(uint8_t *dst, const uint8_t *src, unsigned n) {
    for (unsigned i = 0; i < n; ++i) dst[i] = src[i];
}

static inline bool qbt_adv_oui_enabled(const uint8_t oui[3]) {
    return (oui[0] | oui[1] | oui[2]) != 0u;
}

static inline bool qbt_adv_oui_matches_le(const uint8_t addr_le[6], const uint8_t oui[3]) {
    /* Display order OUI[0..2] lives at addr_le[5], addr_le[4], addr_le[3]. */
    return addr_le[5] == oui[0] && addr_le[4] == oui[1] && addr_le[3] == oui[2];
}

static inline bool qbt_adv_data_has_name(const uint8_t *ad, unsigned ad_len, const char *name) {
    const unsigned name_len = qbt_adv_cstrlen(name);
    if (!name_len || !ad) return false;
    unsigned off = 0;
    while (off < ad_len) {
        const uint8_t field_len = ad[off++];
        if (field_len == 0u) break;
        if (off + field_len > ad_len) break;
        const uint8_t ad_type = ad[off];
        if (ad_type == 0x09u && (unsigned)(field_len - 1u) == name_len) {
            if (qbt_adv_eq(ad + off + 1u, (const uint8_t *)name, name_len)) return true;
        }
        off += field_len;
    }
    return false;
}

static inline void qbt_adv_cache_learn(qbt_stylus_adv_cache *cache, uint8_t addr_type,
                                       const uint8_t addr_le[6],
                                       uint32_t profile_idx) {
    if (!cache || addr_type > 3u) return;
    /* A resolved identity (2/3) and its plain address (0/1) may appear in
     * different events. Public and random addresses remain distinct. */
    addr_type &= 1u;
    for (unsigned i = 0; i < QBT_STYLUS_CACHE_SLOTS; ++i) {
        if (cache->entries[i].valid && cache->entries[i].addr_type == addr_type &&
            qbt_adv_eq(cache->entries[i].mac_le, addr_le, 6u)) {
            cache->entries[i].profile_idx = profile_idx;
            return;
        }
    }
    const unsigned slot = cache->next_slot % QBT_STYLUS_CACHE_SLOTS;
    cache->entries[slot].valid = true;
    cache->entries[slot].addr_type = addr_type;
    qbt_adv_copy(cache->entries[slot].mac_le, addr_le, 6u);
    cache->entries[slot].profile_idx = profile_idx;
    cache->next_slot = (slot + 1u) % QBT_STYLUS_CACHE_SLOTS;
}

static inline const qbt_stylus_adv_profile *qbt_adv_match_profile(
    const qbt_stylus_adv_profile *profiles, unsigned profile_count,
    const qbt_stylus_adv_target *target,
    qbt_stylus_adv_cache *cache,
    uint8_t addr_type, const uint8_t addr_le[6],
    const uint8_t *ad, unsigned ad_len) {
    if (!profiles || !profile_count) return NULL;

    /* 1. Exact MAC match from board dock / latched state (highest priority). */
    if (addr_type > 3u) return NULL;
    if (target && target->has_mac) {
        if (target->profile_idx >= profile_count) return NULL;
        const qbt_stylus_adv_profile *p = &profiles[target->profile_idx];
        return (p->addr_type == QBT_STYLUS_ADDR_TYPE_ANY || p->addr_type == addr_type) &&
                qbt_adv_eq(addr_le, target->mac_le, 6u) ? p : NULL;
    }

    /* 2. Profile-driven exact-name / OUI matching; learns MAC for subsequent nameless ADV_INDs. */
    for (unsigned i = 0; i < profile_count; ++i) {
        const qbt_stylus_adv_profile *p = &profiles[i];
        const bool has_name = p->match_name && p->match_name[0] != '\0';
        const bool has_oui = qbt_adv_oui_enabled(p->match_oui);
        if (!has_name && !has_oui) continue;
        if (p->addr_type != QBT_STYLUS_ADDR_TYPE_ANY && p->addr_type != addr_type) continue;
        if (has_oui && (addr_type == 0xffu || !qbt_adv_oui_matches_le(addr_le, p->match_oui))) continue;
        if (has_name && !qbt_adv_data_has_name(ad, ad_len, p->match_name)) continue;
        if (addr_type != 0xffu) qbt_adv_cache_learn(cache, addr_type, addr_le, i);
        return p;
    }

    /* 3. Learned MAC cache (populated when SCAN_RSP or an earlier ADV_IND matched step 2). */
    if (cache) {
        for (unsigned i = 0; i < QBT_STYLUS_CACHE_SLOTS; ++i) {
            if (!cache->entries[i].valid || cache->entries[i].addr_type != (addr_type & 1u)) continue;
            if (cache->entries[i].profile_idx >= profile_count) continue;
            if (!qbt_adv_eq(cache->entries[i].mac_le, addr_le, 6u)) continue;
            const qbt_stylus_adv_profile *p = &profiles[cache->entries[i].profile_idx];
            if (p->addr_type == QBT_STYLUS_ADDR_TYPE_ANY || p->addr_type == addr_type)
                return p;
        }
    }
    return NULL;
}

static inline unsigned qbt_adv_build_payload(const qbt_stylus_adv_profile *p,
                                             bool is_scan_rsp,
                                             uint8_t *out, unsigned max_len) {
    unsigned used = 0;
    if (!p || !out || max_len == 0u) return 0;

    if (!is_scan_rsp) {
        if (p->flags && used + 3u <= max_len) {
            out[used++] = 2u;
            out[used++] = 0x01u; /* Flags */
            out[used++] = p->flags;
        }
        if (p->service_uuid16 && used + 4u <= max_len) {
            out[used++] = 3u;
            out[used++] = 0x03u; /* Complete List of 16-bit Service Class UUIDs */
            out[used++] = (uint8_t)(p->service_uuid16 & 0xffu);
            out[used++] = (uint8_t)(p->service_uuid16 >> 8);
        }
        if (p->appearance && used + 4u <= max_len) {
            out[used++] = 3u;
            out[used++] = 0x19u; /* Appearance */
            out[used++] = (uint8_t)(p->appearance & 0xffu);
            out[used++] = (uint8_t)(p->appearance >> 8);
        }
    }

    const unsigned full_name_len = qbt_adv_cstrlen(p->name);
    if (full_name_len > 0u && used + 3u <= max_len) {
        const unsigned remaining = max_len - used - 2u;
        const unsigned avail = remaining < 254u ? remaining : 254u;
        const unsigned copy_len = full_name_len <= avail ? full_name_len : avail;
        const uint8_t ad_type = (copy_len == full_name_len) ? 0x09u : 0x08u;
        out[used++] = (uint8_t)(copy_len + 1u);
        out[used++] = ad_type;
        qbt_adv_copy(out + used, (const uint8_t *)p->name, copy_len);
        used += copy_len;
    }

    if (is_scan_rsp) {
        if (p->service_uuid16 && used + 4u <= max_len) {
            out[used++] = 3u;
            out[used++] = 0x03u;
            out[used++] = (uint8_t)(p->service_uuid16 & 0xffu);
            out[used++] = (uint8_t)(p->service_uuid16 >> 8);
        }
        if (p->appearance && used + 4u <= max_len) {
            out[used++] = 3u;
            out[used++] = 0x19u;
            out[used++] = (uint8_t)(p->appearance & 0xffu);
            out[used++] = (uint8_t)(p->appearance >> 8);
        }
    }
    return used;
}

/*
 * Inspects a complete HCI Event packet (without H4 type byte 0x04) in in_evt[0..in_len-1].
 * Supports:
 *   - LE Meta Event (0x3E), Subevent 0x02 (LE Advertising Report)
 *   - LE Meta Event (0x3E), Subevent 0x0D (LE Extended Advertising Report)
 *
 * Returns true if at least one report was matched and rewritten into out_evt[0..*out_len-1].
 * Returns false (leaving original event to be forwarded verbatim) if profiles is NULL/empty,
 * no report matched, the input event is malformed, or the rewritten event exceeds 257 bytes.
 */
static inline bool qbt_ble_adv_fixup_event(
    const uint8_t *in_evt, unsigned in_len,
    uint8_t *out_evt, unsigned out_cap,
    const qbt_stylus_adv_profile *profiles, unsigned profile_count,
    const qbt_stylus_adv_target *target,
    qbt_stylus_adv_cache *cache,
    unsigned *out_len) {
    if (!in_evt || !out_evt || !out_len || !profiles || !profile_count ||
        in_len < 4u || out_cap < 4u) {
        return false;
    }
    if (in_evt[0] != 0x3eu) return false;
    if ((unsigned)in_evt[1] + 2u != in_len) return false;

    const uint8_t subevent = in_evt[2];
    const uint8_t num_reports = in_evt[3];
    if ((subevent != 0x02u && subevent != 0x0du) || num_reports == 0u) return false;

    const unsigned max_evt = out_cap < 257u ? out_cap : 257u;
    const bool ext = subevent == 0x0du;
    /* Legacy has a 9-byte prefix and trailing RSSI. Extended puts RSSI
     * inside its 24-byte prefix. Both end the prefix with Data_Length. */
    const unsigned prefix = ext ? 24u : 9u;
    const unsigned overhead = ext ? 24u : 10u;
    const unsigned addr_offset = ext ? 3u : 2u;
    qbt_stylus_adv_cache trial;
    if (cache) trial = *cache;
    /* A controller can batch ADV_IND before the SCAN_RSP containing the only
     * complete name. Learn the typed address first, then emit in wire order. */
    const unsigned passes = num_reports > 1u && cache && (!target || !target->has_mac) ? 2u : 1u;
    unsigned out_off = 4u;
    bool rewrote_any = false;
    for (unsigned pass = 0; pass < passes; ++pass) {
        unsigned in_off = 4u;
        for (unsigned r = 0; r < num_reports; ++r) {
            if (in_off + overhead > in_len) return false;
            const uint8_t *report = in_evt + in_off;
            const unsigned data_len = report[prefix - 1u];
            const unsigned raw = overhead + data_len;
            if (in_off + raw > in_len) return false;
            in_off += raw;

            const unsigned type = report[0] | (ext ? ((unsigned)report[1] << 8) : 0u);
            const bool legacy = !ext || (type & 0x10u) != 0u;
            if (legacy && data_len > 31u) return false;
            const bool complete = !ext || (type & 0x60u) == 0u;
            const bool scan = ext ? (type & 8u) != 0u : type == 4u;
            const bool connectable = ext ? (type & 5u) == 1u : type == 0u;
            const qbt_stylus_adv_profile *prof = NULL;
            if (complete && (scan || connectable)) {
                prof = qbt_adv_match_profile(profiles, profile_count, target, cache ? &trial : NULL,
                                             report[addr_offset - 1u], report + addr_offset,
                                             report + prefix, data_len);
            }
            if (pass + 1u < passes) continue;

            if (prof) {
                uint8_t rebuilt[64];
                const unsigned cap = legacy ? 31u : (unsigned)sizeof(rebuilt);
                const unsigned len = qbt_adv_build_payload(prof, scan, rebuilt, cap);
                /* Reserve all remaining reports, including unrelated keyboards. */
                if (len && out_off + overhead + len + (in_len - in_off) <= max_evt) {
                    qbt_adv_copy(out_evt + out_off, report, prefix - 1u);
                    out_evt[out_off + prefix - 1u] = (uint8_t)len;
                    qbt_adv_copy(out_evt + out_off + prefix, rebuilt, len);
                    if (!ext) out_evt[out_off + prefix + len] = report[prefix + data_len];
                    out_off += overhead + len;
                    rewrote_any = true;
                    continue;
                }
            }
            if (out_off + raw > max_evt) return false;
            qbt_adv_copy(out_evt + out_off, report, raw);
            out_off += raw;
        }
        if (in_off != in_len) return false;
    }
    if (!rewrote_any) return false;
    if (cache) *cache = trial;
    qbt_adv_copy(out_evt, in_evt, 4u);
    out_evt[1] = (uint8_t)(out_off - 2u);
    *out_len = out_off;
    return true;
}

#ifdef __cplusplus
}
#endif

#endif
