// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included at the end of the pinned NativeUfs.cpp only in the OTA overlay.
// Keep the original hostInWindow and hostWrite4k grants completely separate.
#include "ShengOtaStore.h"
#include <sys/reboot.h>

#if !defined(XNU_TARGET_OS_OSX) || !XNU_TARGET_OS_OSX || !defined(TARGET_OS_OSX) || !TARGET_OS_OSX || \
    !defined(NATIVE_UFS_SOURCE_API) || !NATIVE_UFS_SOURCE_API || !defined(NATIVE_VERIFIED_BLOCK) || \
    !NATIVE_VERIFIED_BLOCK || !defined(NATIVE_VERIFIED_BLOCK_MULTI_POLICY) || !NATIVE_VERIFIED_BLOCK_MULTI_POLICY
#error The OTA store requires the authenticated sheng macOS source driver
#endif

extern "C" {
extern uint64_t max_mem;
extern volatile uint32_t sheng_system_sleeping;
extern volatile int32_t sheng_sleep_stats[8];
extern volatile uint32_t native_data_persist_state, native_data_persist_header;
extern volatile uint32_t native_data_persist_gpt, native_data_persist_gpt_after;
extern volatile uint64_t native_data_persist_pages, native_data_persist_errors, native_data_persist_first_lba;
extern uint8_t native_ram_block_seed_sha256[32];
int get_preemption_level(void);
boolean_t ml_is_quiescing(void);
#if defined(HIBERNATION) && HIBERNATION
extern uint32_t gIOHibernateState;
#endif
}

namespace shota_storage {
static inline int shota_sha256(const unsigned char *data, unsigned size, unsigned char out[32])
{
    SHA256_CTX context;
    SHA256_Init(&context);
    SHA256_Update(&context, data, size);
    SHA256_Final(out, &context);
    return 1;
}
#include "ShengOtaGeometry.h"

constexpr unsigned kMax = SHOTA_STORE_MAX_BLOCKS;
constexpr unsigned kTotal = SHOTA_USER_LAST + 6u;
constexpr unsigned kMetadata = 13u * SHOTA_BLOCK;
constexpr unsigned kWindow = 1u + (SHOTA_DATA_PAGES + 32767u) / 32768u + SHOTA_DATA_PAGES;
static_assert(kMax * SHOTA_BLOCK <= kDataMax && kMax <= 255, "OTA transfer must fit one UFS slot");
static_assert(kLogReserveBlocks == 8192 && kExportBlocks == 65536, "review log reservation");
static_assert(SHOTA_DATA_FIRST + kWindow <= SHOTA_FIRST &&
              SHOTA_END <= SHOTA_USER_LAST + 1ULL - kLogReserveBlocks - kExportBlocks,
              "OTA must stay outside Data, export and log");

// The owner is published before any I/O and released only after cleanup.
// A timed-out slot with unresolved DMA ownership stays quarantined.
static thread_t owner;
static unsigned inFlight, unsafeDma;
static struct {
    uint64_t deadline;
    int32_t will, slept, woke;
    uint8_t *scratch;
    uint8_t identity[48], records[2][SHOTA_BLOCK];
    unsigned seen, target, alternate, written, checked;
    bool failed, allowed, sealed, committed;
} session;

static bool ours()
{
    thread_t held = __atomic_load_n(&owner, __ATOMIC_ACQUIRE);
    return held != nullptr && held == current_thread();
}

static bool live()
{
    if (!ours() || session.failed || __atomic_load_n(&unsafeDma, __ATOMIC_ACQUIRE) ||
        !ml_get_interrupts_enabled() || ml_at_interrupt_context() || get_preemption_level() ||
        ml_is_quiescing() || get_system_inshutdown() || get_system_inuserspacereboot() ||
        mach_absolute_time() >= session.deadline ||
        __atomic_load_n(&sheng_sleep_stats[0], __ATOMIC_ACQUIRE) != 2 ||
        __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(&sheng_sleep_stats[6], __ATOMIC_ACQUIRE) != session.will ||
        __atomic_load_n(&sheng_sleep_stats[1], __ATOMIC_ACQUIRE) != session.slept ||
        __atomic_load_n(&sheng_sleep_stats[7], __ATOMIC_ACQUIRE) != session.woke) return false;
#if defined(HIBERNATION) && HIBERNATION
    if (__atomic_load_n(&gIOHibernateState, __ATOMIC_ACQUIRE)) return false;
#endif
    return !gHostPanic && gHost.ready && !gHost.poisoned && gSlotLock && gSlotCount >= 3 &&
           !gUfsProbing && __atomic_load_n(&native_ufs_blocks_published, __ATOMIC_ACQUIRE) == 3 &&
           !__atomic_load_n(&native_ufs_block_failures, __ATOMIC_ACQUIRE) &&
           __atomic_load_n(&native_data_persist_state, __ATOMIC_ACQUIRE) == 2 &&
           !__atomic_load_n(&native_data_persist_errors, __ATOMIC_ACQUIRE) &&
           !native_data_persist_header && !native_data_persist_gpt && !native_data_persist_gpt_after &&
           native_data_persist_pages == SHOTA_DATA_PAGES && native_data_persist_first_lba == SHOTA_DATA_FIRST;
}

static bool profile()
{
    // max_mem is XNU's usable memory, not the printed DIMM size. Validate
    // the 8 GiB maintenance build independently in the board entry point.
    return PAGE_SIZE == 16384 && max_mem >= (6ULL << 30) && max_mem <= (8ULL << 30) &&
           storeMode() == 2 && reserveBlocks() == 262144 && gStoreGeometry.valid &&
           gStoreGeometry.first == SHOTA_USER_FIRST && gStoreGeometry.last == SHOTA_USER_LAST &&
           gStoreGeometry.imageBytes == 17603493888ULL && gStoreGeometry.entriesLba == 2 &&
           gStoreOpen && gStoreFirst == SHOTA_DATA_FIRST && gStoreBlocks == kWindow &&
           gStoreRegionFirst == gStoreFirst && gStoreRegionBlocks == gStoreBlocks &&
           (!gLogOpen || (gLogFirst == SHOTA_USER_LAST + 1ULL - kLogReserveBlocks - kExportBlocks &&
                          gLogBlocks == kLogReserveBlocks + kExportBlocks));
}

static bool within(unsigned index, unsigned count, unsigned start, unsigned size)
{
    return count && count <= kMax && index >= start && index - start < size && count <= size - (index - start);
}

static bool readable(unsigned rel, unsigned count)
{
    return within(rel, count, 0, 2) ||
           within(rel, count, SHOTA_BANK0 - SHOTA_FIRST, SHOTA_BANK_BLOCKS) ||
           within(rel, count, SHOTA_BANK1 - SHOTA_FIRST, SHOTA_BANK_BLOCKS);
}

static bool intact(const uint8_t *record)
{
    return !memcmp(record,"SHOTA1\r\n",8) && shota_u32(record+8)==1u &&
           shota_u32(record+12)==SHOTA_BLOCK && shota_u64(record+16)>0 &&
           !memcmp(record+32,session.identity,48) &&
           shota_u32(record + SHOTA_BLOCK_CRC) == shota_crc32(record, SHOTA_BLOCK_CRC);
}

static bool successor(unsigned slot,const uint8_t *r)
{
    if (slot>1u || !intact(r)) return false;
    const uint8_t *old=session.records[1u-slot];
    return intact(old) && shota_u64(r+16)==shota_u64(old+16)+1u &&
           ((shota_u64(r+16)-1u)&1u)==slot && shota_u64(r+24)>=shota_u64(old+24) &&
           !memcmp(old+32,r+32,112);
}

static unsigned bankStart()
{
    return (session.target == 0 ? SHOTA_BANK0 : SHOTA_BANK1) - SHOTA_FIRST;
}

enum class Command { Capacity, Front, Tail, Root, Data, Read, Stage, Publish, Sync };

// Every absolute address is derived here. No caller-supplied LUN, SCSI
// opcode, PRD, DMA address, CDB, or full-disk write interface.
static bool transfer(Command op, unsigned rel, unsigned count, uint8_t *dst, const uint8_t *src = nullptr)
{
    if (!live() || !profile() || count > kMax) return false;
    uint8_t cdb[16] = {};
    unsigned bytes = count * SHOTA_BLOCK, length = 10, lba = 0;
    const bool write = op == Command::Stage || op == Command::Publish;
    if (write && (!session.allowed || session.committed || !src || dst)) return false;
    switch (op) {
    case Command::Capacity:
        cdb[0] = 0x9e;
        cdb[1] = 0x10;
        cdb[13] = 32;
        length = 16;
        bytes = 32;
        break;
    case Command::Front:
        if (count != 6) return false;
        break;
    case Command::Tail:
        if (count != 5) return false;
        lba = kTotal - 5;
        break;
    case Command::Root:
    case Command::Data:
        if (count != 1) return false;
        lba = op == Command::Root ? SHOTA_USER_FIRST : SHOTA_DATA_FIRST;
        break;
    case Command::Read:
        if (!readable(rel, count)) return false;
        lba = SHOTA_FIRST + rel;
        break;
    case Command::Stage:
        if (session.target > 1 || session.sealed || rel != bankStart() + session.written ||
            !within(rel, count, bankStart(), SHOTA_BANK_BLOCKS)) return false;
        lba = SHOTA_FIRST + rel;
        break;
    case Command::Publish:
        if (rel > 1 || rel != session.alternate || count != 1 || !successor(rel,src) ||
            !intact(session.records[1 - rel]) || !session.sealed || session.checked != session.written)
            return false;
        lba = SHOTA_FIRST + rel;
        break;
    case Command::Sync:
        if (count || !session.allowed) return false;
        cdb[0] = 0x35;
        break;
    default:
        return false;
    }
    if (!cdb[0]) {
        cdb[0] = write ? 0x2a : 0x28;
        cdb[1] = write ? 0x08 : 0; // forced unit access on every write
        putBe32(cdb + 2, lba);
        cdb[8] = static_cast<uint8_t>(count);
    }
    if (!write && bytes && !dst) return false;
    UfsSlot slot = {};
    bool pooled = false;
    if (!hostSlotTryTake(&slot, &pooled)) return false;
    bool ok = false;
    if (live() && hostClearUcd(slot)) {
        // Only the permanently owned DMA buffer is exposed to the device.
        // A timeout never leaves pointers into a syscall or freed allocation.
        if (write) memcpy(slot.data, src, bytes);
        else if (bytes) bzero(slot.data, bytes);
        if (live()) {
            uint32_t scsi = 0;
            __atomic_store_n(&inFlight, 1u, __ATOMIC_RELEASE);
            IOReturn status = hostScsiDir(slot, 0, cdb, length, write ? 1u : (bytes ? 2u : 0u),
                                          bytes, write ? 15000000u : 10000000u, &scsi);
            if (__atomic_load_n(&gOutstanding, __ATOMIC_ACQUIRE) & slot.bit) {
                __atomic_store_n(&unsafeDma, 1u, __ATOMIC_RELEASE);
                return false; // Never return a quarantined slot to a waiter.
            }
            __atomic_store_n(&inFlight, 0u, __ATOMIC_RELEASE);
            ok = status == kIOReturnSuccess && !scsi && live();
            if (ok && !write && bytes) memcpy(dst, slot.data, bytes);
        }
    }
    hostSlotGive(slot, pooled);
    return ok;
}

static bool geometry(uint8_t id[48])
{
    uint8_t *front = session.scratch, *tail = front + 6 * SHOTA_BLOCK;
    uint8_t *root = tail + 5 * SHOTA_BLOCK, *data = root + SHOTA_BLOCK;
    return transfer(Command::Capacity, 0, 0, front) && !loadBe32(front) &&
           loadBe32(front + 4) == kTotal - 1 && loadBe32(front + 8) == SHOTA_BLOCK &&
           transfer(Command::Front, 0, 6, front) && transfer(Command::Tail, 0, 5, tail) &&
           transfer(Command::Root, 0, 1, root) && transfer(Command::Data, 0, 1, data) &&
           shota_geometry(front, tail, kTotal, root, data, id) == 1 &&
           shota_u32(front + SHOTA_BLOCK + 16) == gStoreGeometry.headerCrc &&
           shota_u32(front + SHOTA_BLOCK + 80) == gStoreGeometry.entryCount &&
           shota_u32(front + SHOTA_BLOCK + 88) == gStoreGeometry.entriesCrc &&
           memcmp(id + 16, native_ram_block_seed_sha256, 32) == 0 && live();
}

static bool unchanged()
{
    uint8_t id[48];
    return geometry(id) && !memcmp(session.identity, id, sizeof id) &&
           transfer(Command::Read, 0, 2, session.scratch) &&
           !memcmp(session.records, session.scratch, sizeof session.records);
}

static int refuse()
{
    if (ours()) session.failed = true;
    return 0;
}
} // namespace shota_storage

extern "C" int shota_store_sleep_barrier(void)
{
    using namespace shota_storage;
    return !__atomic_load_n(&owner, __ATOMIC_ACQUIRE) && !__atomic_load_n(&inFlight, __ATOMIC_ACQUIRE) &&
           !__atomic_load_n(&unsafeDma, __ATOMIC_ACQUIRE);
}

extern "C" void shota_store_close(void)
{
    using namespace shota_storage;
    if (!ours()) return;
    if (session.scratch) {
        bzero(session.scratch, kMetadata);
        IOFreeData(session.scratch, kMetadata);
    }
    bzero(&session, sizeof session);
    __atomic_store_n(&owner, static_cast<thread_t>(nullptr), __ATOMIC_RELEASE);
}

extern "C" int shota_store_open(unsigned char identity[48])
{
    using namespace shota_storage;
    if (!identity) return 0;
    bzero(identity, 48);
    thread_t empty = nullptr, me = current_thread();
    if (!me || !__atomic_compare_exchange_n(&owner, &empty, me, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return 0;
    session.target = session.alternate = SHOTA_NONE;
    session.will = __atomic_load_n(&sheng_sleep_stats[6], __ATOMIC_ACQUIRE);
    session.slept = __atomic_load_n(&sheng_sleep_stats[1], __ATOMIC_ACQUIRE);
    session.woke = __atomic_load_n(&sheng_sleep_stats[7], __ATOMIC_ACQUIRE);
    clock_interval_to_deadline(180000, kMillisecondScale, &session.deadline);
    if (live() && profile()) session.scratch = static_cast<uint8_t *>(IOMallocData(kMetadata));
    if (!session.scratch || !geometry(session.identity)) {
        shota_store_close();
        return 0;
    }
    memcpy(identity, session.identity, 48);
    return 1;
}

extern "C" int shota_store_read(unsigned relative, unsigned blocks, void *dst)
{
    using namespace shota_storage;
    uint8_t *out = static_cast<uint8_t *>(dst);
    if (!live() || !out || !readable(relative, blocks) ||
        !transfer(Command::Read, relative, blocks, out)) return refuse();
    if (relative < 2) {
        for (unsigned i = 0; i < blocks; ++i) {
            unsigned slot = relative + i;
            if ((session.seen & (1u << slot)) && memcmp(session.records[slot], out, SHOTA_BLOCK)) return refuse();
            memcpy(session.records[slot], out, SHOTA_BLOCK);
            session.seen |= 1u << slot;
            out += SHOTA_BLOCK;
        }
    } else if (session.sealed && session.target <= 1 && relative == bankStart() + session.checked &&
               blocks <= session.written - session.checked) {
        session.checked += blocks;
    }
    return 1;
}

extern "C" int shota_store_permit(unsigned target_bank, unsigned record_slot)
{
    using namespace shota_storage;
    if (!live() || session.allowed || session.seen != 3 || record_slot > 1 ||
        (target_bank > 1 && target_bank != SHOTA_NONE) ||
        !intact(session.records[1 - record_slot]) || !unchanged()) return refuse();
    // Independently check the data destination against the intact on-disk
    // record, before using any selection made by the sysctl transaction.
    const uint8_t *current = session.records[1 - record_slot];
    const uint8_t good = current[SHOTA_GOOD];
    if (target_bank != SHOTA_NONE &&
        ((good > 1 && good != SHOTA_NONE) || current[SHOTA_PENDING] != SHOTA_NONE ||
         target_bank != (good == 0 ? 1u : 0u))) return refuse();
    const uint8_t *old = session.records[record_slot];
    if (intact(old) && shota_u64(old+16) >= shota_u64(current+16)) return refuse();
    session.target = target_bank;
    session.alternate = record_slot;
    session.allowed = true;
    session.sealed = target_bank == SHOTA_NONE;
    return 1;
}

extern "C" int shota_store_sync(void)
{
    using namespace shota_storage;
    if (!live() || !session.allowed || !transfer(Command::Sync, 0, 0, nullptr)) return refuse();
    if (session.written) session.sealed = true;
    return 1;
}

extern "C" int shota_store_write(unsigned relative, unsigned blocks, const void *src)
{
    using namespace shota_storage;
    if (!live() || !session.allowed || session.committed || !src || !readable(relative, blocks)) return refuse();
    const uint8_t *in = static_cast<const uint8_t *>(src);
    if (relative >= 2) {
        if (!transfer(Command::Stage, relative, blocks, nullptr, in)) return refuse();
        session.written += blocks;
        return 1;
    }
    // The higher layer must verify the complete signed payload and choose the
    // alternate record. Flush and readback must precede the publication write.
    if (relative != session.alternate || blocks != 1 || !session.sealed ||
        session.checked != session.written || !intact(in) || !unchanged()) return refuse();
    if (!transfer(Command::Publish, relative, 1, nullptr, in)) return refuse();
    session.committed = true;
    memcpy(session.records[relative], in, SHOTA_BLOCK);
    if (!shota_store_sync() || !unchanged()) return refuse();
    return 1;
}
