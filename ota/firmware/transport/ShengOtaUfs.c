// SPDX-License-Identifier: BSD-2-Clause-Patent
// Copyright (c) 2026 yzddMr6 and contributors. All rights reserved.
// Adapted from the UFS loader at f54fbf6, with sheng's single-queue
// takeover and completion checks. See LICENSE and README.md.
#include "ShengOtaUfs.h"
#include "ShengOtaInternal.h"
#include "ShengOtaLayout.h"
#include <Library/UefiBootServicesTableLib.h>

// These are SM8550 offsets from drivers/ShengUfs/GccUfs.h.
#define GCC_BASE                      0x00100000U
#define GCC_UFS_PHY_GDSCR             0x77004U
#define GCC_UFS_PHY_AXI_ENABLE        0x77018U
#define GCC_UFS_PHY_AHB_ENABLE        0x77024U
#define GCC_AGGRE_UFS_PHY_AXI_ENABLE  0x770E4U
#define UFS_HC_BASE                   0x01D84000U
#define UFS_FATAL                     0x71880U
#define LUN_BLOCKS                    64007168U
#define UCD_RESPONSE                  512U
#define UCD_PRDT                      1024U
#define PRD_BYTES                     (256U * 1024U)
#define MAX_BLOCKS                    (OTA_DATA_BYTES / SHOTA_BLOCK)
#define SEEN_ALL                      0x7FFFU

// Never let an unrelated layout update silently expand the physical grant.
#if SHOTA_BLOCK != 4096U || SHOTA_USER_FIRST != 3094592U || SHOTA_USER_LAST != 64007162U || \
    SHOTA_DATA_FIRST != 8693098U || SHOTA_FIRST != 63746048U || SHOTA_BANK0 != 63746304U || \
    SHOTA_BANK1 != 63795456U || SHOTA_BANK_BLOCKS != 49152U || SHOTA_END != 63844608U || \
    SHOTA_USER_LAST + 6U != LUN_BLOCKS || SHOTA_BLOCK_CRC != 4092U
#error Review the sheng OTA transport before changing its storage geometry
#endif

enum { Cap = 0, Is = 0x20, Ie = 0x24, Hcs = 0x30, Hce = 0x34, ListLo = 0x50,
       ListHi = 0x54, Doorbell = 0x58, Run = 0x60, Tasks = 0x78, Mcq = 0x300 };

STATIC struct {
  EFI_PHYSICAL_ADDRESS Allocation;
  UINT32 *Trl;
  UINT8 *Ucd, *Data;
  UINT64 TicksPerMs;
  UINT32 OldLo, OldHi, OldIe, OldCompletion, Seen;
  UINT8 Records[2][SHOTA_BLOCK];
  BOOLEAN Used, Claimed, InFlight, Ready, Granted, Consumed, Unsafe;
} mHost;

STATIC UINT32
ReadHc (UINT32 Offset)
{
  return MmioRead32 (UFS_HC_BASE + Offset);
}

STATIC VOID
WriteHc (UINT32 Offset, UINT32 Value)
{
  MmioWrite32 (UFS_HC_BASE + Offset, Value);
  OtaBarrier ();
}

STATIC BOOLEAN
Idle (VOID)
{
  return (ReadHc (Hce) & BIT0) && (ReadHc (Hcs) & 15U) == 15U &&
         ReadHc (Doorbell) == 0 && ReadHc (Tasks) == 0 && !(ReadHc (Is) & UFS_FATAL);
}

STATIC BOOLEAN
ClockOn (UINT32 Offset)
{
  UINT32 Value = MmioRead32 (GCC_BASE + Offset);
  // An idle, hardware-gated AHB or aggregate branch may report CLK_OFF.
  return Value != MAX_UINT32 && (Value & BIT0) && (!(Value & BIT31) || (Value & BIT1));
}

STATIC BOOLEAN
InRange (UINT64 Lba, UINT32 Blocks, UINT64 First, UINT64 End)
{
  return Blocks && Lba >= First && Lba < End && Blocks <= End - Lba;
}

STATIC BOOLEAN
Readable (UINT64 Lba, UINT32 Blocks)
{
  return InRange (Lba, Blocks, 0, 6) ||
         InRange (Lba, Blocks, LUN_BLOCKS - 5, LUN_BLOCKS) ||
         InRange (Lba, Blocks, SHOTA_USER_FIRST, SHOTA_USER_FIRST + 1) ||
         InRange (Lba, Blocks, SHOTA_DATA_FIRST, SHOTA_DATA_FIRST + 1) ||
         InRange (Lba, Blocks, SHOTA_FIRST, SHOTA_FIRST + 2) ||
         InRange (Lba, Blocks, SHOTA_BANK0, SHOTA_END);
}

STATIC UINT32
GetBe32 (CONST UINT8 *P)
{
  return ((UINT32)P[0] << 24) | ((UINT32)P[1] << 16) | ((UINT32)P[2] << 8) | P[3];
}

STATIC VOID
PutBe32 (UINT8 *P, UINT32 Value)
{
  for (UINTN I = 0; I < 4; ++I) P[3 - I] = (UINT8)(Value >> (8 * I));
}

// Slot 0. Each object owns whole pages so cache maintenance never touches
// unrelated data. Never reuse the descriptor after an uncertain completion.
STATIC EFI_STATUS
Submit (UINT32 Bytes, BOOLEAN Out)
{
  if (mHost.InFlight || Bytes > OTA_DATA_BYTES || !Idle () || ReadHc (Run) != 1 ||
      ReadHc (ListLo) != OTA_IOVA || ReadHc (ListHi) || ReadHc (Ie) ||
      !ShengOtaStreamValid ()) return EFI_DEVICE_ERROR;
  WriteBackInvalidateDataCacheRange (mHost.Trl, EFI_PAGE_SIZE);
  WriteBackInvalidateDataCacheRange (mHost.Ucd, EFI_PAGE_SIZE);
  if (Bytes) WriteBackInvalidateDataCacheRange (mHost.Data, Bytes);
  OtaBarrier ();
  UINT64 Start = OtaTicks ();
  mHost.InFlight = TRUE;
  WriteHc (Doorbell, BIT0);
  for (UINTN I = 0; I < 10000000U && OtaTicks () - Start < 1000 * mHost.TicksPerMs; ++I) {
    UINT32 Db = ReadHc (Doorbell);
    if ((Db & ~BIT0) || ReadHc (Tasks) || (ReadHc (Is) & UFS_FATAL)) return EFI_DEVICE_ERROR;
    if (Db & BIT0) continue;
    InvalidateDataCacheRange (mHost.Trl, EFI_PAGE_SIZE);
    UINT32 Ocs = ((volatile UINT32 *)mHost.Trl)[2] & 255U;
    if (Ocs == 15U) continue;
    mHost.InFlight = FALSE;
    if (Ocs || !Idle () || !ShengOtaStreamValid ()) return EFI_DEVICE_ERROR;
    InvalidateDataCacheRange (mHost.Ucd, EFI_PAGE_SIZE);
    if (Bytes && !Out) InvalidateDataCacheRange (mHost.Data, Bytes);
    OtaBarrier ();
    return EFI_SUCCESS;
  }
  return EFI_TIMEOUT;
}

typedef enum { Nop, QueryPower, Resume, TestUnit, Capacity, ReadPages, Record } OP;

// No generic CDB interface. The only data-out command addresses one slot in
// the two-record journal. A WRITE is never retried, even on CHECK CONDITION.
STATIC EFI_STATUS
Command (OP Operation, UINT64 Index, UINT32 Blocks)
{
  UINT8 *Q = mHost.Ucd, *Cdb = Q + 16, *R = Q + UCD_RESPONSE;
  UINT32 *T = mHost.Trl, *Prd = (UINT32 *)(Q + UCD_PRDT);
  BOOLEAN Out = Operation == Record;
  UINT32 Bytes = 0;
  if (mHost.InFlight || mHost.Unsafe) return EFI_DEVICE_ERROR;
  ZeroMem (T, 32);
  ZeroMem (Q, EFI_PAGE_SIZE);
  Q[0] = 1;
  switch (Operation) {
    case Nop:
      Q[0] = 0;
      Q[3] = 1;
      break;
    case QueryPower:
      Q[0] = 0x16;
      Q[3] = 1;
      Q[5] = 1;
      Q[12] = 3;
      Q[13] = 2;
      break;
    case Resume:
      // No-data START STOP UNIT Active on the device WLUN.
      Q[2] = 0xD0;
      Cdb[0] = 0x1B;
      Cdb[4] = 0x10;
      break;
    case TestUnit:
      break;
    case Capacity:
      Bytes = 32;
      Cdb[0] = 0x9E;
      Cdb[1] = 0x10;
      PutBe32 (Cdb + 10, Bytes);
      break;
    case ReadPages:
      if (!Readable (Index, Blocks) || Blocks > MAX_BLOCKS) return EFI_ACCESS_DENIED;
      Bytes = Blocks * SHOTA_BLOCK;
      Cdb[0] = 0x28;
      PutBe32 (Cdb + 2, (UINT32)Index);
      Cdb[7] = (UINT8)(Blocks >> 8);
      Cdb[8] = (UINT8)Blocks;
      break;
    case Record:
      if (!mHost.Ready || !mHost.Granted || !mHost.Consumed || Index > 1 || Blocks != 1)
        return EFI_ACCESS_DENIED;
      mHost.Granted = FALSE;
      Bytes = SHOTA_BLOCK;
      Cdb[0] = 0x2A;
      Cdb[1] = 0x08; // FUA
      PutBe32 (Cdb + 2, SHOTA_FIRST + (UINT32)Index);
      Cdb[8] = 1;
      break;
    default:
      return EFI_UNSUPPORTED;
  }
  // Little-endian UTRD, big-endian UPIU, logical unit 0 and task tag 0
  // for block commands. No more than four 256 KiB PRDs per request.
  T[0] = BIT28 | BIT24;
  T[2] = 15;
  T[4] = OTA_IOVA + EFI_PAGE_SIZE;
  T[6] = ((UCD_RESPONSE / 4) << 16) | (UCD_RESPONSE / 4);
  if (Bytes) {
    T[0] |= Out ? BIT25 : BIT26;
    Q[1] = Out ? 0x20 : 0x40;
    PutBe32 (Q + 12, Bytes);
    T[7] = ((UCD_PRDT / 4) << 16) | (1U + (Bytes - 1U) / PRD_BYTES);
    for (UINT32 At = 0; At < Bytes; At += PRD_BYTES, Prd += 4) {
      Prd[0] = OTA_IOVA + 2U * EFI_PAGE_SIZE + At;
      Prd[3] = MIN (Bytes - At, PRD_BYTES) - 1;
    }
  }
  EFI_STATUS Status = Submit (Bytes, Out);
  if (EFI_ERROR (Status)) return Status;
  UINT32 Length = ((UINT32)R[10] << 8) | R[11];
  UINT8 Type = Operation == Nop ? 0x20 : Operation == QueryPower ? 0x36 : 0x21;
  if (R[0] != Type || R[2] != (Operation == Resume ? 0xD0 : 0) ||
      R[3] != (Operation == Nop || Operation == QueryPower ? 1 : 0) ||
      R[8] || Length > UCD_RESPONSE - 32) return EFI_COMPROMISED_DATA;
  if (Operation == TestUnit && R[6] <= 1 && R[7] == 2 && Length >= 6 &&
      !(R[1] & 0x60) && GetBe32 (R + 12) == 0) {
    UINT32 Sense = ((UINT32)R[32] << 8) | R[33];
    UINT8 Format = R[34] & 0x7F;
    if (Sense + 2 != Length) return EFI_COMPROMISED_DATA;
    if ((Format == 0x70 || Format == 0x71) && Sense >= 14 &&
        ((R[36] & 15) == 6 || ((R[36] & 15) == 2 && R[46] == 4 && R[47] == 1)))
      return EFI_NOT_READY;
    if ((Format == 0x72 || Format == 0x73) &&
        ((R[35] & 15) == 6 || ((R[35] & 15) == 2 && R[36] == 4 && R[37] == 1)))
      return EFI_NOT_READY;
  }
  if (R[6] || R[7] || Length) return EFI_DEVICE_ERROR;
  if (Operation == QueryPower)
    return GetBe32 (R + 12) == 0x03020000U ? EFI_SUCCESS : EFI_COMPROMISED_DATA;
  if (Operation != Nop && ((R[1] & 0x60) || GetBe32 (R + 12))) return EFI_BAD_BUFFER_SIZE;
  return EFI_SUCCESS;
}

STATIC EFI_STATUS
CheckLun (VOID)
{
  EFI_STATUS Status = Command (Nop, 0, 0);
  if (EFI_ERROR (Status)) return Status;
  Status = Command (QueryPower, 0, 0);
  if (EFI_ERROR (Status)) return Status;
  UINT32 Power = GetBe32 (mHost.Ucd + UCD_RESPONSE + 20);
  if (Power != 0x11) {
    if (Power != 0x22 && Power != 0x33) return EFI_UNSUPPORTED;
    Status = Command (Resume, 0, 0);
    if (EFI_ERROR (Status)) return Status;
    if (EFI_ERROR (gBS->Stall (50000))) return EFI_DEVICE_ERROR;
  }
  for (UINTN I = 0; I < 20; ++I) {
    Status = Command (TestUnit, 0, 0);
    if (Status != EFI_NOT_READY) break;
    if (EFI_ERROR (gBS->Stall (10000))) return EFI_DEVICE_ERROR;
  }
  if (EFI_ERROR (Status)) return Status;
  // Independent readback before trusting any location. A stale DMA buffer
  // must not satisfy the same check twice on hardware without ATOS.
  for (UINT32 I = 0; I < 2; ++I) {
    SetMem (mHost.Data, 32, I ? 0xA5 : 0x5A);
    Status = Command (Capacity, 0, 0);
    if (EFI_ERROR (Status)) return Status;
    if (GetBe32 (mHost.Data) || GetBe32 (mHost.Data + 4) != LUN_BLOCKS - 1 ||
        GetBe32 (mHost.Data + 8) != SHOTA_BLOCK || !ShengOtaStreamValid ()) return EFI_UNSUPPORTED;
  }
  return EFI_SUCCESS;
}

EFI_STATUS
ShengOtaUfsOpen (VOID)
{
  if (mHost.Used) return EFI_ALREADY_STARTED;
  mHost.Used = TRUE;
  UINT64 Frequency;
  __asm__ volatile ("mrs %0, cntfrq_el0" : "=r" (Frequency));
  if (Frequency < 1000 || Frequency > MAX_UINT32) return EFI_UNSUPPORTED;
  mHost.TicksPerMs = Frequency / 1000;
  UINT32 Gdsc = MmioRead32 (GCC_BASE + GCC_UFS_PHY_GDSCR);
  if (Gdsc == MAX_UINT32 || !(Gdsc & BIT31) || !ClockOn (GCC_UFS_PHY_AXI_ENABLE) ||
      !ClockOn (GCC_UFS_PHY_AHB_ENABLE) || !ClockOn (GCC_AGGRE_UFS_PHY_AXI_ENABLE))
    return EFI_NOT_READY;
  if (!Idle () || ((ReadHc (Cap) & BIT30) && (ReadHc (Mcq) & BIT0))) return EFI_NOT_READY;
  EFI_PHYSICAL_ADDRESS Address = MAX_UINT32;
  EFI_STATUS Status = gBS->AllocatePages (AllocateMaxAddress, EfiReservedMemoryType,
                                         OTA_ALLOC_PAGES, &Address);
  if (EFI_ERROR (Status)) return Status;
  mHost.Allocation = Address;
  mHost.Trl = (UINT32 *)(UINTN)(Address + OTA_TABLE_PAGES * EFI_PAGE_SIZE);
  mHost.Ucd = (UINT8 *)mHost.Trl + EFI_PAGE_SIZE;
  mHost.Data = mHost.Ucd + EFI_PAGE_SIZE;
  ZeroMem (mHost.Trl, OTA_DMA_PAGES * EFI_PAGE_SIZE);
  if (!Idle ()) return EFI_NOT_READY;
  mHost.OldLo = ReadHc (ListLo);
  mHost.OldHi = ReadHc (ListHi);
  mHost.OldIe = ReadHc (Ie);
  mHost.OldCompletion = ReadHc (Is) & BIT0;
  mHost.Claimed = TRUE;
  WriteHc (Ie, 0);
  WriteHc (Run, 0);
  if (!OtaWait (UFS_HC_BASE + Run, BIT0, 0, 100 * mHost.TicksPerMs) ||
      ReadHc (Ie) || !Idle ()) return EFI_NOT_READY;
  Status = ShengOtaStreamAttach (Address, mHost.TicksPerMs);
  if (EFI_ERROR (Status)) return Status;
  if (!Idle () || ReadHc (Run)) return EFI_DEVICE_ERROR;
  WriteHc (ListLo, OTA_IOVA);
  WriteHc (ListHi, 0);
  if (ReadHc (ListLo) != OTA_IOVA || ReadHc (ListHi)) return EFI_DEVICE_ERROR;
  WriteHc (Run, 1);
  if (!OtaWait (UFS_HC_BASE + Run, BIT0, 1, 100 * mHost.TicksPerMs) ||
      !OtaWait (UFS_HC_BASE + Hcs, 15U, 15U, 100 * mHost.TicksPerMs)) return EFI_TIMEOUT;
  Status = CheckLun ();
  mHost.Ready = !EFI_ERROR (Status);
  return Status;
}

UINT64
ShengOtaUfsBlocks (VOID)
{
  return mHost.Ready ? LUN_BLOCKS : 0;
}

STATIC EFI_STATUS
Observe (UINT64 Lba, UINT32 Blocks)
{
  if (Lba >= SHOTA_BANK0 && Lba < SHOTA_END) return EFI_SUCCESS;
  for (UINT32 I = 0; I < Blocks; ++I) {
    UINT64 At = Lba + I;
    if (At < 6) mHost.Seen |= 1U << At;
    else if (At >= LUN_BLOCKS - 5) mHost.Seen |= 1U << (6 + At - (LUN_BLOCKS - 5));
    else if (At == SHOTA_USER_FIRST) mHost.Seen |= BIT11;
    else if (At == SHOTA_DATA_FIRST) mHost.Seen |= BIT12;
    else if (At == SHOTA_FIRST || At == SHOTA_FIRST + 1) {
      UINT32 Slot = (UINT32)(At - SHOTA_FIRST);
      UINT8 *Block = mHost.Data + I * SHOTA_BLOCK;
      if ((mHost.Seen & (BIT13 << Slot)) && CompareMem (mHost.Records[Slot], Block, SHOTA_BLOCK))
        return EFI_MEDIA_CHANGED;
      CopyMem (mHost.Records[Slot], Block, SHOTA_BLOCK);
      mHost.Seen |= BIT13 << Slot;
    } else return EFI_ACCESS_DENIED;
  }
  return EFI_SUCCESS;
}

EFI_STATUS
ShengOtaUfsRead (UINT64 AbsoluteLba, UINT32 Blocks, VOID *Buffer)
{
  if (!mHost.Ready) return EFI_NOT_READY;
  if (!Buffer || !Readable (AbsoluteLba, Blocks)) return EFI_ACCESS_DENIED;
  UINT8 *Next = Buffer;
  while (Blocks) {
    UINT32 Count = MIN (Blocks, MAX_BLOCKS);
    UINTN Size = Count * SHOTA_BLOCK;
    SetMem (mHost.Data, Size, 0xA5);
    EFI_STATUS Status = Command (ReadPages, AbsoluteLba, Count);
    if (!EFI_ERROR (Status) && (AbsoluteLba < SHOTA_BANK0 || AbsoluteLba >= SHOTA_END)) {
      // All 15 metadata blocks must independently round trip through two
      // fresh reads. No caller receives a pointer into mapped DMA memory.
      CopyMem (Next, mHost.Data, Size);
      SetMem (mHost.Data, Size, 0x5A);
      Status = Command (ReadPages, AbsoluteLba, Count);
      if (!EFI_ERROR (Status) && CompareMem (Next, mHost.Data, Size)) Status = EFI_MEDIA_CHANGED;
    }
    if (!EFI_ERROR (Status)) Status = Observe (AbsoluteLba, Count);
    if (EFI_ERROR (Status)) {
      mHost.Ready = FALSE;
      return Status;
    }
    CopyMem (Next, mHost.Data, Count * SHOTA_BLOCK);
    Next += Count * SHOTA_BLOCK;
    AbsoluteLba += Count;
    Blocks -= Count;
  }
  return EFI_SUCCESS;
}

// A transport check against blank or torn media. The selector is responsible
// for the format, signature, binding and sequence of the retained record.
STATIC BOOLEAN
RecordIntact (CONST UINT8 *Block)
{
  return !CompareMem (Block, "SHOTA1\r\n", 8) && shota_u32 (Block + 8) == 1 &&
         shota_u32 (Block + 12) == SHOTA_BLOCK && shota_u64 (Block + 16) &&
         shota_crc32 (Block, SHOTA_BLOCK_CRC) == shota_u32 (Block + SHOTA_BLOCK_CRC);
}

EFI_STATUS
ShengOtaUfsEnableRecords (VOID)
{
  if (!mHost.Ready || mHost.Granted || mHost.Consumed || mHost.Seen != SEEN_ALL ||
      !ShengOtaStreamValid ())
    return EFI_ACCESS_DENIED;
  // The selector has checked both records. Never initialise blank media here.
  if (!RecordIntact (mHost.Records[0]) && !RecordIntact (mHost.Records[1])) return EFI_NOT_FOUND;
  mHost.Granted = TRUE;
  return EFI_SUCCESS;
}

EFI_STATUS
ShengOtaUfsWriteRecord (UINT32 Slot, CONST VOID *Block4096)
{
  if (!mHost.Ready || !mHost.Granted || mHost.Consumed || Slot > 1 || !Block4096 ||
      !RecordIntact (Block4096) || !RecordIntact (mHost.Records[1U - Slot])) return EFI_ACCESS_DENIED;
  CONST UINT8 *Previous = mHost.Records[1U - Slot], *Next = Block4096;
  if (shota_u64 (Next + 16) != shota_u64 (Previous + 16) + 1u ||
      ((shota_u64 (Next + 16) - 1u) & 1u) != Slot ||
      CompareMem (Previous + 24, Next + 24, 120)) return EFI_ACCESS_DENIED;
  mHost.Consumed = TRUE;
  ZeroMem (mHost.Data, 2 * SHOTA_BLOCK);
  EFI_STATUS Status = Command (ReadPages, SHOTA_FIRST, 2);
  if (!EFI_ERROR (Status) && CompareMem (mHost.Data, mHost.Records, sizeof (mHost.Records)))
    Status = EFI_MEDIA_CHANGED;
  if (!EFI_ERROR (Status)) {
    CopyMem (mHost.Data, Block4096, SHOTA_BLOCK);
    Status = Command (Record, Slot, 1);
  }
  if (!EFI_ERROR (Status)) {
    // A stale bounce buffer must never pass as a successful readback.
    ZeroMem (mHost.Data, 2 * SHOTA_BLOCK);
    Status = Command (ReadPages, SHOTA_FIRST, 2);
  }
  if (!EFI_ERROR (Status)) {
    CopyMem (mHost.Records[Slot], Block4096, SHOTA_BLOCK);
    if (CompareMem (mHost.Data, mHost.Records, sizeof (mHost.Records))) Status = EFI_DEVICE_ERROR;
  }
  mHost.Granted = FALSE;
  if (EFI_ERROR (Status)) mHost.Ready = FALSE;
  return Status;
}

EFI_STATUS
ShengOtaUfsClose (VOID)
{
  mHost.Ready = FALSE;
  mHost.Granted = FALSE;
  if (mHost.Unsafe) return EFI_DEVICE_ERROR;
  mHost.Unsafe = TRUE;
  if (mHost.Claimed) {
    // A timeout may leave DMA live even with DB=0. Quarantine the reserved
    // memory in place. The caller must stop and reset on a failed Close.
    if (mHost.InFlight || !Idle ()) return EFI_DEVICE_ERROR;
    WriteHc (Run, 0);
    if (!OtaWait (UFS_HC_BASE + Run, BIT0, 0, 100 * mHost.TicksPerMs) || !Idle ())
      return EFI_DEVICE_ERROR;
    if (EFI_ERROR (ShengOtaStreamDetach ())) return EFI_DEVICE_ERROR;
    WriteHc (ListLo, mHost.OldLo);
    WriteHc (ListHi, mHost.OldHi);
    if (!mHost.OldCompletion) WriteHc (Is, BIT0);
    WriteHc (Ie, mHost.OldIe);
    if (ReadHc (ListLo) != mHost.OldLo || ReadHc (ListHi) != mHost.OldHi ||
        ReadHc (Ie) != mHost.OldIe || ReadHc (Run) || !Idle ()) return EFI_DEVICE_ERROR;
    mHost.Claimed = FALSE;
  }
  if (mHost.Allocation) {
    ZeroMem ((VOID *)(UINTN)mHost.Allocation, OTA_ALLOC_PAGES * EFI_PAGE_SIZE);
    if (EFI_ERROR (gBS->FreePages (mHost.Allocation, OTA_ALLOC_PAGES))) return EFI_DEVICE_ERROR;
    mHost.Allocation = 0;
  }
  mHost.Unsafe = FALSE;
  return EFI_SUCCESS;
}
