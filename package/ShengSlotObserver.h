// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_SLOT_OBSERVER_H
#define SHENG_SLOT_OBSERVER_H

#include <stddef.h>

// A complete v1 record is 127 printable ASCII bytes and a trailing NUL.
#define SHENG_SLOT_STATUS_BYTES 128u

#ifdef __cplusplus
extern "C" {
#endif

// Sleepable macOS user-request context only. The caller owns authorization
// and a kernel buffer. Handle size probes without calling this function.
// On success the active field describes GPT bit 50. It cannot identify the
// running payload or certify that either slot boots. On error the record is
// cleared and the caller must propagate the errno without copying any data.
// ENOENT means no supported pair. EBADMSG covers malformed, inconsistent
// or ambiguous metadata. ENOTSUP means missing hooks. EBUSY covers an
// unsafe context or an overlapping request. ETIMEDOUT limits further I/O
// after one second. A synchronous transport call may take longer or fail
// with EIO. There is no cached answer or background refresh.
int sheng_slot_status(char *line, size_t capacity);

#ifdef __cplusplus
}
#endif
#endif
