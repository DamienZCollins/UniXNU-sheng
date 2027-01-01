// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_OTA_UFS_H
#define SHENG_OTA_UFS_H

#include <Uefi.h>

// Private, synchronous interface for the sheng RamDisk DXE selector. One session
// per boot. Call Close even after Open fails. A failed Close forbids handoff.
EFI_STATUS ShengOtaUfsOpen (VOID);
UINT64     ShengOtaUfsBlocks (VOID);
EFI_STATUS ShengOtaUfsRead (UINT64 AbsoluteLba, UINT32 Blocks, VOID *Buffer);

// Call only after validating both GPTs, SHNGROOT, SHNGDATA and the update
// records. Supply the alternate record number, never an absolute address.
EFI_STATUS ShengOtaUfsEnableRecords (VOID);
EFI_STATUS ShengOtaUfsWriteRecord (UINT32 Slot, CONST VOID *Block4096);
EFI_STATUS ShengOtaUfsClose (VOID);

#endif
