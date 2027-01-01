// SPDX-License-Identifier: BSD-2-Clause-Patent
// Fixed 26C5035r layout. The caller provides the platform SHA-256 adapter
// int shota_sha256(const unsigned char *, unsigned, unsigned char out[32])
// before including this header. Only a return value of one means success.
#ifndef SHENG_OTA_GEOMETRY_H
#define SHENG_OTA_GEOMETRY_H
#include "ShengOtaLayout.h"

#if SHOTA_BLOCK != 4096u || SHOTA_USER_FIRST != 3094592u || SHOTA_USER_LAST != 64007162u || \
    SHOTA_DATA_FIRST != 8693098u || SHOTA_DATA_PAGES != 55050240u || \
    SHOTA_FIRST != 63746048u || SHOTA_BANK0 != 63746304u || SHOTA_BANK1 != 63795456u || \
    SHOTA_BANK_BLOCKS != 49152u || SHOTA_END != 63844608u
#error Review the sheng OTA geometry before changing the supported layout
#endif

static inline int shota_geo_same(const unsigned char *a, const unsigned char *b, unsigned n)
{
    for (unsigned i = 0; i < n; ++i) if (a[i] != b[i]) return 0;
    return 1;
}

static inline int shota_geo_fill(const unsigned char *p, unsigned n, unsigned value)
{
    for (unsigned i = 0; i < n; ++i) if (p[i] != value) return 0;
    return 1;
}

static inline int shota_geo_id(const unsigned char *p, unsigned n)
{
    return !shota_geo_fill(p, n, 0) && !shota_geo_fill(p, n, 255);
}

static inline int shota_geo_magic(const unsigned char *p, const char *magic)
{
    for (unsigned i = 0; i < 8; ++i) if (p[i] != (unsigned char)magic[i]) return 0;
    return 1;
}

// Use only fixed buffer locations. The table has a four-block reservation,
// but Qualcomm ptool can declare fewer whole blocks of entries.
static inline int shota_geo_header(const unsigned char *h, const unsigned char *entries,
                                   unsigned long long blocks, int backup)
{
    unsigned count = shota_u32(h + 80);
    unsigned char copy[92];
    if (!shota_geo_magic(h, "EFI PART") || shota_u32(h + 8) != 0x10000u ||
        shota_u32(h + 12) != 92 || shota_u32(h + 20) ||
        shota_u64(h + 24) != (backup ? blocks - 1 : 1) ||
        shota_u64(h + 32) != (backup ? 1 : blocks - 1) ||
        shota_u64(h + 40) < 6 || shota_u64(h + 40) > SHOTA_USER_FIRST ||
        shota_u64(h + 48) != SHOTA_USER_LAST || !shota_geo_id(h + 56, 16) ||
        shota_u64(h + 72) != (backup ? blocks - 5 : 2) ||
        !count || count > 128 || count % 32 || shota_u32(h + 84) != 128) return 0;
    for (unsigned i = 0; i < 92; ++i) copy[i] = (i >= 16 && i < 20) ? 0 : h[i];
    return shota_crc32(copy, 92) == shota_u32(h + 16) &&
           shota_crc32(entries, count * 128u) == shota_u32(h + 88);
}

static inline unsigned shota_geo_lower(unsigned c)
{
    return c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c;
}

static inline int shota_geo_label(const unsigned char *name, const char *expected, int fold)
{
    for (unsigned i = 0; i < 36; ++i) {
        unsigned c = name[2 * i];
        if ((fold ? shota_geo_lower(c) : c) != (unsigned char)expected[i]) return 0;
        if (!c) return 1;
    }
    return 0;
}

static inline int shota_geo_partitions(const unsigned char *h, const unsigned char *entries)
{
    unsigned count = shota_u32(h + 80);
    int found = 0;
    for (unsigned i = 0; i < count; ++i) {
        const unsigned char *e = entries + i * 128u;
        const unsigned char *name = e + 56;
        unsigned long long first = shota_u64(e + 32), last = shota_u64(e + 40);
        unsigned length = 0;
        if (shota_geo_fill(e, 16, 0)) continue;
        if (!shota_geo_id(e + 16, 16) || shota_geo_same(e + 16, h + 56, 16) ||
            first < shota_u64(h + 40) || last > SHOTA_USER_LAST || first > last) return 0;
        for (unsigned j = 0; j < 36; ++j) {
            unsigned c = name[2 * j];
            if (name[2 * j + 1] || (c && (length != j || c < 32 || c > 126))) return 0;
            if (c) ++length;
        }
        if (!length || name[0] == ' ' || name[2 * (length - 1)] == ' ' ||
            shota_geo_label(name, "boot_a", 1) || shota_geo_label(name, "boot_b", 1)) return 0;
        for (unsigned k = 0; k < i; ++k) {
            const unsigned char *other = entries + k * 128u;
            unsigned j = 0;
            if (shota_geo_fill(other, 16, 0)) continue;
            if (shota_geo_same(e + 16, other + 16, 16) ||
                (first <= shota_u64(other + 40) && shota_u64(other + 32) <= last)) return 0;
            while (j < 36 && shota_geo_lower(name[2 * j]) == shota_geo_lower(other[56 + 2 * j])) ++j;
            if (j == 36) return 0;
        }
        if (shota_geo_label(name, "userdata", 0)) {
            if (found || first != SHOTA_USER_FIRST || last != SHOTA_USER_LAST) return 0;
            found = 1;
        }
    }
    return found;
}

// Pin the complete generated manifest, including offsets, sizes, names,
// hashes and padding. The host check reconstructs it from the six public
// policy digests. Never use a manifest offset to select a physical block.
static inline int shota_geo_root(const unsigned char *root)
{
    static const unsigned char expected[32] = {
        0x7f,0xe4,0x87,0x8a,0x7b,0xf2,0x51,0xfc,0x9c,0xb6,0xa7,0x39,0xfa,0xb0,0x8e,0x22,
        0xdb,0x71,0x21,0x33,0xa2,0x4c,0xa6,0x1d,0x8f,0x95,0xb0,0x7f,0xd2,0x05,0xf2,0x76
    };
    unsigned char digest[32];
    unsigned long long size = shota_u64(root + 16);
    return shota_geo_magic(root, "SHNGROOT") && shota_u32(root + 8) == 2 &&
           shota_u32(root + 12) == 6 && size == 17603493888ULL &&
           SHOTA_USER_FIRST + size / SHOTA_BLOCK + 1024ULL <= SHOTA_DATA_FIRST &&
           shota_geo_same(root + 4064, expected, 32) &&
           shota_sha256(root, 4064, digest) == 1 && shota_geo_same(digest, expected, 32);
}

// LUN 0 only. The caller reads exactly 6 front blocks, 5 tail blocks and one
// block at each fixed root/Data start. Identity is a separate private buffer.
static inline int shota_geometry(const unsigned char *front, const unsigned char *tail,
                                 unsigned long long blocks, const unsigned char *root,
                                 const unsigned char *data, unsigned char identity[48])
{
    if (!identity) return 0;
    for (unsigned i = 0; i < 48; ++i) identity[i] = 0;
    if (!front || !tail || !root || !data || blocks != SHOTA_USER_LAST + 6ULL) return 0;
    const unsigned char *h = front + SHOTA_BLOCK, *backup = tail + 4u * SHOTA_BLOCK;
    const unsigned char *entries = front + 2u * SHOTA_BLOCK;
    if (front[510] != 0x55 || front[511] != 0xaa || front[450] != 0xee ||
        shota_u32(front + 454) != 1 ||
        (shota_u32(front + 458) != blocks - 1 && shota_u32(front + 458) != 0xffffffffu) ||
        !shota_geo_fill(front + 462, 48, 0)) return 0;
    if (!shota_geo_header(h, entries, blocks, 0) || !shota_geo_header(backup, tail, blocks, 1) ||
        !shota_geo_same(h + 40, backup + 40, 32) || shota_u32(h + 80) != shota_u32(backup + 80) ||
        !shota_geo_same(entries, tail, shota_u32(h + 80) * 128u) ||
        !shota_geo_partitions(h, entries) || !shota_geo_root(root)) return 0;
    if (!shota_geo_magic(data, "SHNGDATA") || shota_u32(data + 8) != 1 ||
        shota_u32(data + 12) != 64 || shota_u64(data + 16) != SHOTA_DATA_PAGES ||
        !shota_geo_id(data + 24, 32) || shota_crc32(data, 60) != shota_u32(data + 60) ||
        !shota_geo_fill(data + 64, SHOTA_BLOCK - 64u, 0)) return 0;
    for (unsigned i = 0; i < 16; ++i) identity[i] = h[56 + i];
    for (unsigned i = 0; i < 32; ++i) identity[16 + i] = data[24 + i];
    return 1;
}
#endif
