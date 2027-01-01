// SPDX-License-Identifier: BSD-2-Clause-Patent
// Insert in UniXNULib/Boot.c. The original entry and on-disk menu are never edited.
#include "ShengOtaBoot.h"

STATIC EFI_STATUS
ShengOtaArgs(CONST CHAR16 *Original, CHAR16 **Replacement)
{
    EFI_GUID guid=SHOTA_BOOT_INFO_GUID;
    SHOTA_BOOT_INFO *info=NULL;
    *Replacement=NULL;
    EFI_STATUS status=gBS->LocateProtocol(&guid,NULL,(VOID **)&info);
    if (status==EFI_NOT_FOUND) return EFI_SUCCESS;
    if (EFI_ERROR(status) || !info || info->Magic!=SHOTA_BOOT_MAGIC ||
        CompareMem(info->Profile,SHOTA_PROFILE,sizeof(info->Profile))!=0 ||
        info->Mode>4u || !info->Generation || !Original || StrLen(Original)>930u ||
        StrStr(Original,L"shota-")!=NULL) return EFI_COMPROMISED_DATA;
    CHAR16 *out=AllocateZeroPool(1001u*sizeof(CHAR16));
    if (!out) return EFI_OUT_OF_RESOURCES;
    UINTN count=UnicodeSPrint(out,1001u*sizeof(CHAR16),
        L"%s shota-mode=%u shota-hi=0x%08x shota-lo=0x%08x",
        Original,info->Mode,(UINT32)(info->Generation>>32),(UINT32)info->Generation);
    if (count<=StrLen(Original) || count>994u) {
        FreePool(out);
        return EFI_BAD_BUFFER_SIZE;
    }
    *Replacement=out;
    return EFI_SUCCESS;
}
