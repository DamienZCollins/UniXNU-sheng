// SPDX-License-Identifier: BSD-2-Clause-Patent
// The OTA pool lives within the unallocated part of the existing log
// reservation. All offsets are 4096-byte logical blocks on LUN 0.
// No offset or size in this layout is controlled by the download.
#ifndef SHENG_OTA_LAYOUT_H
#define SHENG_OTA_LAYOUT_H
#define SHOTA_BLOCK             4096u
#define SHOTA_USER_FIRST        3094592u
#define SHOTA_USER_LAST         64007162u
#define SHOTA_DATA_FIRST        8693098u
#define SHOTA_DATA_PAGES        55050240u
#define SHOTA_FIRST             63746048u
#define SHOTA_BANK0             63746304u
#define SHOTA_BANK1             63795456u
#define SHOTA_BANK_BLOCKS       49152u
#define SHOTA_END               63844608u
#define SHOTA_TICKET_BYTES      256u
#define SHOTA_MAX_BYTES         (SHOTA_BLOCK * SHOTA_BANK_BLOCKS)
#define SHOTA_MAX_ATTEMPTS      2u
#define SHOTA_RECORD_TICKETS    256u
#define SHOTA_BLOCK_CRC         (SHOTA_BLOCK - 4u)
#define SHOTA_NONE              3u
#define SHOTA_GOOD              144u
#define SHOTA_PENDING           145u

#if SHOTA_FIRST < SHOTA_USER_LAST + 1u - 262144u || SHOTA_END > SHOTA_USER_LAST + 1u - 73728u || \
    SHOTA_FIRST + 2u > SHOTA_BANK0 || SHOTA_BANK0 + SHOTA_BANK_BLOCKS != SHOTA_BANK1 || \
    SHOTA_BANK1 + SHOTA_BANK_BLOCKS != SHOTA_END || \
    SHOTA_DATA_FIRST + 1u + ((SHOTA_DATA_PAGES + 32767u) / 32768u) + SHOTA_DATA_PAGES != SHOTA_USER_LAST + 1u - 262144u
#error Unsafe sheng update window
#endif
static inline unsigned shota_u32(const unsigned char *p)
{
    return (unsigned)p[0] | ((unsigned)p[1] << 8) | ((unsigned)p[2] << 16) | ((unsigned)p[3] << 24);
}
static inline unsigned long long shota_u64(const unsigned char *p)
{
    return shota_u32(p) | ((unsigned long long)shota_u32(p+4) << 32);
}
static inline void shota_put32(unsigned char *p, unsigned v)
{
    for (unsigned i=0; i<4; ++i) p[i]=(unsigned char)(v >> (8*i));
}
static inline void shota_put64(unsigned char *p, unsigned long long v)
{
    shota_put32(p,(unsigned)v);
    shota_put32(p+4,(unsigned)(v>>32));
}
static inline unsigned shota_crc32(const unsigned char *p, unsigned length)
{
    unsigned v=0xffffffffu;
    for (unsigned j=0; j<length; ++j) {
        v^=p[j];
        for (unsigned k=0;k<8;++k) v=(v>>1)^(0xedb88320u & (0u-(v&1u)));
    }
    return ~v;
}
#endif
