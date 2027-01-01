// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_OTA_STORE_H
#define SHENG_OTA_STORE_H

#include "ShengOtaLayout.h"
#define SHOTA_STORE_MAX_BLOCKS 16u

#ifdef __cplusplus
extern "C" {
#endif
// All operations except the sleep query run on one sleepable sysctl thread.
// Return 1 on success, 0 on failure. Close every successful open on all exits.
// All buffers are kernel memory. Relative block 0 is SHOTA_FIRST on LUN 0.
int shota_store_open(unsigned char identity[48]);
int shota_store_read(unsigned relative, unsigned blocks, void *dst);
// Validate both records and choose the inactive bank and alternate record
// before granting access. SHOTA_NONE as a bank allows a record update only.
int shota_store_permit(unsigned target_bank, unsigned record_slot);
int shota_store_write(unsigned relative, unsigned blocks, const void *src);
int shota_store_sync(void);
void shota_store_close(void);
// IRQ-safe and nonblocking. Zero means the CPU sleep wait must be skipped.
int shota_store_sleep_barrier(void);
#ifdef __cplusplus
}
#endif
#endif
