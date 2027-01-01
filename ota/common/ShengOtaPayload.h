// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_OTA_PAYLOAD_H
#define SHENG_OTA_PAYLOAD_H
#include "ShengOtaLayout.h"
#include "monocypher-ed25519.h"

// The same pinned implementation and public key are staged into the boot
// selector and the maintenance kernel. Ticket bytes have a fixed target,
// signed length, digest, revision, publisher fingerprint and release serial.
static inline int shota_verify(const unsigned char *signature,const unsigned char *key,
                               const unsigned char *data,unsigned bytes)
{
    return crypto_ed25519_check(signature,key,data,bytes)==0;
}
#include "ShengOtaJournal.h"
#include "ShengOtaTrust.h"

static inline int shota_trusted(const unsigned char *t)
{
    return shota_ticket_valid(t,shota_key,shota_pin) && shota_u64(t+184)==SHOTA_FLOOR &&
           shota_u64(t+16)>SHOTA_FLOOR;
}

static inline int shota_owned(const unsigned char *r)
{
    if (shota_u64(r+SHOTA_HIGH)<SHOTA_FLOOR) return 0;
    for (unsigned i=0;i<2;++i)
        if (!shota_blank(shota_ticket(r,i),SHOTA_TICKET_BYTES) &&
            (shota_u64(shota_ticket(r,i)+16)<=SHOTA_FLOOR ||
             shota_u64(shota_ticket(r,i)+184)!=SHOTA_FLOOR)) return 0;
    return 1;
}

// Verify the entire compact FAT framing before it can reach the loader.
// The release publisher also verifies the decoded tree and board inputs.
static inline int shota_framed(const unsigned char *data,unsigned length)
{
    static const unsigned char magic[8]={'U','N','X','N','F','A','T','1'};
    if (!data || length<SHOTA_BLOCK || length>SHOTA_MAX_BYTES || length%SHOTA_BLOCK ||
        !shota_same(data,magic,8) || shota_u64(data+8)!=(256u<<20) ||
        shota_u32(data+16)!=(1u<<20) || shota_u32(data+20)!=256u) return 0;
    unsigned offset=24u+256u*8u;
    for (unsigned i=0;i<256u;++i) {
        unsigned start=shota_u32(data+24u+8u*i);
        unsigned n=shota_u32(data+28u+8u*i);
        if (start!=offset || start>length || n<8 || n>(2u<<20) || n>length-start ||
            shota_u32(data+start)!=n-8 || shota_u32(data+start+4)!=(1u<<20)) return 0;
        offset=(start+n+7u)&~7u;
        if (offset>length || !shota_blank(data+start+n,offset-start-n)) return 0;
    }
    return offset<=length && length-offset<SHOTA_BLOCK && shota_blank(data+offset,length-offset);
}
#endif
