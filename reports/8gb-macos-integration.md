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

## Additional changes

The v1.1.0 scan ABI and board callbacks are paired with the driver at 247804bdb864f8ac7c7f3f105ed00954ebaae171. This includes the firmware recovery change. The DP host check uses 03752e64881af734a1b95e0be012194d6e590186 from the same series. Other companion pins remain unchanged.

The association test reproduced a new 60-second power-save throttle after a failed scan. The board now timestamps completed wildcard sweeps, keeps radio and cached completions separate, and preserves the active scan on a merged submission error. The test covers failure, abort, overlapping requests, delayed cached events and disconnect. The host models do not drive a physical radio.

## Validation

Run the board host checks with Clang and ASan/UBSan. The Bluetooth shared test uses --tree pointing to the resolved macOS tree. The event test accepts --source for the pinned XNU kern_event.c. The firmware reader supports --vfs-only when the on-disk blobs have not been staged. The keyboard controller command check requires separately extracted firmware.

On hardware, test a temporary boot first. Check the desktop, saved data, internal display and touch before a sleep/wake cycle. Check scan results, automatic reconnect, Bluetooth and the headset or cover. Verify external DP output on a dock separately. Do not use Initialize on an existing installation.
