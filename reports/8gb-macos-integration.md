# macOS 27.3 integration on the 8 GiB sheng

The original 8 GiB configuration at 9e924e6 and the changes through f21c946 are merged with [v1.1.2](https://github.com/UniXNU/UniXNU-sheng/releases/tag/v1.1.2). The device uses macOS 27.3 (26C5035r) and 16 KiB CPU pages. The build targets an existing installation and requires the original installation seed. Runtime checks on the tablet are pending.

The core, NativeMetal, UEFI, feeds and component lock match the release. The only device submodule change from v1.1.2 is QcaBluetooth. This includes the display composition, cursor, A740 submission, QcomIris and NativeTouchID changes. The board configuration and the manual boot-only workflow match f21c946. The package script prepares the stock fingerprint inputs earlier. A successful host check cannot establish Apple Account sign-in, biometric enrollment, battery life or physical display modes.

The selections below are scoped ports. Some were already in the release and some required an adaptation.

## Selected board changes

| Upstream change | Head | Scope |
| --- | --- | --- |
| [#280](https://github.com/UniXNU/UniXNU-sheng/pull/280) by filipnavara | `216158a1d7d6` | RSSI bounds |
| [#260](https://github.com/UniXNU/UniXNU-sheng/pull/260) by witheredAd | `6fddaec9a62d` | Bluetooth sleep power requests |
| [#324](https://github.com/UniXNU/UniXNU-sheng/pull/324) by John962-65 | `d7e301ee21eb` | DTS fetch retry and tests |
| [#247](https://github.com/UniXNU/UniXNU-sheng/pull/247) by zus12873 | `cf443ce2d24e` | DP wake retry |
| [#302](https://github.com/UniXNU/UniXNU-sheng/pull/302) by thirjp | `c8c0f535575f` | rectangular panel geometry |
| [#319](https://github.com/UniXNU/UniXNU-sheng/pull/319) by zus12873 | `42832dd8aba5` | missing temperature report |
| [#333](https://github.com/UniXNU/UniXNU-sheng/pull/333) by mataht | `baf2de7f6cc8` | WN8030 modifier mapping |
| [#371](https://github.com/UniXNU/UniXNU-sheng/pull/371) by lihaoyun6 | `a30cae188c4f` | display enumeration |
| [#373](https://github.com/UniXNU/UniXNU-sheng/pull/373) by lihaoyun6 | `af9f829a54cd` | dark-panel wake only, on the release physical press edge |
| [#380](https://github.com/UniXNU/UniXNU-sheng/pull/380) by NoobMaster233 | `10f40740a2a2` | single-plane DP pitch |
| [#301](https://github.com/UniXNU/UniXNU-sheng/pull/301) by thirjp | `6fad5ea677ce` | optional panel timing |
| [#316](https://github.com/UniXNU/UniXNU-sheng/pull/316) by NoobMaster233 | `34cd8748ee59` | two-lane HBR3 and fallback |
| [#327](https://github.com/UniXNU/UniXNU-sheng/pull/327) by ivkiwi | `5baa042ad451` | dyld retry and null trace guard |
| [#332](https://github.com/UniXNU/UniXNU-sheng/pull/332) by mataht | `33f8b9179de6` | deferred external display registration with a retained instance |

## Bluetooth keyboard readiness

The device selects [QcaBluetooth #12](https://github.com/UniXNU/QcaBluetooth/pull/12) at `ce1e365f52dec190dc8db9134e995792226039c4`. This changes the built-in transport. The controller firmware and the macOS Bluetooth services stay at their original versions. The separate [board change #260](https://github.com/UniXNU/UniXNU-sheng/pull/260) handles sleep power requests.

A low-energy keyboard connection can reach the remote version exchange and then wait for the initial data length event until it times out. If both sides advertise Data Length Extension and no length event has arrived, the new driver reports the default length to the host. Real controller notifications still pass through. The patch also handles queued events during transmit flush.

Both revisions passed their runtime tests. A separate ASan and UBSan fixture varied H4 fragmentation, feature bits, prior length notification, disconnect, receive capacity and connection type. In the 128 cases that required an initial event, the release produced 0 and the new revision produced 128. Neither revision added a notification in the other 1,920 cases. These inputs simulate controller traffic. Hardware testing must verify pairing, text entry and reconnection after sleep.

## Fingerprint firmware in a clean build

[Board issue #387](https://github.com/UniXNU/UniXNU-sheng/issues/387) reported that the runtime could be assembled before firmware extraction. The normal macOS package command runs the existing download and extraction steps before runtime assembly if either file is absent. It reuses the verified cache during the UEFI build and sets `UNIXNU_REQUIRE_FINGERPRINT_TA=1` for runtime staging. A successful package must stage both `fpcsheng.mbn` and `keymint.mbn` from the board-approved manifest. Firmware remains outside Git.

The sensor, database transport and owner policy tests passed on Linux. The per-boot initialization test ran with a declaration for the missing Darwin header and its existing test stub. Stock staging was tested with both approved files and with missing, truncated, swapped and corrupt inputs. The actual hardware tests are fingerprint enrollment, lock-screen unlock after password login and password fallback. Neither the biometric service nor the authentication policy is patched here.

## Additional changes

The v1.1.0 scan ABI and board callbacks are paired with the driver at 247804bdb864f8ac7c7f3f105ed00954ebaae171. This includes the firmware recovery change. The DP host check uses 03752e64881af734a1b95e0be012194d6e590186 from the same series. The release pins supersede the original standalone backports.

The association test reproduced a new 60-second power-save throttle after a failed scan. The board now timestamps completed wildcard sweeps, keeps radio and cached completions separate, and preserves the active scan on a merged submission error. The test covers failure, abort, overlapping requests, delayed cached events and disconnect. The host models do not drive a physical radio.

The v1.1.0 camera revision 8d4d13150ff062154538525111593afec412b330 and the UVC description use BT.709. No camera enablement flag changes. The standby readiness hunk is from 68001ad394c6af54f629b8e81e23ba68d7c0850d. The dark-panel wake path shares the physical button edge with the release lock-screen sleep path. A wake press and its release are consumed together. The optional panel timing change uses the DPU hardware lock and retries after contention. The default stays at 120 Hz.

The board invalidates delayed Wi-Fi tickets on disconnect, abort, clear and radio completion. A stale response cannot complete a newer request. A settled link can scan for hidden names even while power saving. The test reproduced the extra completion before the ticket fix. The display hotplug port keeps this revision's DP callback retention API and queries the service held by the caller during start, avoiding a separate global instance pointer.

The pager fixture uses the pinned XNU source with the device patches in series order. On a Linux host with shim Mach types, five of eleven 4 KiB cases failed on the base and all passed after #327. The active 16 KiB installation still requires separate validation.

## Host compatibility and tablet access

The GPR ready query uses explicit zero initialization without changing its wire fields. The audio client, command and effect tests pass under Clang 21 on Linux. The HAL case passed separately on a macOS runner before this merge. Compare the original board configuration and this branch with `python3 scripts/check-aks-diag-export-host.py --upstream-board PATH`. No key service driver change is made by this test.

[Sheng Desk](../tools/sheng-desk/README.md) is a separate foreground tool for tablet use. It provides a system keyboard shortcut, a 20-minute idle wake option and selected board status fields. This desktop approach avoids requiring a login-window agent or a new kernel HID path. It is optional and is never installed by the boot image.

## Validation

The merged source passed 56 host checks. This includes 4,096 panel transition cases and the new video and cursor paths. Linux skips the Darwin HAL and camera ABI subchecks. The camera objects were also cross-compiled for arm64e. A separate host fixture ran 256 combinations through the merged button loop. The AKS export fixture supplies the new process and user callbacks and checks the per-user fields. These checks do not exercise real keys, a live fingerprint sensor or Apple Account authentication.

Run the board host checks with Clang and ASan/UBSan. The Bluetooth shared test uses --tree pointing to the resolved macOS tree. The event test accepts --source for the pinned XNU kern_event.c. The firmware reader supports --vfs-only when the on-disk blobs have not been staged. The keyboard controller command check requires separately extracted firmware.

On hardware, test a temporary boot first. Check the desktop, saved data, internal display and touch before a sleep/wake cycle. Check scan results, automatic reconnect, Bluetooth and the headset or cover. Verify external DP output on a dock separately. Do not use Initialize on an existing installation.
