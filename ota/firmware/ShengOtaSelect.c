// SPDX-License-Identifier: BSD-2-Clause-Patent
// Select one packed FAT before the original ramdisk publishes Block I/O.
// The embedded image remains the immutable recovery baseline.
#include "ShengOtaBoot.h"
#include "ShengOtaRescue.h"
#include "ShengOtaUfs.h"
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>
#include <Protocol/Decompress.h>
#include "ShengOtaPayload.h"
#include "sha-256.h"

STATIC EFI_GUID InfoGuid=SHOTA_BOOT_INFO_GUID;
STATIC SHOTA_BOOT_INFO Info;
STATIC EFI_HANDLE InfoHandle;

static inline int shota_sha256(const unsigned char *data,unsigned size,unsigned char out[32])
{
    calc_sha_256(out,data,size);
    return 1;
}
#include "ShengOtaGeometry.h"

#define SHOTA_META_BLOCKS 15u
#define SHOTA_READ_UNIT 256u

STATIC BOOLEAN
ReadMetadata(UINT8 *m, UINT8 identity[48])
{
    UINT64 blocks=ShengOtaUfsBlocks();
    return blocks==SHOTA_USER_LAST+6ULL &&
           !EFI_ERROR(ShengOtaUfsRead(0,6,m)) &&
           !EFI_ERROR(ShengOtaUfsRead(blocks-5,5,m+6u*SHOTA_BLOCK)) &&
           !EFI_ERROR(ShengOtaUfsRead(SHOTA_USER_FIRST,1,m+11u*SHOTA_BLOCK)) &&
           !EFI_ERROR(ShengOtaUfsRead(SHOTA_DATA_FIRST,1,m+12u*SHOTA_BLOCK)) &&
           shota_geometry(m,m+6u*SHOTA_BLOCK,blocks,m+11u*SHOTA_BLOCK,m+12u*SHOTA_BLOCK,identity) &&
           !EFI_ERROR(ShengOtaUfsRead(SHOTA_FIRST,2,m+13u*SHOTA_BLOCK));
}

STATIC UINT8 *
ReadBank(CONST UINT8 *record, UINT32 bank, UINTN *bytes, BOOLEAN *transient)
{
    if (bank>1u) return NULL;
    CONST UINT8 *ticket=shota_ticket(record,bank);
    if (!shota_trusted(ticket)) return NULL;
    UINT32 size=(UINT32)shota_u64(ticket+24), n=size/SHOTA_BLOCK;
    UINT8 *p=AllocatePages(n);
    if (!p) { *transient=TRUE; return NULL; }
    crypto_sha512_ctx ctx;
    UINT8 digest[64];
    crypto_sha512_init(&ctx);
    for (UINT32 pos=0;pos<n;) {
        UINT32 count=MIN(n-pos,SHOTA_READ_UNIT);
        UINT8 *chunk=p+(UINTN)pos*SHOTA_BLOCK;
        if (EFI_ERROR(ShengOtaUfsRead(shota_bank_lba(bank)+pos,count,chunk))) {
            *transient=TRUE;
            goto failed;
        }
        crypto_sha512_update(&ctx,chunk,(UINTN)count*SHOTA_BLOCK);
        pos+=count;
    }
    crypto_sha512_final(&ctx,digest);
    if (!shota_same(digest,ticket+56,64) || !shota_framed(p,size)) goto failed;
    *bytes=size;
    return p;
failed:
    ZeroMem(p,size);
    FreePages(p,n);
    return NULL;
}

VOID
ShengOtaSelect(UINT64 *Start, UINT64 *End)
{
    UINT8 identity[48]={0}, *records=NULL, *record=NULL, *bankBytes=NULL;
    UINTN length=0;
    UINT32 bank=SHOTA_NONE;
    EFI_DECOMPRESS_PROTOCOL *decompress=NULL;
    EFI_STATUS status;
    BOOLEAN valid=FALSE,trial=FALSE,transient=FALSE;
    UINT64 gen=0;
    int active=-1,update=-1;
    // A deliberate rescue boots only the original embedded FAT, even
    // when the system disk or a previously confirmed bank is unavailable.
    if (ShotaRescueRequested()) return;
    if (!Start || !End || !*Start || *End<=*Start || *End-*Start>SHOTA_MAX_BYTES ||
        !shota_framed((CONST UINT8 *)(UINTN)*Start,(UINT32)(*End-*Start)) ||
        EFI_ERROR(gBS->LocateProtocol(&gEfiDecompressProtocolGuid,NULL,(VOID **)&decompress)) ||
        !decompress || InfoHandle!=NULL) return;
    // Allocate before taking ownership of the controller. Never forward
    // metadata, diagnostics, machine identifiers or DMA addresses to the OS.
    UINT8 *meta=AllocateZeroPool(SHOTA_META_BLOCKS*SHOTA_BLOCK);
    if (!meta) return;
    status=ShengOtaUfsOpen();
    if (EFI_ERROR(status) || !ReadMetadata(meta,identity)) goto release;
    records=meta+13u*SHOTA_BLOCK;
    active=shota_select(records,identity,shota_key,shota_pin);
    if (active<0) goto release;
    record=records+(UINTN)active*SHOTA_BLOCK;
    if (!shota_owned(record)) goto release;
    bank=record[SHOTA_PENDING];
    if (shota_eligible(record,bank)) {
        bankBytes=ReadBank(record,bank,&length,&transient);
        if (transient) goto release;
        trial=bankBytes!=NULL;
    }
    if (!bankBytes) {
        bank=record[SHOTA_GOOD];
        bankBytes=ReadBank(record,bank,&length,&transient);
        if (transient) goto release;
        if (!bankBytes) {
            bank=record[SHOTA_PREVIOUS];
            bankBytes=ReadBank(record,bank,&length,&transient);
            if (transient) goto release;
            if (!bankBytes) bank=SHOTA_NONE;
        }
    }
    update=shota_decide(record,bank);
    if (update<0) goto release;
    if (update) {
        // A trial is never handed to DarwinBoot without a durable increment.
        // The transport writes only one metadata sector, with FUA and readback.
        UINT32 alt=1u-(UINT32)active;
        if (shota_record_valid(record,alt,identity,shota_key,shota_pin)!=1 ||
            EFI_ERROR(ShengOtaUfsEnableRecords()) ||
            EFI_ERROR(ShengOtaUfsWriteRecord(alt,record))) goto release;
    }
    gen=shota_u64(record+SHOTA_COUNT);
    valid=TRUE;
release:
    status=ShengOtaUfsClose();
    ZeroMem(meta,SHOTA_META_BLOCKS*SHOTA_BLOCK);
    FreePool(meta);
    if (EFI_ERROR(status)) {
        // Do not hand an outstanding controller or stale DMA to the kernel.
        gRT->ResetSystem(EfiResetCold,EFI_DEVICE_ERROR,0,NULL);
        CpuDeadLoop();
        return;
    }
    if (valid) {
        Info.Magic=SHOTA_BOOT_MAGIC;
        Info.Mode=bank==SHOTA_NONE ? 0u : (trial ? 1u:3u)+bank;
        Info.Generation=gen;
        CopyMem(Info.Profile,SHOTA_PROFILE,sizeof(Info.Profile));
        if (!EFI_ERROR(gBS->InstallProtocolInterface(&InfoHandle,&InfoGuid,EFI_NATIVE_INTERFACE,&Info))) {
            if (bankBytes) {
                *Start=(UINT64)(UINTN)bankBytes;
                *End=*Start+length;
            }
            return;
        }
    }
    if (bankBytes) {
        ZeroMem(bankBytes,length);
        FreePages(bankBytes,length/SHOTA_BLOCK);
    }
}
