// SPDX-License-Identifier: BSD-2-Clause-Patent
// One explicit observation of sheng boot metadata. Match the supported
// layout in tools/sheng-slots/sheng_gpt.py. Never follow on-disk pointers.
#include "ShengSlotObserver.h"
#include <stdint.h>
#include <string.h>
#include <sys/param.h>
#include <sys/errno.h>
#ifdef SHENG_SLOT_DISABLED
int sheng_slot_status(char *line, size_t capacity)
{
    if (line && capacity) line[0] = 0;
    return ENOTSUP;
}
#else
#include <sys/systm.h>
#include <sys/reboot.h>
#include <IOKit/IOLib.h>
#include <mach/mach_time.h>
#include <machine/machine_routines.h>
#include "BootTime.h"

extern int get_preemption_level(void);
extern int native_ufs_query_desc(uint8_t, uint8_t, void *, uint32_t, uint32_t *) __attribute__((weak_import));
extern int native_ufs_part_read(uint32_t, uint64_t, uint32_t, void *) __attribute__((weak_import));
extern volatile uint32_t native_ufs_blocks_published __attribute__((weak_import));
extern volatile uint32_t sheng_system_sleeping __attribute__((weak_import));
extern volatile int32_t sheng_sleep_stats[8] __attribute__((weak_import));

enum {
    Block = 4096, HeaderBytes = 92, EntryBytes = 128, MaxEntries = 128,
    TableBytes = MaxEntries * EntryBytes, TableBlocks = TableBytes / Block,
    FrontBlocks = 2 + TableBlocks, TailBlocks = 1 + TableBlocks,
    BootBlocks = 192 * 1024 * 1024 / Block, LastLun = 5, BudgetMs = 1000
};

struct slot_window {
    // An unaligned destination forces ShengUfs to use its own DMA staging
    // buffer, keeping a timed-out command away from freed observer memory.
    uint8_t pad;
    uint8_t front[FrontBlocks * Block], tail[TailBlocks * Block];
};

struct slot_request {
    uint64_t start;
    int32_t will_sleep, slept, woke;
};

struct slot_pair {
    unsigned a, b;
};

static unsigned observing;

// No lock waits or retry loops. Bound admission of new commands and discard
// results spanning a transition, including a complete dark sleep. ShengUfs
// owns the slot wait and timeouts of commands already in progress.
static int checkpoint(const struct slot_request *r)
{
    if (!ml_get_interrupts_enabled() || ml_at_interrupt_context() || get_preemption_level() ||
        ml_is_quiescing() || get_system_inshutdown() || get_system_inuserspacereboot() ||
        !__atomic_load_n(&native_ufs_blocks_published, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&sheng_sleep_stats[0], __ATOMIC_ACQUIRE) != 2 ||
        __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&sheng_sleep_stats[6], __ATOMIC_ACQUIRE) != r->will_sleep ||
        __atomic_load_n(&sheng_sleep_stats[1], __ATOMIC_ACQUIRE) != r->slept ||
        __atomic_load_n(&sheng_sleep_stats[7], __ATOMIC_ACQUIRE) != r->woke) return EBUSY;
    return boot_mach_ms(mach_absolute_time() - r->start) >= BudgetMs ? ETIMEDOUT : 0;
}

// Read-only UFS UNIT descriptor. bLogicalBlockSize is an exponent and
// qLogicalBlockCount is big-endian. LUN 0 belongs to userdata. Exclude the
// dedicated hardware boot units and LUs too small for even one boot image.
static int unit_blocks(const struct slot_request *r, uint8_t lun, uint32_t *blocks)
{
    uint8_t unit[255] = {0};
    uint32_t length = 0;
    *blocks = 0;
    int error = checkpoint(r);
    if (error) return error;
    if (native_ufs_query_desc(2, lun, unit, sizeof unit, &length) != 0) return EIO;
    // bLUEnable 2 is an enabled HPB unit (Linux LU_ENABLED_HPB_FUNC).
    // Only ordinary READ(10) requests are needed for its metadata.
    if (length < 0x23 || length != unit[0] || unit[1] != 2 || unit[2] != lun ||
        unit[3] > 2 || unit[4] > 2 || (unit[3] == 2 && length < 0x29)) return EBADMSG;
    if (!unit[3] || unit[4]) return 0;
    uint64_t count = 0;
    for (unsigned i = 0; i < 8; ++i) count = (count << 8) | unit[0x0b + i];
    if (unit[0x0a] != 12 || !count || count > UINT32_MAX) return EBADMSG;
    if (count >= BootBlocks + FrontBlocks + TailBlocks) *blocks = (uint32_t)count;
    return 0;
}

static uint32_t little32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t little64(const uint8_t *p)
{
    return little32(p) | ((uint64_t)little32(p + 4) << 32);
}

static int all_zero(const uint8_t *p, unsigned n)
{
    for (unsigned i = 0; i < n; ++i) if (p[i]) return 0;
    return 1;
}

static uint32_t gpt_crc(const uint8_t *p, unsigned n, int header)
{
    uint32_t crc = UINT32_MAX;
    for (unsigned i = 0; i < n; ++i) {
        if (!header || i < 16 || i >= 20) crc ^= p[i];
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ ((0u - (crc & 1u)) & 0xedb88320u);
    }
    return ~crc;
}

static int valid_mbr(const uint8_t *m, uint32_t blocks)
{
    const uint32_t size = little32(m + 458);
    return m[510] == 0x55 && m[511] == 0xaa && m[450] == 0xee &&
           little32(m + 454) == 1 && (size == blocks - 1 || size == UINT32_MAX) && all_zero(m + 462, 48);
}

static int valid_header(const uint8_t *h, uint32_t blocks, int alternate)
{
    const uint64_t first = little64(h + 40), last = little64(h + 48);
    const uint32_t count = little32(h + 80);
    return !memcmp(h, "EFI PART", 8) && little32(h + 8) == 0x10000 && little32(h + 12) == HeaderBytes &&
           little32(h + 16) == gpt_crc(h, HeaderBytes, 1) && !little32(h + 20) &&
           little64(h + 24) == (alternate ? blocks - 1 : 1) && little64(h + 32) == (alternate ? 1 : blocks - 1) &&
           first >= FrontBlocks && first <= last && last < blocks - TailBlocks && !all_zero(h + 56, 16) &&
           little64(h + 72) == (alternate ? blocks - TailBlocks : 2) &&
           count && count <= MaxEntries && !(count % (Block / EntryBytes)) && little32(h + 84) == EntryBytes;
}

static uint8_t folded(uint8_t c)
{
    return c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c;
}

// GPT names here are printable ASCII in 36 UTF-16LE code units. Interior
// NULs may only be followed by zero padding. Accept full-width labels.
static int label(const uint8_t *raw, char out[37])
{
    unsigned n = 0;
    for (; n < 36 && raw[2 * n]; ++n) {
        uint8_t c = raw[2 * n];
        if (raw[2 * n + 1] || c < 32 || c > 126) return 0;
        out[n] = (char)folded(c);
    }
    out[n] = 0;
    return n && out[0] != ' ' && out[n - 1] != ' ' && all_zero(raw + 2 * n, 72 - 2 * n);
}

static int same_label(const uint8_t *previous, const char *lower)
{
    for (unsigned i = 0; i < 36; ++i) {
        if (folded(previous[2 * i]) != lower[i]) return 0;
        if (!lower[i]) break;
    }
    return 1;
}

// ENOENT is reserved for a well-formed unrelated table. Reject a split or
// duplicate boot pair even when another LUN has a complete one.
static int decode(const uint8_t *entries, unsigned count, uint64_t first, uint64_t last, struct slot_pair *pair)
{
    static const char required[8][14] = {
        "boot_a", "boot_b", "init_boot_a", "init_boot_b", "vendor_boot_a", "vendor_boot_b", "dtbo_a", "dtbo_b"
    };
    unsigned seen = 0;
    for (unsigned i = 0; i < count; ++i) {
        const uint8_t *e = entries + i * EntryBytes;
        if (all_zero(e, 16)) continue;
        uint64_t start = little64(e + 32), end = little64(e + 40);
        char name[37];
        if (all_zero(e + 16, 16) || start < first || start > end || end > last ||
            !label(e + 56, name) || !strcmp(name, "userdata")) return EBADMSG;
        for (unsigned j = 0; j < i; ++j) {
            const uint8_t *prev = entries + j * EntryBytes;
            if (all_zero(prev, 16)) continue;
            if (!memcmp(prev + 16, e + 16, 16) || same_label(prev + 56, name) ||
                (start <= little64(prev + 40) && little64(prev + 32) <= end)) return EBADMSG;
        }
        for (unsigned j = 0; j < 8; ++j) {
            if (strcmp(name, required[j])) continue;
            seen |= 1u << j;
            if (j < 2) {
                for (unsigned k = 0; k < 6; ++k) if (e[56 + 2 * k] != name[k]) return EBADMSG;
                if (end - start + 1 != BootBlocks) return EBADMSG;
                // GPT attribute bits 48..55. Preserve exhausted retry counts.
                if (j == 0) pair->a = e[54];
                else pair->b = e[54];
            }
            break;
        }
    }
    if (!(seen & 3u)) return ENOENT;
    if (seen != 0xffu || !((pair->a ^ pair->b) & 4u) ||
        !(((pair->a & 4u) ? pair->a : pair->b) & 3u) ||
        (pair->a & 0xc0u) == 0xc0u || (pair->b & 0xc0u) == 0xc0u) return EBADMSG;
    return 0;
}

static int inspect_unit(const struct slot_request *r, uint8_t lun, uint32_t blocks,
                        struct slot_window *w, struct slot_pair *pair)
{
    uint8_t *primary = w->front + Block, *backup = w->tail + TableBytes;
    uint8_t *entries = w->front + 2 * Block;
    int error = checkpoint(r);
    if (error) return error;
    if (native_ufs_part_read(lun, 0, 2, w->front) != 1) return EIO;
    if (!valid_mbr(w->front, blocks) || !valid_header(primary, blocks, 0)) return EBADMSG;
    if ((error = checkpoint(r))) return error;
    if (native_ufs_part_read(lun, blocks - 1, 1, backup) != 1) return EIO;
    // Small tables reserve the same four blocks. Only declared entries
    // participate in either CRC, the byte comparison and name discovery.
    const unsigned count = little32(primary + 80), bytes = count * EntryBytes;
    if (!valid_header(backup, blocks, 1) || memcmp(primary + 40, backup + 40, 32) ||
        little32(backup + 80) != count) return EBADMSG;
    if ((error = checkpoint(r))) return error;
    if (native_ufs_part_read(lun, 2, TableBlocks, entries) != 1) return EIO;
    if (gpt_crc(entries, bytes, 0) != little32(primary + 88)) return EBADMSG;
    if ((error = checkpoint(r))) return error;
    if (native_ufs_part_read(lun, blocks - TailBlocks, TableBlocks, w->tail) != 1) return EIO;
    if (gpt_crc(w->tail, bytes, 0) != little32(backup + 88) || memcmp(entries, w->tail, bytes)) return EBADMSG;
    return decode(entries, count, little64(primary + 40), little64(primary + 48), pair);
}

static int observe(const struct slot_request *r, struct slot_window *w, struct slot_pair *result)
{
    int found = 0;
    for (uint8_t lun = 1; lun <= LastLun; ++lun) {
        uint32_t blocks;
        int error = unit_blocks(r, lun, &blocks);
        if (error) return error;
        if (!blocks) continue;
        struct slot_pair pair = {0};
        memset(w, 0, sizeof *w);
        error = inspect_unit(r, lun, blocks, w, &pair);
        if (error == ENOENT) continue;
        if (error) return error;
        if (found) return EBADMSG;
        *result = pair;
        found = 1;
    }
    return found ? 0 : ENOENT;
}

int sheng_slot_status(char *line, size_t capacity)
{
    if (!line) return EINVAL;
    memset(line, 0, capacity < SHENG_SLOT_STATUS_BYTES ? capacity : SHENG_SLOT_STATUS_BYTES);
    if (capacity < SHENG_SLOT_STATUS_BYTES) return EINVAL;
    if (!native_ufs_query_desc || !native_ufs_part_read || !&native_ufs_blocks_published ||
        !&sheng_system_sleeping || !&sheng_sleep_stats) return ENOTSUP;
    if (__atomic_exchange_n(&observing, 1u, __ATOMIC_ACQUIRE)) return EBUSY;
    const struct slot_request r = {
        mach_absolute_time(), __atomic_load_n(&sheng_sleep_stats[6], __ATOMIC_ACQUIRE),
        __atomic_load_n(&sheng_sleep_stats[1], __ATOMIC_ACQUIRE),
        __atomic_load_n(&sheng_sleep_stats[7], __ATOMIC_ACQUIRE)
    };
    struct slot_pair pair = {0};
    int error = checkpoint(&r);
    if (!error) {
        struct slot_window *w = IOMallocData(sizeof *w);
        if (!w) error = ENOMEM;
        else {
            error = observe(&r, w, &pair);
            memset(w, 0, sizeof *w);
            IOFreeData(w, sizeof *w);
        }
    }
    if (!error) {
        const unsigned a = pair.a, b = pair.b;
        int n = snprintf(line, SHENG_SLOT_STATUS_BYTES,
                         "slots-v1 active=%c a_priority=%u a_retries=%u a_successful=%u a_unbootable=%u "
                         "b_priority=%u b_retries=%u b_successful=%u b_unbootable=%u",
                         (a & 4u) ? 'a' : 'b', a & 3u, (a >> 3) & 7u, (a >> 6) & 1u, a >> 7,
                         b & 3u, (b >> 3) & 7u, (b >> 6) & 1u, b >> 7);
        error = n == (int)SHENG_SLOT_STATUS_BYTES - 1 ? checkpoint(&r) : EOVERFLOW;
        if (error) memset(line, 0, SHENG_SLOT_STATUS_BYTES);
    }
    __atomic_store_n(&observing, 0u, __ATOMIC_RELEASE);
    return error;
}
#endif
