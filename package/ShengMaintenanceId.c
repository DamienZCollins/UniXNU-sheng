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
