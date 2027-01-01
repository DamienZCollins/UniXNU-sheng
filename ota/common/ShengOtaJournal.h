// SPDX-License-Identifier: BSD-2-Clause-Patent
// Shared wire format and state transitions. No packed structs, allocations,
// AML or block I/O here. Caller supplies shota_verify(signature,key,data,len).
#ifndef SHENG_OTA_JOURNAL_H
#define SHENG_OTA_JOURNAL_H
#include "ShengOtaLayout.h"

#define SHOTA_COUNT        16u
#define SHOTA_HIGH         24u
#define SHOTA_PREVIOUS     146u
#define SHOTA_ATTEMPTS     147u
#define SHOTA_MAX_COUNTER  0x7fffffffffffffffULL
#define SHOTA_MAX_SEQUENCE 0x1fffffffffffffULL

static inline int shota_same(const unsigned char *p,const unsigned char *q,unsigned n)
{
    for (unsigned i=0;i<n;++i) if (p[i]!=q[i]) return 0;
    return 1;
}
static inline int shota_blank(const unsigned char *p,unsigned n)
{
    for (unsigned i=0;i<n;++i) if (p[i]) return 0;
    return 1;
}
static inline void shota_zero(unsigned char *p,unsigned n)
{
    for (unsigned i=0;i<n;++i) p[i]=0;
}
static inline const unsigned char *shota_ticket(const unsigned char *r,unsigned bank)
{
    return r+SHOTA_RECORD_TICKETS+bank*SHOTA_TICKET_BYTES;
}
static inline unsigned shota_bank_lba(unsigned bank)
{
    return bank==0u ? SHOTA_BANK0 : (bank==1u ? SHOTA_BANK1 : 0u);
}
static inline const unsigned char *shota_context(void)
{
    static const unsigned char target[32]={0xa7,0xf1,0xe6,0xf9,0xf2,0xc6,0x0a,0x22,0x63,0xb4,0x4f,0x13,0x3b,0x74,0x96,0x37,0xb8,0x67,0xc4,0xb4,0x39,0xc6,0x0d,0x24,0x37,0x65,0xc1,0x9d,0xf2,0xad,0x8c,0x9b};
    return target;
}
static inline int shota_ticket_valid(const unsigned char *t,const unsigned char key[32],
                                     const unsigned char pin[32])
{
    static const unsigned char magic[8]={'S','H','N','G','O','T','A','1'};
    unsigned long long length=shota_u64(t+24);
    return shota_same(t,magic,8) && shota_u32(t+8)==1u && shota_u32(t+12)==0x8550u &&
           shota_u64(t+16)>0 && shota_u64(t+16)<=SHOTA_MAX_SEQUENCE &&
           length>=SHOTA_BLOCK && length<=SHOTA_MAX_BYTES && !(length%SHOTA_BLOCK) &&
           !shota_blank(t+32,20) && shota_blank(t+52,4) && !shota_blank(t+56,64) &&
           shota_same(t+120,pin,32) && shota_same(t+152,shota_context(),32) &&
           shota_u64(t+184)<shota_u64(t+16) && shota_verify(t+192,key,t,192)==1;
}

// 1 valid, 0 torn or blank, -1 intact but foreign/inconsistent. Never
// select a different record if an intact one contradicts device binding.
static inline int shota_record_valid(const unsigned char *r,unsigned slot,
                                     const unsigned char identity[48],
                                     const unsigned char key[32],const unsigned char pin[32])
{
    static const unsigned char magic[8]={'S','H','O','T','A','1','\r','\n'};
    if (shota_u32(r+SHOTA_BLOCK_CRC)!=shota_crc32(r,SHOTA_BLOCK_CRC)) return 0;
    unsigned long long count=shota_u64(r+SHOTA_COUNT),high=shota_u64(r+SHOTA_HIGH);
    if (!shota_same(r,magic,8) || shota_u32(r+8)!=1u || shota_u32(r+12)!=SHOTA_BLOCK ||
        !count || count>SHOTA_MAX_COUNTER || ((count-1u)&1u)!=slot || high>SHOTA_MAX_SEQUENCE ||
        !shota_same(r+32,identity,48) || !shota_same(r+80,pin,32) ||
        !shota_same(r+112,shota_context(),32) || !shota_blank(r+148,108) ||
        !shota_blank(r+768,SHOTA_BLOCK_CRC-768u)) return -1;
    unsigned g=r[SHOTA_GOOD],p=r[SHOTA_PENDING],b=r[SHOTA_PREVIOUS],a=r[SHOTA_ATTEMPTS];
    if ((g>1u && g!=SHOTA_NONE) || (p>1u && p!=SHOTA_NONE) || (b>1u && b!=SHOTA_NONE) ||
        (p!=SHOTA_NONE && (p==g || b!=SHOTA_NONE)) ||
        (b!=SHOTA_NONE && (g==SHOTA_NONE || b==g)) ||
        a>SHOTA_MAX_ATTEMPTS || (a && p==SHOTA_NONE)) return -1;
    unsigned long long seq[2]={0,0};
    for (unsigned i=0;i<2;++i) {
        const unsigned char *t=shota_ticket(r,i);
        if (i!=g && i!=p && i!=b) {
            if (!shota_blank(t,SHOTA_TICKET_BYTES)) return -1;
        } else {
            if (!shota_ticket_valid(t,key,pin)) return -1;
            seq[i]=shota_u64(t+16);
            if (seq[i]>high) return -1;
        }
    }
    if (p!=SHOTA_NONE && (seq[p]!=high || (g!=SHOTA_NONE && seq[g]>=high))) return -1;
    if (b!=SHOTA_NONE && seq[b]>=seq[g]) return -1;
    return 1;
}

// Both sectors are always read into adjacent, independently owned buffers.
static inline int shota_select(const unsigned char *pair,const unsigned char id[48],
                               const unsigned char key[32],const unsigned char pin[32])
{
    int a=shota_record_valid(pair,0,id,key,pin);
    int b=shota_record_valid(pair+SHOTA_BLOCK,1,id,key,pin);
    if (a<0 || b<0 || (!a && !b)) return -1;
    if (!a || !b) return b ? 1:0;
    unsigned latest=shota_u64(pair+SHOTA_COUNT)>shota_u64(pair+SHOTA_BLOCK+SHOTA_COUNT) ? 0u:1u;
    const unsigned char *old=pair+(1u-latest)*SHOTA_BLOCK;
    const unsigned char *newer=pair+latest*SHOTA_BLOCK;
    if (shota_u64(newer+SHOTA_COUNT)!=shota_u64(old+SHOTA_COUNT)+1u ||
        shota_u64(newer+SHOTA_HIGH)<shota_u64(old+SHOTA_HIGH)) return -1;
    return (int)latest;
}

static inline int shota_advance(unsigned char *r)
{
    unsigned long long n=shota_u64(r+SHOTA_COUNT);
    if (!n || n>=SHOTA_MAX_COUNTER) return 0;
    shota_put64(r+SHOTA_COUNT,n+1u);
    shota_put32(r+SHOTA_BLOCK_CRC,shota_crc32(r,SHOTA_BLOCK_CRC));
    return 1;
}
static inline int shota_eligible(const unsigned char *r,unsigned bank)
{
    return bank<=1u && r[SHOTA_PENDING]==bank && r[SHOTA_ATTEMPTS]<SHOTA_MAX_ATTEMPTS;
}

// Record the selected attempt before handing off. If pending and/or the
// last known good payload are corrupt the caller may choose the retained
// older payload or the embedded baseline. At most one write per boot.
// Return 1 changed, 0 unchanged, -1 invalid.
static inline int shota_decide(unsigned char *r,unsigned selected)
{
    unsigned g=r[SHOTA_GOOD],p=r[SHOTA_PENDING],b=r[SHOTA_PREVIOUS];
    if (shota_eligible(r,selected)) {
        ++r[SHOTA_ATTEMPTS];
        return shota_advance(r) ? 1:-1;
    }
    if (selected==g && p==SHOTA_NONE) return 0;
    if (selected!=g && selected!=b && selected!=SHOTA_NONE) return -1;
    r[SHOTA_GOOD]=(unsigned char)selected;
    r[SHOTA_PREVIOUS]=r[SHOTA_PENDING]=SHOTA_NONE;
    r[SHOTA_ATTEMPTS]=0;
    for (unsigned i=0;i<2;++i) if (i!=selected)
        shota_zero(r+SHOTA_RECORD_TICKETS+i*SHOTA_TICKET_BYTES,SHOTA_TICKET_BYTES);
    return shota_advance(r) ? 1:-1;
}

static inline int shota_offer(unsigned char *r,const unsigned char *t)
{
    unsigned bank=r[SHOTA_GOOD]==0u ? 1u:0u;
    unsigned long long version=shota_u64(t+16);
    if (r[SHOTA_PENDING]!=SHOTA_NONE || version<=shota_u64(r+SHOTA_HIGH)) return 0;
    shota_put64(r+SHOTA_HIGH,version);
    r[SHOTA_PENDING]=(unsigned char)bank;
    r[SHOTA_PREVIOUS]=SHOTA_NONE;
    r[SHOTA_ATTEMPTS]=0;
    for (unsigned i=0;i<SHOTA_TICKET_BYTES;++i) r[SHOTA_RECORD_TICKETS+bank*SHOTA_TICKET_BYTES+i]=t[i];
    return shota_advance(r);
}

static inline int shota_approve(unsigned char *r,unsigned bank,unsigned long long count,
                               const unsigned char revision[20])
{
    if (bank>1 || r[SHOTA_PENDING]!=bank || !r[SHOTA_ATTEMPTS] || shota_u64(r+SHOTA_COUNT)!=count ||
        !shota_same(shota_ticket(r,bank)+32,revision,20)) return 0;
    r[SHOTA_PREVIOUS]=r[SHOTA_GOOD];
    r[SHOTA_GOOD]=(unsigned char)bank;
    r[SHOTA_PENDING]=SHOTA_NONE;
    r[SHOTA_ATTEMPTS]=0;
    return shota_advance(r);
}
static inline int shota_rollback(unsigned char *r)
{
    if (r[SHOTA_PENDING]!=SHOTA_NONE) return shota_decide(r,r[SHOTA_GOOD])==1;
    if (r[SHOTA_GOOD]==SHOTA_NONE) return 0;
    return shota_decide(r,r[SHOTA_PREVIOUS])==1;
}
#endif
