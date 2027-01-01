// SPDX-License-Identifier: BSD-2-Clause-Patent
// Only compiled into the explicit 8 GiB OTA profile, including the immutable
// bootstrap and every selectable candidate. One privileged call per action.
// Nothing registers a character device, allocates disk space or polls UFS.
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/errno.h>
#include <sys/sysctl.h>
#include <sys/kauth.h>
#include <IOKit/IOLib.h>
#include <pexpert/pexpert.h>
#include <kern/clock.h>
#include <mach/mach_time.h>
#include "ShengOtaStore.h"
#include "ShengOtaPayload.h"
#include "ThermalProbe.h"

#if !defined(XNU_TARGET_OS_OSX) || !XNU_TARGET_OS_OSX || !defined(SHENG_MAINTENANCE_COMMIT)
#error Only the sheng macOS maintenance profile supports the OTA journal
#endif

SYSCTL_DECL(_kern);
#define SHOTA_CONST __attribute__((section("__DATA_CONST,__const")))
#define SHOTA_HEADER 320u
#define SHOTA_REPLY 192u
enum { ShotaStage=1, ShotaConfirm=2, ShotaRollback=3 };

extern volatile int32_t native_thermal_level_state;
extern volatile int32_t native_battery_stats[16], native_battery_raw[10];
extern int32_t sheng_battery_temp_age_ms(int32_t);
extern _Bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *);
extern volatile uint32_t native_data_persist_state;
extern volatile uint64_t native_data_persist_errors;
extern volatile uint32_t sheng_system_sleeping;

static const char bootTag[] SHOTA_CONST = "sheng-ota-boot/v1/" SHOTA_PIN_TEXT;
static const char floorTag[] SHOTA_CONST = "sheng-ota-floor/v1/" SHOTA_FLOOR_TEXT;
static const char revisionText[] SHOTA_CONST = SHENG_MAINTENANCE_COMMIT;
static unsigned otaBusy;

struct ota_work {
    unsigned char pair[2*SHOTA_BLOCK], identity[48], header[SHOTA_HEADER];
    unsigned char buffer[SHOTA_STORE_MAX_BLOCKS*SHOTA_BLOCK];
    unsigned char revision[20];
    unsigned char digest[64];
    crypto_sha512_ctx hash;
    unsigned mode;
    unsigned long long bootGeneration;
};

// Mode zero is the provisioned firmware baseline. The marker and generation
// must have been provided by the selector on this specific boot.
static int handoff(unsigned *mode,unsigned long long *generation)
{
    unsigned hi=0,lo=0,m=0;
    if (!PE_parse_boot_argn("shota-mode",&m,sizeof m) ||
        !PE_parse_boot_argn("shota-hi",&hi,sizeof hi) ||
        !PE_parse_boot_argn("shota-lo",&lo,sizeof lo) || m>4u || (!hi && !lo)) return 0;
    *mode=m;
    *generation=((unsigned long long)hi<<32)|lo;
    return *generation<=SHOTA_MAX_COUNTER;
}

static int board_ready(int installing)
{
    if (native_data_persist_state!=2 || native_data_persist_errors || sheng_system_sleeping ||
        native_thermal_level_state!=1 || native_battery_stats[0]!=4) return 0;
    int flags=native_battery_stats[5],level=native_battery_stats[1],temp=native_battery_raw[5];
    int age=sheng_battery_temp_age_ms(temp);
    if (!(flags&1) || (native_battery_raw[7]&0xa0)!=0xa0 || temp<=0 || temp>=4000 ||
        age<0 || age>((flags&2)?25000:80000) || native_battery_stats[4]!=temp ||
        level<20 || level>100 || (installing && (!(flags&2) || level<50))) return 0;
    ShengThermalBoostSnapshot s={0};
    uint64_t now=0;
    if (!sheng_thermal_boost_snapshot(&s) || s.over_any || !s.sample_ns || !s.sample_count ||
        !s.period_ms || s.period_ms>1000 || s.pressure_level) return 0;
    absolutetime_to_nanoseconds(mach_absolute_time(),&now);
    if (s.sample_ns>now || now-s.sample_ns>1000000000ULL ||
        s.gpu_mc<0 || s.gpu_mc>=80000 || s.mem_mc<0 || s.mem_mc>=80000) return 0;
    for (unsigned i=0;i<3;++i) if (s.cpu_mc[i]<0 || s.cpu_mc[i]>=80000) return 0;
    return 1;
}

static int read_revision(unsigned char *out)
{
    if (sizeof revisionText!=41) return 0;
    for (unsigned i=0;i<40;++i) {
        unsigned char c=(unsigned char)revisionText[i];
        unsigned digit;
        if (c>='0' && c<='9') digit=c-'0';
        else if (c>='a' && c<='f') digit=c-'a'+10u;
        else return 0;
        out[i/2]=(unsigned char)((i&1u) ? out[i/2]|digit : digit<<4);
    }
    return 1;
}

static int actual_boot(const unsigned char *r,struct ota_work *w)
{
    if (w->bootGeneration!=shota_u64(r+SHOTA_COUNT)) return 0;
    if (w->mode==0) return r[SHOTA_GOOD]==SHOTA_NONE && r[SHOTA_PENDING]==SHOTA_NONE;
    unsigned bank=(w->mode-1u)&1u;
    if (w->mode<3) {
        if (r[SHOTA_PENDING]!=bank || !r[SHOTA_ATTEMPTS]) return 0;
    } else if (r[SHOTA_GOOD]!=bank || r[SHOTA_PENDING]!=SHOTA_NONE) return 0;
    return shota_same(shota_ticket(r,bank)+32,w->revision,20);
}

static int verify_bank(struct ota_work *w, unsigned bank, const unsigned char *ticket)
{
    if (bank>1u || !shota_trusted(ticket)) return EINVAL;
    unsigned blocks=(unsigned)(shota_u64(ticket+24)/SHOTA_BLOCK);
    unsigned base=shota_bank_lba(bank)-SHOTA_FIRST;
    crypto_sha512_init(&w->hash);
    for (unsigned i=0;i<blocks;) {
        unsigned n=blocks-i;
        if (n>SHOTA_STORE_MAX_BLOCKS) n=SHOTA_STORE_MAX_BLOCKS;
        if ((i%256u)==0 && !board_ready(0)) return EBUSY;
        if (!shota_store_read(base+i,n,w->buffer)) return EIO;
        crypto_sha512_update(&w->hash,w->buffer,(size_t)n*SHOTA_BLOCK);
        i+=n;
    }
    crypto_sha512_final(&w->hash,w->digest);
    return shota_same(w->digest,ticket+56,64) ? 0:EIO;
}

static int stage_payload(struct sysctl_req *req, struct ota_work *w,unsigned target,
                         unsigned slot, const unsigned char *ticket)
{
    unsigned blocks=(unsigned)(shota_u64(ticket+24)/SHOTA_BLOCK);
    unsigned base=shota_bank_lba(target)-SHOTA_FIRST;
    // Reject a bad input before reusing the previous fallback bank. Use a
    // private cursor and fixed scratch space. The second pass hashes the
    // bytes again because user memory may change between copies.
    struct sysctl_req probe=*req;
    struct sysctl_req *scan=&probe;
    crypto_sha512_init(&w->hash);
    for (unsigned i=0;i<blocks;) {
        unsigned n=blocks-i;
        if (n>SHOTA_STORE_MAX_BLOCKS) n=SHOTA_STORE_MAX_BLOCKS;
        if ((i%256u)==0 && !board_ready(1)) return EBUSY;
        int err=SYSCTL_IN(scan,w->buffer,(size_t)n*SHOTA_BLOCK);
        if (err) return err;
        crypto_sha512_update(&w->hash,w->buffer,(size_t)n*SHOTA_BLOCK);
        i+=n;
    }
    crypto_sha512_final(&w->hash,w->digest);
    if (!shota_same(w->digest,ticket+56,64)) return EINVAL;
    if (!shota_store_permit(target,slot)) return EIO;
    // A streamed update never writes the running bank. Even an interrupted
    // transfer cannot be selected until both independent hashes match.
    crypto_sha512_init(&w->hash);
    for (unsigned i=0;i<blocks;) {
        unsigned n=blocks-i;
        if (n>SHOTA_STORE_MAX_BLOCKS) n=SHOTA_STORE_MAX_BLOCKS;
        if ((i%256u)==0 && !board_ready(1)) return EBUSY;
        int err=SYSCTL_IN(req,w->buffer,(size_t)n*SHOTA_BLOCK);
        if (err) return err;
        crypto_sha512_update(&w->hash,w->buffer,(size_t)n*SHOTA_BLOCK);
        if (!shota_store_write(base+i,n,w->buffer)) return EIO;
        i+=n;
    }
    crypto_sha512_final(&w->hash,w->digest);
    if (!shota_same(w->digest,ticket+56,64) || !shota_store_sync()) return EIO;
    return verify_bank(w,target,ticket);
}

static int transact(struct sysctl_req *req,struct ota_work *w)
{
    const unsigned char *header=w->header,*ticket=header+64;
    unsigned op=0;
    if (!handoff(&w->mode,&w->bootGeneration) || !read_revision(w->revision)) return ENOTSUP;
    if (req->newptr) {
        if (req->oldptr || req->newlen<SHOTA_HEADER || req->newlen>SHOTA_HEADER+SHOTA_MAX_BYTES)
            return EINVAL;
        int err=SYSCTL_IN(req,w->header,SHOTA_HEADER);
        if (err) return err;
        op=shota_u32(header+8);
        if (memcmp(header,"SHOTACT1",8) || op<1 || op>3 || shota_u32(header+12)!=w->mode ||
            shota_u64(header+16)!=w->bootGeneration || !shota_same(header+24,w->revision,20) ||
            !shota_blank(header+44,20)) return EINVAL;
        if (op==ShotaStage) {
            if ((w->mode==1 || w->mode==2) || !shota_trusted(ticket) ||
                shota_u64(ticket+24)!=req->newlen-SHOTA_HEADER ||
                shota_same(ticket+32,w->revision,20)) return EINVAL;
        } else if (req->newlen!=SHOTA_HEADER || !shota_blank(ticket,256)) return EINVAL;
    }
    if (!board_ready(op==ShotaStage)) return EBUSY;
    if (!shota_store_open(w->identity)) return EIO;
    if (!shota_store_read(0,2,w->pair)) return EIO;
    int current=shota_select(w->pair,w->identity,shota_key,shota_pin);
    if (current<0) return EIO;
    unsigned target=1u-(unsigned)current;
    unsigned char *record=w->pair+(unsigned)current*SHOTA_BLOCK;
    if (!shota_owned(record)) return EIO;
    if (!op) {
        char reply[SHOTA_REPLY]={0};
        static const char fmt[] SHOTA_CONST =
            "version=1 sequence=%llu ceiling=%llu bank=%u pending=%u previous=%u attempts=%u matched=%u";
        int n=snprintf(reply,sizeof reply,fmt,shota_u64(record+SHOTA_COUNT),shota_u64(record+SHOTA_HIGH),
            (unsigned)record[SHOTA_GOOD],(unsigned)record[SHOTA_PENDING],(unsigned)record[SHOTA_PREVIOUS],
            (unsigned)record[SHOTA_ATTEMPTS],(unsigned)actual_boot(record,w));
        if (n<=0 || (size_t)n>=sizeof reply) return EOVERFLOW;
        return SYSCTL_OUT(req,reply,(size_t)n+1);
    }
    if (!actual_boot(record,w)) {
        // A just-staged candidate may be cancelled by the same boot before
        // it has been tried. Never accept a second install or a stale ACK.
        unsigned running=w->mode==0 ? SHOTA_NONE:w->mode-3u;
        if (op!=ShotaRollback || w->mode==1 || w->mode==2 ||
            record[SHOTA_GOOD]!=running || record[SHOTA_PENDING]==SHOTA_NONE ||
            record[SHOTA_ATTEMPTS] || shota_u64(record+SHOTA_COUNT)!=w->bootGeneration+1u ||
            (running<=1 && !shota_same(shota_ticket(record,running)+32,w->revision,20))) return EBUSY;
    }
    if (op==ShotaStage) {
        if (!shota_offer(record,ticket)) return EINVAL;
        int err=stage_payload(req,w,record[SHOTA_PENDING],target,ticket);
        if (err) return err;
    } else {
        if (op==ShotaConfirm) {
            if (w->mode!=1 && w->mode!=2) return EINVAL;
            if (!shota_approve(record,w->mode-1u,w->bootGeneration,w->revision)) return EINVAL;
        } else {
            unsigned fallback=record[SHOTA_PENDING]!=SHOTA_NONE ?
                              record[SHOTA_GOOD]:record[SHOTA_PREVIOUS];
            if (fallback<=1) {
                int err=verify_bank(w,fallback,shota_ticket(record,fallback));
                if (err) return err;
            }
            if (!shota_rollback(record)) return EINVAL;
        }
        if (!shota_store_permit(SHOTA_NONE,target)) return EIO;
    }
    if (shota_record_valid(record,target,w->identity,shota_key,shota_pin)!=1 ||
        !shota_owned(record) || !board_ready(op==ShotaStage)) return EBUSY;
    if (!shota_store_write(target,1,record)) return EIO;
    return 0;
}

static int unixnu_ota_control SYSCTL_HANDLER_ARGS {
#pragma unused(oidp,arg1,arg2)
    if (kauth_cred_getuid(kauth_cred_get())!=0) return EPERM;
    if (!req->newptr && !req->oldptr) {
        char empty[SHOTA_REPLY]={0};
        return SYSCTL_OUT(req,empty,sizeof empty);
    }
    if (!req->newptr && req->oldlen<SHOTA_REPLY) return ENOMEM;
    if (__atomic_exchange_n(&otaBusy,1u,__ATOMIC_ACQUIRE)) return EBUSY;
    struct ota_work *w=IOMallocData(sizeof(*w));
    int error=ENOMEM;
    if (w) {
        bzero(w,sizeof(*w));
        error=transact(req,w);
        shota_store_close();
        bzero(w,sizeof(*w));
        IOFreeData(w,sizeof(*w));
    }
    __atomic_store_n(&otaBusy,0u,__ATOMIC_RELEASE);
    // Never permit the syscall layer to repeat an ambiguous transaction.
    return error==EAGAIN ? EBUSY : error;
}
static const char controlDesc[] SHOTA_CONST = "Root only. Signed sheng payload transaction, no partition edits.";
SYSCTL_PROC(_kern,OID_AUTO,unixnu_ota_control,CTLTYPE_OPAQUE|CTLFLAG_RW|CTLFLAG_MASKED|CTLFLAG_LOCKED,
            NULL,0,unixnu_ota_control,"S",controlDesc);

static int unixnu_ota_boot SYSCTL_HANDLER_ARGS {
#pragma unused(oidp,arg1,arg2)
    unsigned mode=0;
    unsigned long long generation=0;
    if (!handoff(&mode,&generation)) return ENOTSUP;
    char line[180];
    static const char fmt[] SHOTA_CONST = "%s mode=%u generation=%llu floor=%llu";
    int n=snprintf(line,sizeof line,fmt,bootTag,mode,generation,(unsigned long long)SHOTA_FLOOR);
    if (n<=0 || (size_t)n>=sizeof line) return EOVERFLOW;
    return SYSCTL_OUT(req,line,(size_t)n+1);
}
SYSCTL_PROC(_kern,OID_AUTO,unixnu_ota_boot,CTLTYPE_STRING|CTLFLAG_RD|CTLFLAG_LOCKED,
            NULL,0,unixnu_ota_boot,"A",floorTag);
