// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_OTA_BOOT_H
#define SHENG_OTA_BOOT_H
#include <Uefi.h>
#include "ShengOtaProfile.h"

// Private, boot-services-only information between the board DXE and the
// existing loader. It has no device pointer and no writable protocol.
#define SHOTA_BOOT_INFO_GUID \
    { 0x56ae7630,0xa67f,0x42b7,{0x84,0x22,0xe7,0x02,0x27,0xc5,0x35,0x1b} }
#define SHOTA_BOOT_MAGIC 0x53484f54u
typedef struct {
  UINT32 Magic;
  UINT32 Mode; // 0 embedded, 1/2 trial, 3/4 confirmed
  UINT64 Generation;
  CHAR8 Profile[sizeof(SHOTA_PROFILE)];
} SHOTA_BOOT_INFO;

VOID ShengOtaSelect(UINT64 *Start, UINT64 *End);
#endif
