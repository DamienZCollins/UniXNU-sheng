// SPDX-License-Identifier: BSD-2-Clause-Patent
// The source build embeds its public Git revision. Repacking a menu cannot update it.
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/sysctl.h>

SYSCTL_DECL(_kern);
static const char sheng_build[] __attribute__((section("__DATA_CONST,__const"))) =
    "sheng/26C5035r/8gb/16k/" SHENG_MAINTENANCE_COMMIT;
static const char sheng_build_desc[] __attribute__((section("__DATA_CONST,__const"))) =
    "sheng maintenance kernel build and device commit";

static int unixnu_sheng_build SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
    return SYSCTL_OUT(req, sheng_build, sizeof(sheng_build));
}
SYSCTL_PROC(_kern, OID_AUTO, unixnu_sheng_build, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
            NULL, 0, unixnu_sheng_build, "A", sheng_build_desc);

// Versioned catalog of accepted trial switches, independent of their active state.
static const char sheng_trials[] __attribute__((section("__DATA_CONST,__const"))) =
    "sheng-trials/v1/pen4/panel-auto/dp-hidpi/wifi-pcie-retain/cam-af/usb-idle/wake120/eap/dp-audio-check/slot-read";
static const char sheng_trials_desc[] __attribute__((section("__DATA_CONST,__const"))) =
    "Private trial menu compatibility, not current feature state";
static int unixnu_sheng_trials SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
    return SYSCTL_OUT(req, sheng_trials, sizeof(sheng_trials));
}
SYSCTL_PROC(_kern, OID_AUTO, unixnu_sheng_trials, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
            NULL, 0, unixnu_sheng_trials, "A", sheng_trials_desc);

// Distinguish two source builds of the same device commit without changing the original build ID.
static const char sheng_variant[] __attribute__((section("__DATA_CONST,__const"))) =
#if defined(SHENG_MAINTENANCE_ENCODER) && SHENG_MAINTENANCE_ENCODER == 1
    "sheng-features/v1/encoder=1";
#else
    "sheng-features/v1/encoder=0";
#endif
static int unixnu_sheng_variant SYSCTL_HANDLER_ARGS {
#pragma unused(oidp, arg1, arg2)
    return SYSCTL_OUT(req, sheng_variant, sizeof(sheng_variant));
}
SYSCTL_PROC(_kern, OID_AUTO, unixnu_sheng_variant, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED,
            NULL, 0, unixnu_sheng_variant, "A", sheng_build_desc);
