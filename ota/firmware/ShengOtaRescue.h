// SPDX-License-Identifier: BSD-2-Clause-Patent
// Optional sheng RamDisk DXE check before opening UFS. The pinned
// ShengSpmiKeys.h supplies the v7 observer read commands and key polarities.
#ifndef SHENG_OTA_RESCUE_H
#define SHENG_OTA_RESCUE_H

#include <Uefi.h>
#include <Library/BaseLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include "ShengSpmiKeys.h"

#define SHOTA_RESCUE_SAMPLES      6u
#define SHOTA_RESCUE_INTERVAL_US  20000u

// Both volume buttons, power released, from the first sample through 100 ms.
// A missing channel, a timed-out or failed sample, or key bounce leaves the
// ordinary selector in control. Never wait for a press or for release.
static inline int ShotaRescueRequested(void)
{
    // Same EE 0 and NS_DEVICE mapping as shengPkg's ShengKeyInputDxe.
    const struct sk_arbiter arbiter = {
        (volatile uint32_t *)(UINTN)0x0C400000UL,
        (volatile uint32_t *)(UINTN)0x0C440000UL,
        0
    };
    struct sk_keys keys = { -1, -1 };
    if (!gBS || !gBS->RaiseTPL || !gBS->RestoreTPL || !gBS->Stall ||
        sk_open(&arbiter, &keys) != 0 || keys.pon < 0 || keys.pon >= 1024 ||
        keys.gpio < 0 || keys.gpio >= 1024 || keys.pon == keys.gpio) return 0;

    for (unsigned i = 0; i < SHOTA_RESCUE_SAMPLES; ++i) {
        if (i && EFI_ERROR(gBS->Stall(SHOTA_RESCUE_INTERVAL_US))) return 0;
        // Exclude a TPL_CALLBACK key poll only for this pair of bounded
        // observer transactions. Never change IRQ routing or acknowledge it.
        uint8_t pressed = 0;
        EFI_TPL saved = gBS->RaiseTPL(TPL_NOTIFY);
        MemoryFence();
        int error = sk_sample(&arbiter, &keys, &pressed);
        MemoryFence();
        gBS->RestoreTPL(saved);
        if (error || pressed != (SK_KEY_VOLDOWN | SK_KEY_VOLUP)) return 0;
    }
    return 1;
}

#endif
