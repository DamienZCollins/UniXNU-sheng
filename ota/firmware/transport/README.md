# Optional sheng UFS transport for early payload selection

This source targets Xiaomi Pad 6S Pro, SM8550, 8 GiB, 256 GB storage,
macOS 27.3 (26C5035r) and the single-system 210 GiB Data profile.
It has only source-level checks. No UEFI build, physical I/O, cold start or
power-loss recovery has been verified. Keep this experiment out of daily
firmware until each handoff and recovery path has been tested.

## Integration

Use a disposable overlay of the revisions in
[companion-pins.toml](../../../configs/companion-pins.toml). The transport
belongs inside the existing `UniXNURamDiskDxe` driver. It publishes no UFS
Block I/O protocol, registers no callbacks and never interprets the sheng FDT
as a diagnostic mailbox. Keep `SHENG_VENDOR_HW=0` and `SHENG_BOOT_GUARD=1`.

1. Apply [MemoryMapLib.patch](MemoryMapLib.patch) to the staged
   [uefi-sheng tree](https://github.com/UniXNU/uefi-sheng/tree/f8cd5789f33614fabee0901fbb512b050efbaa58).
   It adds only the GCC page at `0x177000` and three HCI pages at
   `0x1d84000`. The apps SMMU range already exists. Never call this code
   with the unmodified MMIO map.
2. Place `ShengOtaUfs.c`, `ShengOtaStream.c`, `ShengOtaUfs.h`,
   `ShengOtaInternal.h` and the common
   [ShengOtaLayout.h](../../common/ShengOtaLayout.h) beside
   [UniXNURamDiskDxe.c](https://github.com/UniXNU/UniXNU/blob/114d5fa7cfd0a8108a5c40e95dea0fd6c6aa1197/package/UniXNUPkg/Driver/UniXNURamDiskDxe/UniXNURamDiskDxe.c)
   in the staged UniXNU package. Add both C files to the INF's
   `[Sources]` and `IoLib`, `CacheMaintenanceLib` to `[LibraryClasses]`.
   The existing MdePkg and other library declarations suffice for the
   transport. The board provides both libraries. Use AARCH64 CLANGPDB C
   with the board's ordinary flags. No C++ runtime or compiler flags are
   required. Ensure CPU, timer and watchdog initialization precedes the
   selector, including firmware that changes DXE dispatch order.
3. Call the selector from `PublishInitrd` after identifying the original
   embedded `UNXNFAT1` buffer and before committing the RAM block device.
   Preserve that buffer until the new payload and journal transaction
   have passed all checks. Publish one read-only FAT volume.

## Session contract

Use one synchronous caller on the boot CPU, with no other UFS or SMMU
programming in progress. Always call `ShengOtaUfsClose()` on every path,
even when `ShengOtaUfsOpen()` fails. If close fails, stop and reset before
any kernel handoff. A stuck controller can require an independently booted
rescue image. The selector can return to the embedded payload after a
clean close.

`ShengOtaUfsBlocks()` returns zero until the controller confirms a 4096-byte
block size and exactly 64007168 blocks. This is the fixed layout assumption
from the last userdata LBA and five backup GPT blocks. Confirm it on the
specific device before any write trial. `ShengOtaUfsRead(lba, blocks, buf)`
uses absolute LBAs on LUN 0. The caller supplies room for all requested blocks.

| Purpose | Permitted half-open LBA range |
| --- | --- |
| Protective MBR and primary GPT | [0, 6) |
| Backup GPT | [64007163, 64007168) |
| SHNGROOT header | [3094592, 3094593) |
| SHNGDATA header | [8693098, 8693099) |
| Two update records | [63746048, 63746050) |
| Two 192 MiB payload banks | [63746304, 63844608) |

The selector must verify both GPTs, root and Data headers, installation
identity, signed ticket, candidate bytes and record sequence. Read all
15 metadata blocks. Only then call `ShengOtaUfsEnableRecords()` and
`ShengOtaUfsWriteRecord(alternate, block4096)`. Slot 0 or 1 is the
**other** record. The selector chooses it. CRC checks catch torn records
and do not authenticate them. The transport requires an intact peer and an
intact replacement, checks that neither observed record changed, sends a
single forced-unit-access WRITE(10), then rereads and compares both records.
It cannot provision an empty pool, install a bank, change a GPT or clear
Android slot flags. A failed write or readback consumes the attempt. Never
boot a trial following such a failure.

## Handoff and evidence

The driver borrows a stopped single queue and a free, disabled SMMU bank
below the shared top bank. It accepts either an unused stream or one exact
UFS match for `0x60` on the idle top bank. It restores that single route
without touching any other master or changing the top bank itself. Masked,
duplicate or translating matches, ASID conflicts and pending requests fail.

Three page-table pages map only the request list, command page and 1 MiB
bounce buffer. The driver verifies all entries and context registers
before routing and on both sides of a transfer. It probes each translation
when ATOS is implemented. The known sheng register tuple with ATOSNS set
never accesses the optional translation registers. The controller must
independently read capacity and each metadata block twice, with different
buffer fills. A global or context fault stops the transaction. These checks
still need real controller and DMA validation.

The transport restores the borrowed registers and interrupt
mask, leaving the request list stopped for
[ShengUfs](../../../drivers/ShengUfs/RootQueue.h). A device awakened from
power-down stays active. An uncertain completion or teardown leaves the
reserved DMA allocation in place and makes close fail.

The register definitions follow [GccUfs.h](../../../drivers/ShengUfs/GccUfs.h).
The queue and memory policy follow [NativeUfs.cpp](../../../drivers/ShengUfs/NativeUfs.cpp),
[TransferPoll.h](../../../drivers/ShengUfs/TransferPoll.h) and
[SmmuTakeover.h](../../../drivers/ShengUfs/SmmuTakeover.h) at
`d9cdb02ce0f9a601224612cbbc791dc71c101801`. The free-bank and ASID checks
follow `UniXNU-sm8550-common/kits/Sm8550Platform/Sm8550AppsSmmu.c`.

The UFS command layout and bounded transfer design adapt the
[OnePlus loader](https://github.com/yzddmr6/onepluspad-2pro-macos/tree/f54fbf6c57a8a744725562eb211d82712d6c9869/firmware/ufs-loader).
Its [notices](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/NOTICE)
credit Project-SunUEFI (slwyts) at `e195e1c7f11a2beb89648abf5c74b72d9071a66d`
for the underlying DMA layouts. Its WRITE(10) constructor cites
`cd35a262de254850a2b23a34f56de0cdd3697795`. Retain the [license](LICENSE)
and these notices with distributions.

Run the source checks from the board repository. The optional `--uefi`
argument checks the original MMIO patch context. If installed, pycparser
parses the C grammar with EDK types and assembly stubbed.

```sh
python3 -I -B scripts/check-sheng-ota-uefi-transport.py --uefi ../uefi-sheng
```

Remaining hardware gates include read-only controller and capacity checks,
GPT and header comparison against independent evidence, CRC rejection, the
XNU storage handoff, persistent Data, display and input, and a recovery test
on a separately provisioned installation. Verify watchdog reset behavior
before allowing trial selection or a real journal write.
