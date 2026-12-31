// SPDX-License-Identifier: BSD-2-Clause-Patent
// Execute the production observer through the production sysctl handler.
// The model only accepts the four fixed metadata reads, in order.
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ShengSlotObserver.h"

struct request {
    unsigned uid;
    char *oldptr;
    size_t oldlen, returned;
    const void *newptr;
};

static int copyout_model(struct request *req, const char *src, size_t size)
{
    assert(size == SHENG_SLOT_STATUS_BYTES);
    if (req->oldptr) {
        assert(req->oldlen >= size);
        memcpy(req->oldptr, src, size);
    }
    req->returned = size;
    return 0;
}

#define BDE_DC
#define kauth_cred_get() (req->uid)
#define kauth_cred_getuid(x) (x)
#define SYSCTL_HANDLER_ARGS (void *oidp, void *arg1, int arg2, struct request *req)
#define SYSCTL_OUT(req, src, size) copyout_model(req, src, size)
enum { CTLTYPE_STRING = 1, CTLFLAG_RD = 2, CTLFLAG_LOCKED = 4, CTLFLAG_MASKED = 8 };
#define SYSCTL_PROC(parent, oid, name, flags, p, n, handler, fmt, desc) \
    _Static_assert((flags) == 15 && sizeof(desc) > 1, "Expected a masked read-only string"); \
    static int request_slots(struct request *req) { return handler(NULL, NULL, 0, req); } \
    _Static_assert(sizeof(fmt) == 2, "Expected string format")
static unsigned slot_read=1;
static int PE_parse_boot_argn(const char *key, unsigned *val, size_t n)
{
    assert(!strcmp(key,"sheng-slot-read") && n==sizeof *val);
    *val=slot_read;
    return slot_read!=0;
}
#include "slot_sysctl.inc"

#if defined(ABSENT_OBSERVER)
int main(void)
{
    char out[SHENG_SLOT_STATUS_BYTES];
    struct request req = {.oldptr = out, .oldlen = sizeof out};
    assert(request_slots(&req) == ENOTSUP && !req.returned);
    return 0;
}
#else
volatile uint32_t native_ufs_blocks_published = 2;
volatile uint32_t sheng_system_sleeping;
volatile int32_t sheng_sleep_stats[8] = {2};
static int interrupts = 1, irq, preempt, quiescing, shutdown_requested, restarting;
static unsigned allocations, releases, no_memory, commands;
static uint64_t ticks;

int ml_get_interrupts_enabled(void) { return interrupts; }
int ml_at_interrupt_context(void) { return irq; }
int get_preemption_level(void) { return preempt; }
int ml_is_quiescing(void) { return quiescing; }
int get_system_inshutdown(void) { return shutdown_requested; }
int get_system_inuserspacereboot(void) { return restarting; }
uint64_t mach_absolute_time(void) { return ticks; }
void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns = t * 125 / 3; } // 24 MHz

static int clear_bytes(const void *data, size_t n)
{
    const uint8_t *bytes = data;
    for (size_t i = 0; i < n; ++i) if (bytes[i]) return 0;
    return 1;
}

void *IOMallocData(size_t size)
{
    assert(allocations == releases && size <= 48u * 1024);
    if (no_memory) return NULL;
    ++allocations;
    void *data = malloc(size);
    assert(data);
    memset(data, 0xcc, size);
    return data;
}

void IOFreeData(void *data, size_t size)
{
    assert(allocations == releases + 1 && clear_bytes(data, size));
    ++releases;
    free(data);
}

#if defined(ABSENT_UFS)
int main(void)
{
    char out[SHENG_SLOT_STATUS_BYTES];
    struct request req = {.oldptr = out, .oldlen = sizeof out};
    assert(request_slots(&req) == ENOTSUP && !req.returned && !commands && !allocations);
    return 0;
}
#else
enum { Sector = 4096, Window = 11 * Sector };
static uint8_t metadata[Window], unrelated[Window], reads[6];
static int independent;
static char expected[SHENG_SLOT_STATUS_BYTES];
static unsigned target, second, inject_at, descriptors;
static uint64_t blocks;
static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t progress = PTHREAD_COND_INITIALIZER;
static int paused, resume;
enum fault {
    None, Io, Sleeping, WillSleep, DarkSleep, Wake, Slow, Reentry,
    Truncated, Extra, Length, Type, Index, Enabled, BootID, BlockSize, Count, ShortHPB, Disabled, HardwareBoot,
    HPB, Held
};
static enum fault fault;

static int inject(void)
{
    ++commands;
    if (commands != inject_at) return 0;
    switch (fault) {
    case Io: return 1;
    case Sleeping: sheng_system_sleeping = 1; break;
    case WillSleep: ++sheng_sleep_stats[6]; break;
    case DarkSleep: ++sheng_sleep_stats[1]; break;
    case Wake: ++sheng_sleep_stats[7]; break;
    case Slow: ticks += 24000000; break;
    case Reentry: {
        char line[SHENG_SLOT_STATUS_BYTES];
        memset(line, 0xff, sizeof line);
        assert(sheng_slot_status(line, sizeof line) == EBUSY && clear_bytes(line, sizeof line));
        break;
    }
    case Held:
        assert(!pthread_mutex_lock(&gate));
        paused = 1;
        assert(!pthread_cond_signal(&progress));
        while (!resume) assert(!pthread_cond_wait(&progress, &gate));
        assert(!pthread_mutex_unlock(&gate));
        break;
    default: break;
    }
    return 0;
}

int native_ufs_query_desc(uint8_t idn, uint8_t lun, void *data, uint32_t cap, uint32_t *length)
{
    assert(idn == 2 && lun == ++descriptors && lun <= 5 && cap == 255 && length);
    if (inject()) return -1;
    uint8_t *d = data;
    *length = d[0] = 0x2d;
    d[1] = idn;
    d[2] = lun;
    d[3] = 1;
    d[10] = 12;
    uint64_t n = (lun == target || lun == second) ? blocks : 8192;
    if (lun == target) {
        switch (fault) {
        case Truncated: *length = d[0] = 18; break;
        case Extra: *length = 256; break;
        case Length: --*length; break;
        case Type: d[1] = 7; break;
        case Index: d[2] = 0; break;
        case Enabled: d[3] = 3; break;
        case BootID: d[4] = 3; break;
        case BlockSize: d[10] = 9; break;
        case Count: n = 0x100000000ull; break;
        case ShortHPB: *length = d[0] = 0x23; d[3] = 2; break;
        case Disabled: d[3] = 0; break;
        case HardwareBoot: d[4] = 1; break;
        case HPB: d[3] = 2; break;
        default: break;
        }
    }
    for (unsigned i = 0; i < 8; ++i) d[18 - i] = (uint8_t)(n >> (8 * i));
    return 0;
}

int native_ufs_part_read(uint32_t lun, uint64_t lba, uint32_t count, void *data)
{
    assert(lun >= 1 && lun <= 5 && (lun == target || lun == second));
    assert(((uintptr_t)data & 4095) != 0 && lba + count <= blocks);
    unsigned offset;
    switch (reads[lun]++) {
    case 0: assert(!lba && count == 2); offset = 0; break;
    case 1: assert(lba == blocks - 1 && count == 1); offset = 10; break;
    case 2: assert(lba == 2 && count == 4); offset = 2; break;
    case 3: assert(lba == blocks - 5 && count == 4); offset = 6; break;
    default: abort();
    }
    if (inject()) return 0;
    const uint8_t *disk = independent && lun == second ? unrelated : metadata;
    memcpy(data, disk + offset * Sector, count * Sector);
    return 1;
}

static void attempt(int error)
{
    char out[SHENG_SLOT_STATUS_BYTES + 2];
    memset(out, 0x3c, sizeof out);
    memset(reads, 0, sizeof reads);
    descriptors = commands = 0;
    struct request req = {.oldptr = out + 1, .oldlen = SHENG_SLOT_STATUS_BYTES};
    int rc = request_slots(&req);
    assert(allocations == releases && rc == error);
    if (!error) {
        assert(req.returned == SHENG_SLOT_STATUS_BYTES && !memcmp(out + 1, expected, req.returned));
        assert(descriptors == 5 && reads[target] == 4 && commands == (second ? 13u : 9u));
    } else {
        assert(!req.returned);
        for (size_t i = 1; i <= SHENG_SLOT_STATUS_BYTES; ++i) assert(out[i] == 0x3c);
    }
    assert(out[0] == 0x3c && out[sizeof out - 1] == 0x3c);
}

static void *background_read(void *unused)
{
    (void)unused;
    attempt(0);
    return NULL;
}

static void concurrent_read(void)
{
    pthread_t worker;
    fault = Held;
    inject_at = target + 1;
    assert(!pthread_create(&worker, NULL, background_read, NULL));
    assert(!pthread_mutex_lock(&gate));
    while (!paused) assert(!pthread_cond_wait(&progress, &gate));
    char out[SHENG_SLOT_STATUS_BYTES];
    struct request req = {.oldptr = out, .oldlen = sizeof out};
    assert(request_slots(&req) == EBUSY && !req.returned && commands == inject_at);
    resume = 1;
    assert(!pthread_cond_signal(&progress));
    assert(!pthread_mutex_unlock(&gate));
    assert(!pthread_join(worker, NULL));
    fault = None;
    inject_at = 0;
}

static void controls(void)
{
    char line[SHENG_SLOT_STATUS_BYTES];
    struct request req = {.uid = 501, .oldptr = line, .oldlen = sizeof line};
    assert(request_slots(&req) == EPERM && !req.returned);
    req.uid = 0;
    slot_read=0;
    assert(request_slots(&req)==ENOTSUP && !req.returned && !commands);
    slot_read=2;
    assert(request_slots(&req)==ENOTSUP && !req.returned && !commands);
    slot_read=1;
    req.newptr = "read";
    assert(request_slots(&req) == EPERM && !req.returned);
    req.newptr = NULL;
    req.oldlen--;
    assert(request_slots(&req) == ENOMEM && !req.returned);
    req.oldptr = NULL;
    assert(!request_slots(&req) && req.returned == sizeof line);
    assert(sheng_slot_status(NULL, sizeof line) == EINVAL);
    memset(line, 1, sizeof line);
    assert(sheng_slot_status(line, sizeof line - 1) == EINVAL);
    assert(clear_bytes(line, sizeof line - 1) && line[sizeof line - 1] == 1);
    assert(!commands && !allocations);

    interrupts = 0; attempt(EBUSY); interrupts = 1;
    irq = 1; attempt(EBUSY); irq = 0;
    preempt = 1; attempt(EBUSY); preempt = 0;
    quiescing = 1; attempt(EBUSY); quiescing = 0;
    shutdown_requested = 1; attempt(EBUSY); shutdown_requested = 0;
    restarting = 1; attempt(EBUSY); restarting = 0;
    native_ufs_blocks_published = 0; attempt(EBUSY); native_ufs_blocks_published = 2;
    sheng_sleep_stats[0] = 1; attempt(EBUSY); sheng_sleep_stats[0] = 2;
    sheng_system_sleeping = 1; attempt(EBUSY); sheng_system_sleeping = 0;
    no_memory = 1; attempt(ENOMEM); no_memory = 0;
    assert(!commands && !allocations);

    concurrent_read();
    for (inject_at = 1; inject_at <= 9; ++inject_at) {
        for (fault = Io; fault <= Reentry; ++fault) {
            attempt(fault == Io ? EIO : fault == Slow ? ETIMEDOUT : fault == Reentry ? 0 : EBUSY);
            assert(commands == (fault == Reentry ? 9 : inject_at));
            sheng_system_sleeping = 0;
        }
    }
    inject_at = 0;
    for (fault = Truncated; fault <= HardwareBoot; ++fault) {
        attempt(fault >= Disabled ? ENOENT : EBADMSG);
        assert(!reads[target]);
    }
    fault = HPB;
    attempt(0);
    fault = None;
    second = target == 1 ? 2 : 1;
    attempt(EBADMSG);
    independent = 1;
    attempt(0);
    second = 5;
    attempt(0);
    unrelated[6 * Sector + 40] ^= 1;
    attempt(EBADMSG);
    second = 0;
    for (target = 1; target <= 5; ++target) attempt(0);
    target = 5;
    fault = Io; inject_at = 9;
    memset(line, 1, sizeof line);
    commands = descriptors = 0;
    memset(reads, 0, sizeof reads);
    assert(sheng_slot_status(line, sizeof line) == EIO && clear_bytes(line, sizeof line));
    fault = None; inject_at = 0;
    attempt(0);
}

int main(void)
{
    unsigned cases = 0;
    int verdict;
    assert(fread(unrelated, 1, sizeof unrelated, stdin) == sizeof unrelated);
    while ((verdict = getchar()) != EOF) {
        uint8_t length[4];
        assert(fread(length, 1, sizeof length, stdin) == sizeof length);
        blocks = 0;
        for (unsigned i = 0; i < 4; ++i) blocks = (blocks << 8) | length[i];
        assert(fread(expected, 1, sizeof expected, stdin) == sizeof expected);
        assert(fread(metadata, 1, sizeof metadata, stdin) == sizeof metadata);
        if (!cases) {
            target = 4;
            assert(verdict == 1);
            controls();
        }
        assert(verdict <= 2);
        attempt(verdict == 1 ? 0 : verdict == 2 ? ENOENT : EBADMSG);
        ++cases;
    }
    assert(!ferror(stdin) && cases);
    printf("PASS %u GPT cases, fixed-window I/O, root-only sysctl, power and contention checks\n", cases);
    return 0;
}
#endif
#endif
