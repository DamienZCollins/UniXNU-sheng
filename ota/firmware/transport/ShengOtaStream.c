// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8550 apps SMMU. See Sm8550AppsSmmu.c, ShengUfs/SmmuTakeover.h and
// NativeUfs.cpp (ufsAtosCheck). Use a private translating bank. A single
// exact, stopped UFS route may already select the shared idle top bank.
#include "ShengOtaInternal.h"

#define APPS_SMMU      0x15000000U
#define UFS_SID        0x60U
#define STREAM_MATCH   (BIT31 | UFS_SID)
#define FAULT_BITS     0xC00001FEU
#define S1_CBAR        0x10000U
#define S1_SCTLR       (BIT6 | BIT5 | BIT0)
#define S1_TCR         (BIT23 | 32U)
#define S1_PAGE        (BIT54 | BIT53 | BIT11 | BIT10 | BIT9 | BIT8 | BIT6 | 3U)
#define S1_ASID        (mStream.Bank << 16)

// The same register list drives capture, verification and restoration.
enum { Tcr2, Tcr, TtbrLo, TtbrHi, UpperLo, UpperHi, Mair, RegCount };
STATIC CONST UINT32 mOffsets[RegCount] = { 0x10, 0x30, 0x20, 0x24, 0x28, 0x2C, 0x38 };
STATIC struct {
  UINTN Bank, Cb, Cbar, Cba2r, Smr, S2cr;
  UINT32 OldRoute, OldMatch, Saved[RegCount], Config[RegCount];
  UINT64 Timeout, Allocation;
  UINTN TopCb, TopCbar, TopCba2r;
  BOOLEAN Touched, SavedContext, RouteTouched, Routed, Unsafe, HasAtos;
} mStream;

STATIC BOOLEAN
Put (UINTN Address, UINT32 Value)
{
  MmioWrite32 (Address, Value);
  OtaBarrier ();
  return MmioRead32 (Address) == Value;
}

// Only the exact, already idle top-bank route used by ShengUfs is eligible
// for temporary redirection. Never change that bank or any other master.
STATIC BOOLEAN
TopBankIdle (VOID)
{
  return !mStream.OldMatch ||
         (MmioRead32 (mStream.TopCb) == 0 && MmioRead32 (mStream.TopCbar) == S1_CBAR &&
          MmioRead32 (mStream.TopCba2r) == 1 &&
          !(MmioRead32 (mStream.TopCb + 0x58) & FAULT_BITS) &&
          !(MmioRead32 (mStream.TopCb + 0x7F4) & BIT0) &&
          (!mStream.HasAtos || !(MmioRead32 (mStream.TopCb + 0x8F0) & BIT0)));
}

STATIC BOOLEAN
PolicyIntact (VOID)
{
  return (MmioRead32 (APPS_SMMU) & (BIT10 | BIT0)) == BIT10 &&
         !MmioRead32 (APPS_SMMU + 0x48) && TopBankIdle ();
}

// Require unmatched streams to fault. Never change the global policy.
STATIC EFI_STATUS
PickStream (VOID)
{
  UINT32 Id0 = MmioRead32 (APPS_SMMU + 0x20);
  UINT32 Id1 = MmioRead32 (APPS_SMMU + 0x24);
  UINT32 Id2 = MmioRead32 (APPS_SMMU + 0x28);
  UINT32 Slots = Id0 & 255U, Banks = Id1 & 255U;
  UINT32 Stage2Only = (Id1 >> 16) & 255U;
  UINT32 Pages = 1U << (((Id1 >> 28) & 7U) + 1U);
  BOOLEAN Used[128] = { FALSE }, Asid[128] = { FALSE };
  if ((Id0 & (BIT30 | BIT27 | BIT8)) != (BIT30 | BIT27) ||
      (Id1 & BIT31) || !(Id2 & BIT12) || Slots == 0 || Slots > 128 ||
      Banks < 3 || Banks > Pages || Stage2Only >= Banks - 1 || Pages > 128 ||
      (Pages + Banks) * EFI_PAGE_SIZE > 0xD0000U ||
      !PolicyIntact ()) return EFI_UNSUPPORTED;
  mStream.HasAtos = !(Id0 & BIT26);
  // The sheng SM8550 reports ATOSNS. Do not access its reserved ATOS
  // registers. Only accept the exact tested register geometry on this path.
  if (!mStream.HasAtos &&
      (Id0 != 0x4C017E69U || Id1 != 0x60000046U || Id2 != 0x00005111U))
    return EFI_UNSUPPORTED;
  for (UINT32 Shift = 0; Shift <= 8; Shift += 4) {
    UINT32 Width = (Id2 >> Shift) & 15U;
    if (Width == 0 || Width > 5) return EFI_UNSUPPORTED;
  }
  mStream.Config[Tcr2] = ((Id2 >> 4) & 15U) | (7U << 15);
  for (UINT32 I = 0; I < Slots; ++I) {
    UINTN Smr = APPS_SMMU + 0x800 + I * 4;
    UINTN S2cr = APPS_SMMU + 0xC00 + I * 4;
    UINT32 Match = MmioRead32 (Smr), Route = MmioRead32 (S2cr);
    if (!(Match & BIT31)) {
      if (!mStream.OldMatch && Match == 0 && (Route == 0 || Route == (2U << 16))) {
        mStream.Smr = Smr;
        mStream.S2cr = S2cr;
        mStream.OldRoute = Route;
      }
      continue;
    }
    UINT32 Mask = (Match >> 16) & 0x7FFFU;
    if (((Match ^ UFS_SID) & 0x7FFFU & ~Mask) == 0) {
      if (mStream.OldMatch || Match != STREAM_MATCH || Route != Banks - 1)
        return EFI_ACCESS_DENIED;
      mStream.Smr = Smr;
      mStream.S2cr = S2cr;
      mStream.OldMatch = Match;
      mStream.OldRoute = Route;
      mStream.TopCb = APPS_SMMU + (Pages + Route) * EFI_PAGE_SIZE;
      mStream.TopCbar = APPS_SMMU + 0x1000 + Route * 4U;
      mStream.TopCba2r = APPS_SMMU + 0x1800 + Route * 4U;
      if (!TopBankIdle ()) return EFI_ACCESS_DENIED;
    }
    if (((Route >> 16) & 3U) == 0) {
      if ((Route & 255U) >= Banks) return EFI_UNSUPPORTED;
      Used[Route & 255U] = TRUE;
    }
  }
  if (!mStream.Smr) return EFI_NOT_FOUND;
  for (UINT32 I = 0; I < Banks; ++I) {
    UINTN Cb = APPS_SMMU + (Pages + I) * EFI_PAGE_SIZE;
    if (!Used[I] && !(MmioRead32 (Cb) & BIT0)) continue;
    UINT32 A = MmioRead32 (Cb + 0x24) >> 16, B = MmioRead32 (Cb + 0x2C) >> 16;
    if (A < 128) Asid[A] = TRUE;
    if (B < 128) Asid[B] = TRUE;
  }
  // ShengUfs reserves the highest context bank for shared bypass streams.
  for (UINT32 I = Banks - 2; I && I >= Stage2Only && Banks - I <= 9; --I) {
    UINTN Cb = APPS_SMMU + (Pages + I) * EFI_PAGE_SIZE;
    UINTN Cbar = APPS_SMMU + 0x1000 + I * 4;
    UINTN Cba2r = APPS_SMMU + 0x1800 + I * 4;
    if (Used[I] || Asid[I] || MmioRead32 (Cbar) || MmioRead32 (Cba2r) ||
        MmioRead32 (Cb) || (MmioRead32 (Cb + 0x58) & FAULT_BITS) ||
        (MmioRead32 (Cb + 0x7F4) & BIT0) ||
        (mStream.HasAtos && (MmioRead32 (Cb + 0x8F0) & BIT0))) continue;
    mStream.Bank = I;
    mStream.Cb = Cb;
    mStream.Cbar = Cbar;
    mStream.Cba2r = Cba2r;
    return EFI_SUCCESS;
  }
  return EFI_NOT_FOUND;
}

STATIC BOOLEAN
SyncAsid (VOID)
{
  MmioWrite32 (mStream.Cb + 0x610, (UINT32)mStream.Bank);
  MmioWrite32 (mStream.Cb + 0x7F0, 0);
  OtaBarrier ();
  return OtaWait (mStream.Cb + 0x7F4, BIT0, 0, mStream.Timeout);
}

STATIC BOOLEAN
Translated (UINT32 Iova, UINT64 Pa)
{
  if (!mStream.HasAtos) return FALSE;
  UINTN Cb = mStream.Cb;
  MmioWrite32 (Cb + 0x800, Iova);
  MmioWrite32 (Cb + 0x804, 0);
  OtaBarrier ();
  if (!OtaWait (Cb + 0x8F0, BIT0, 0, mStream.Timeout)) return FALSE;
  UINT64 Par = MmioRead32 (Cb + 0x50) | ((UINT64)MmioRead32 (Cb + 0x54) << 32);
  return !(Par & BIT0) && (Par & 0x0000FFFFFFFFF000ULL) == Pa;
}

// Software-read the actual three pages after cache maintenance. The only
// valid entries are two links and the exact DMA allocation. No page that
// holds a table, the payload or caller memory may be accessible to UFS.
STATIC BOOLEAN
TablesIntact (VOID)
{
  UINT64 Base = mStream.Allocation;
  if (!Base) return FALSE;
  // The three pages are independently allocated, cleaned during setup
  // and never written by the CPU again until this stream is detached.
  InvalidateDataCacheRange ((VOID *)(UINTN)Base, OTA_TABLE_PAGES * EFI_PAGE_SIZE);
  OtaBarrier ();
  volatile UINT64 *Table = (volatile UINT64 *)(UINTN)Base;
  UINT64 Dma = Base + OTA_TABLE_PAGES * EFI_PAGE_SIZE;
  for (UINTN I = 0; I < 512; ++I) {
    UINT64 L1 = I == (OTA_IOVA >> 30) ? (Base + EFI_PAGE_SIZE) | 3U : 0;
    UINT64 L2 = I == ((OTA_IOVA >> 21) & 511U) ? (Base + 2 * EFI_PAGE_SIZE) | 3U : 0;
    UINT64 L3 = I < OTA_DMA_PAGES ? (Dma + I * EFI_PAGE_SIZE) | S1_PAGE : 0;
    if (Table[I] != L1 || Table[512 + I] != L2 || Table[1024 + I] != L3) return FALSE;
  }
  return TRUE;
}

STATIC BOOLEAN
ContextIntact (VOID)
{
  if (mStream.Unsafe || !PolicyIntact () || !TablesIntact () ||
      MmioRead32 (mStream.Cbar) != S1_CBAR || MmioRead32 (mStream.Cba2r) != 1 ||
      MmioRead32 (mStream.Cb) != S1_SCTLR || (MmioRead32 (mStream.Cb + 0x58) & FAULT_BITS))
    return FALSE;
  for (UINTN I = 0; I < RegCount; ++I) {
    if (MmioRead32 (mStream.Cb + mOffsets[I]) != mStream.Config[I]) return FALSE;
  }
  return TRUE;
}

BOOLEAN
ShengOtaStreamValid (VOID)
{
  return mStream.Routed && ContextIntact () &&
         MmioRead32 (mStream.Smr) == STREAM_MATCH && MmioRead32 (mStream.S2cr) == mStream.Bank;
}

EFI_STATUS
ShengOtaStreamAttach (UINT64 Allocation, UINT64 TicksPerMs)
{
  if (!Allocation || (Allocation & (EFI_PAGE_SIZE - 1)) ||
      Allocation > 0x100000000ULL - OTA_ALLOC_PAGES * EFI_PAGE_SIZE ||
      !TicksPerMs || mStream.Touched) return EFI_INVALID_PARAMETER;
  EFI_STATUS Status = PickStream ();
  if (EFI_ERROR (Status)) return Status;
  mStream.Timeout = 10 * TicksPerMs;
  mStream.Allocation = Allocation;
  UINT64 *Table = (UINT64 *)(UINTN)Allocation;
  UINT64 Dma = Allocation + OTA_TABLE_PAGES * EFI_PAGE_SIZE;
  // 32-bit IOVA, 4 KiB granule, TTBR0 only. One L1 -> L2 -> L3 path.
  ZeroMem (Table, OTA_TABLE_PAGES * EFI_PAGE_SIZE);
  Table[OTA_IOVA >> 30] = (Allocation + EFI_PAGE_SIZE) | 3U;
  Table[512] = (Allocation + 2 * EFI_PAGE_SIZE) | 3U;
  for (UINT32 I = 0; I < OTA_DMA_PAGES; ++I)
    Table[1024 + I] = (Dma + I * EFI_PAGE_SIZE) | S1_PAGE;
  WriteBackInvalidateDataCacheRange (Table, OTA_TABLE_PAGES * EFI_PAGE_SIZE);
  OtaBarrier ();
  mStream.Touched = TRUE;
  if (!Put (mStream.Cba2r, 1) || !Put (mStream.Cbar, S1_CBAR)) return EFI_DEVICE_ERROR;
  for (UINTN I = 0; I < RegCount; ++I)
    mStream.Saved[I] = MmioRead32 (mStream.Cb + mOffsets[I]);
  mStream.SavedContext = TRUE;
  mStream.Config[Tcr] = S1_TCR;
  mStream.Config[TtbrLo] = (UINT32)Allocation;
  mStream.Config[TtbrHi] = (UINT32)S1_ASID;
  mStream.Config[UpperHi] = (UINT32)S1_ASID;
  mStream.Config[Mair] = 0xFF;
  for (UINTN I = 0; I < RegCount; ++I) {
    if (!Put (mStream.Cb + mOffsets[I], mStream.Config[I])) return EFI_DEVICE_ERROR;
  }
  if (!SyncAsid ()) {
    mStream.Unsafe = TRUE;
    return EFI_TIMEOUT;
  }
  if (!Put (mStream.Cb, S1_SCTLR)) return EFI_DEVICE_ERROR;
  if (!ContextIntact ()) return EFI_DEVICE_ERROR;
  if (mStream.HasAtos) {
    for (UINT32 I = 0; I < OTA_DMA_PAGES; ++I) {
      if (!Translated (OTA_IOVA + I * EFI_PAGE_SIZE, Dma + I * EFI_PAGE_SIZE))
        return EFI_DEVICE_ERROR;
    }
  }
  if (!ContextIntact () || MmioRead32 (mStream.Smr) != mStream.OldMatch ||
      MmioRead32 (mStream.S2cr) != mStream.OldRoute) return EFI_DEVICE_ERROR;
  mStream.RouteTouched = TRUE;
  if (!Put (mStream.S2cr, (UINT32)mStream.Bank) ||
      (!mStream.OldMatch && !Put (mStream.Smr, STREAM_MATCH)))
    return EFI_DEVICE_ERROR;
  mStream.Routed = TRUE;
  return ShengOtaStreamValid () ? EFI_SUCCESS : EFI_DEVICE_ERROR;
}

// Called only with both doorbells clear and the request list stopped.
EFI_STATUS
ShengOtaStreamDetach (VOID)
{
  if (!mStream.Touched) return EFI_SUCCESS;
  UINTN Cb = mStream.Cb;
  if (mStream.Unsafe || (mStream.HasAtos && (MmioRead32 (Cb + 0x8F0) & BIT0)) ||
      (MmioRead32 (Cb + 0x7F4) & BIT0) ||
      (mStream.Routed && !ShengOtaStreamValid ())) return EFI_DEVICE_ERROR;
  if (mStream.RouteTouched) {
    UINT32 Match = MmioRead32 (mStream.Smr);
    UINT32 Route = MmioRead32 (mStream.S2cr);
    if (!PolicyIntact () || (Match != mStream.OldMatch && Match != STREAM_MATCH) ||
        (Route != mStream.OldRoute && Route != mStream.Bank) ||
        (!mStream.OldMatch && !Put (mStream.Smr, 0)) ||
        !Put (mStream.S2cr, mStream.OldRoute) ||
        MmioRead32 (mStream.Smr) != mStream.OldMatch) return EFI_DEVICE_ERROR;
    mStream.Routed = FALSE;
  }
  if (mStream.SavedContext) {
    if (!Put (Cb, 0) || !SyncAsid ()) return EFI_DEVICE_ERROR;
    for (UINTN I = 0; I < RegCount; ++I) {
      if (!Put (Cb + mOffsets[I], mStream.Saved[I])) return EFI_DEVICE_ERROR;
    }
  }
  if (!Put (mStream.Cbar, 0) || !Put (mStream.Cba2r, 0)) return EFI_DEVICE_ERROR;
  mStream.Touched = FALSE;
  return EFI_SUCCESS;
}
