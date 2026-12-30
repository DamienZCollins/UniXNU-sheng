# macOS 27.3 integration on the 8 GiB sheng

Base: v1.0.2 plus the existing fork configuration at 9e924e6. Runtime verification is pending. These changes do not require erasing Data.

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
| [#373](https://github.com/UniXNU/UniXNU-sheng/pull/373) by lihaoyun6 | `af9f829a54cd` | dark-panel wake only, adapted to the 1.0.2 button loop |
| [#380](https://github.com/UniXNU/UniXNU-sheng/pull/380) by NoobMaster233 | `10f40740a2a2` | single-plane DP pitch |
| [#301](https://github.com/UniXNU/UniXNU-sheng/pull/301) by thirjp | `6fad5ea677ce` | optional panel timing |
| [#316](https://github.com/UniXNU/UniXNU-sheng/pull/316) by NoobMaster233 | `34cd8748ee59` | two-lane HBR3 and fallback |
| [#327](https://github.com/UniXNU/UniXNU-sheng/pull/327) by ivkiwi | `5baa042ad451` | dyld retry and null trace guard |
| [#332](https://github.com/UniXNU/UniXNU-sheng/pull/332) by mataht | `33f8b9179de6` | deferred external display registration with a retained instance |

## Additional changes

The v1.1.0 scan ABI and board callbacks are paired with the driver at 247804bdb864f8ac7c7f3f105ed00954ebaae171. This includes the firmware recovery change. The DP host check uses 03752e64881af734a1b95e0be012194d6e590186 from the same series. Other companion pins remain unchanged.

The association test reproduced a new 60-second power-save throttle after a failed scan. The board now timestamps completed wildcard sweeps, keeps radio and cached completions separate, and preserves the active scan on a merged submission error. The test covers failure, abort, overlapping requests, delayed cached events and disconnect. The host models do not drive a physical radio.

The v1.1.0 camera revision 8d4d13150ff062154538525111593afec412b330 and the UVC description use BT.709. No camera enablement flag changes. The standby readiness hunk is from 68001ad394c6af54f629b8e81e23ba68d7c0850d. The power key keeps its separate dark-panel wake path. Panel timing remains at the original default.

The board invalidates delayed Wi-Fi tickets on disconnect, abort, clear and radio completion. A stale response cannot complete a newer request. A settled link can scan for hidden names even while power saving. The test reproduced the extra completion before the ticket fix. The display hotplug port keeps this revision's DP callback retention API and queries the service held by the caller during start, avoiding a separate global instance pointer.

The pager fixture uses the pinned XNU source with the device patches in series order. On a Linux host with shim Mach types, five of eleven 4 KiB cases failed on the base and all passed after #327. The active 16 KiB installation still requires separate validation.

## Host compatibility and tablet access

The GPR ready query uses explicit zero initialization without changing its wire fields. The audio client, command and effect tests pass under Clang 21 on Linux. The HAL case still needs macOS. Compare the original board configuration and this branch with `python3 scripts/check-aks-diag-export-host.py --upstream-board PATH`. No key service driver change is made by this test.

[Sheng Desk](../tools/sheng-desk/README.md) is a separate foreground tool for tablet use. It provides a system keyboard shortcut, a 20-minute idle wake option and selected board status fields. This desktop approach avoids requiring a login-window agent or a new kernel HID path. It is optional and is never installed by the boot image.

## Validation

Run the board host checks with Clang and ASan/UBSan. The Bluetooth shared test uses --tree pointing to the resolved macOS tree. The event test accepts --source for the pinned XNU kern_event.c. The firmware reader supports --vfs-only when the on-disk blobs have not been staged. The keyboard controller command check requires separately extracted firmware.

On hardware, test a temporary boot first. Check the desktop, saved data, internal display and touch before a sleep/wake cycle. Check scan results, automatic reconnect, Bluetooth and the headset or cover. Verify external DP output on a dock separately. Do not use Initialize on an existing installation.
