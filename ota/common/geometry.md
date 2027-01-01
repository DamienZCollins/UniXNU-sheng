# Sheng OTA storage checks

This profile accepts one single-system layout for the 8 GB Xiaomi Pad 6S Pro
running macOS 27.3 (26C5035r). A different layout stops the update. Neither
validator reads a device, changes a partition or repairs a header.

All positions are 4096-byte blocks on LUN 0. The end of each range is
exclusive. The board fixes the last userdata block at 64007162. This profile
accepts only a five-block backup GPT immediately after it. The resulting
64007168-block capacity is a prerequisite still awaiting hardware confirmation.

| Region | First block | End |
| --- | ---: | ---: |
| Protective MBR and primary GPT | 0 | 6 |
| SHNGROOT image | 3094592 | 7392320 |
| Persistent Data, including header and bitmap | 8693098 | 63745019 |
| Two OTA state records | 63746048 | 63746050 |
| Payload bank 0 | 63746304 | 63795456 |
| Payload bank 1 | 63795456 | 63844608 |
| Diagnostic export and log | 63933435 | 64007163 |
| Backup GPT | 64007163 | 64007168 |

[ShengOtaLayout.h](ShengOtaLayout.h) keeps both 192 MiB banks and the state
records in the unused part of the 1 GiB reserve. The last 256 MiB of export
space and 32 MiB of log space remain outside the banks. The root image must
leave the 4 MiB guard required by ShengUfs. Persistent Data holds 55050240
pages, a 1680-block presence bitmap and one header.

## Metadata and local binding

Pass six front blocks, five tail blocks, the observed capacity in blocks and
one block from each fixed root and Data start to
`geometry.inspect(front, tail, blocks, root, data)`. Both GPT headers and
their declared arrays must independently pass CRC checks and agree. The
four-block array reservations allow 32, 64, 96 or 128 entries of 128 bytes.
Overlapping partitions, ambiguous labels, a boot slot on LUN 0 or moved
userdata boundaries fail the check.

The 26C5035r root pin covers all 4064 bytes before the manifest digest.
The macOS lab emits the OS, SystemOS and App windows followed by their
three `.vroot` tables in that order, each at a 1 MiB boundary. The test
reconstructs the version 2 manifest from the [public policy metadata](../../scripts/policies/macos-27.3-26C5035r).
Version 1 and reordered tables are unsupported. The kernel still verifies
the actual root contents through VerifiedRoot.

The 48-byte result contains the on-disk disk GUID followed by the seed hash
from the CRC-checked SHNGDATA header. Keep both fields local and out of
logs, releases and network requests. Compare the last 32 bytes with
`geometry.seed_identity(packed)` for the original packed 210 GiB Data seed.
RamBlock hashes `SHNGSEED2`, the little-endian 64-bit logical byte length,
and each nonzero page's little-endian 64-bit index and contents in ascending
order. The SHA-256 of the packed file serves a separate archive check.

Before including [ShengOtaGeometry.h](ShengOtaGeometry.h), supply the platform
adapter `int shota_sha256(const unsigned char *data, unsigned size, unsigned char out[32])`.
It must return 1 on success. Call `shota_geometry` with the same five inputs and
a separate 48-byte output buffer. Require a return value of 1 before using it.
Both interfaces rely on the caller for the actual LUN, block size, exact reads
and comparison with the enrolled installation.

`python3 -I -B scripts/check-sheng-ota-geometry.py` checks synthetic metadata,
sparse seed examples and the shared C constants and digest. It does not
execute the C code or confirm a board layout.
