// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_OTA_INTERNAL_H
#define SHENG_OTA_INTERNAL_H

#include <Uefi.h>
#include <Library/BaseMemoryLib.h>
#include <Library/CacheMaintenanceLib.h>
#include <Library/IoLib.h>

// An isolated 32-bit device address space. The page tables themselves and
// the caller's destination buffer are never part of the mapping.
#define OTA_IOVA         0x40000000U
#define OTA_TABLE_PAGES  3U
#define OTA_DATA_BYTES   (1024U * 1024U)
#define OTA_DMA_PAGES    (2U + OTA_DATA_BYTES / EFI_PAGE_SIZE)
#define OTA_ALLOC_PAGES  (OTA_TABLE_PAGES + OTA_DMA_PAGES)

STATIC inline VOID
OtaBarrier (VOID)
{
  __asm__ volatile ("dsb sy\n\tisb" ::: "memory");
}

STATIC inline UINT64
OtaTicks (VOID)
{
  UINT64 Ticks;
  __asm__ volatile ("isb\n\tmrs %0, cntpct_el0" : "=r" (Ticks));
  return Ticks;
}

// Use both a counter deadline and a poll bound, including during teardown.
STATIC inline BOOLEAN
OtaWait (UINTN Address, UINT32 Mask, UINT32 Wanted, UINT64 Ticks)
{
  UINT64 Start = OtaTicks ();
  for (UINTN I = 0; I < 1000000U && OtaTicks () - Start < Ticks; ++I) {
    if ((MmioRead32 (Address) & Mask) == Wanted) return TRUE;
  }
  return FALSE;
}

EFI_STATUS ShengOtaStreamAttach (UINT64 Allocation, UINT64 TicksPerMs);
BOOLEAN    ShengOtaStreamValid (VOID);
EFI_STATUS ShengOtaStreamDetach (VOID);

#endif
