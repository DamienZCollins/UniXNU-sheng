# Sheng Desk

Open Sheng Desk in a signed-in macOS desktop session. Its menu bar item shows the
battery temperature, power mode and power source. Click it to see the USB-C
temperature, open Sheng Power, show the system keyboard, change the temporary
sleep hold or open local diagnostics. Closing the window keeps the menu available.
Click the Dock icon or choose **本机诊断** to reopen the window. Choose **退出 Sheng Desk**
to stop the app. It has no installer, login item or launch agent.

The menu samples the same four read-only exports as [Sheng Power](../sheng-power/README.md)
every four seconds on an active desktop and on opening the menu. Both apps use
the same parser, expiry limits and mode confirmation. A dash indicates missing
or stale data. The pack and connector temperatures refer to different sensors.
Older kernels lacking sample ages cannot supply a verified pack temperature.
**电源与温度** starts the bundled Power app in a separate process. Only Power can
request a mode change. It still requires confirmation and macOS authorization.
Power can remain open after Desk quits.

Opening or refreshing diagnostics reads the maintenance kernel revision,
selected numeric fields from the Wi-Fi and local key service summaries and
the latest open-network association stage. It does not show network names
or key material. The Wi-Fi count comes from the driver cache. Key service
status does not establish account readiness. The storage line distinguishes
a resumed Data overlay from a fresh, missing, read-only or failed backend.
Preserve data and investigate an unexpected storage state before account
changes. See [Apple services](../sheng-apple/README.md). Desk does not sign in to any
account, transmit diagnostics or save a log.

**保持唤醒 20 分钟** requests two expiring idle-sleep assertions. Tap again to release
them. Desk releases both on a partial failure, sleep, an inactive desktop or exit.
These assertions leave manual sleep and the user's sleep settings intact.

## Focus Pen

Open the menu to update the [pen status](../sheng-pen/README.md). It shows
whether the current boot requested the driver, whether the input service
started and whether the touch worker recently saw a BLE device. Decoded
frame and pressure counters come from the current boot. A stale reading
shows a wait state. **触控笔配对设置…** opens system Bluetooth settings.
The app never pairs a device or changes input thresholds.

## Keyboard

**显示屏幕键盘** asks macOS for its enabled keyboard palette. **无障碍键盘设置**
opens System Settings if the keyboard is unavailable. For optional focus-based
automatic display, permission details and login window setup, see
[Sheng Keyboard](../sheng-osk/README.md). Auto-show defaults to off on each launch.

## Display

**自动旋转** and **按环境光调整色温** start separate instances of the bundled
[display helper](../sheng-rotation/README.md). The helper operates on the
active, unmirrored built-in panel and checks for a signed-in local user.
The display and color controls each have a per-user lock shared with the
standalone tool. Stop automatic rotation to use **恢复横屏**. The bundled
helper accepts only these three menu commands. It has no compensation mode
or login item. Quitting Desk stops its children and leaves separately started
tools alone. The private rotation setter and actual panel confirmation still
need a target-system test.

## Checks and packaging

Run `python3 scripts/check-sheng-desk-host.py` and
`python3 scripts/check-sheng-power-host.py` for the C/C++ tests and integration
checks. They do not build an app.

On a Mac with Xcode, `bash tools/sheng-desk/build.sh "$PWD/build/sheng-desk"`
produces `Sheng-Desk.zip`. The script signs the nested Power app and display helper first, checks
the two CPU slices and synthetic self-tests, then verifies the signed bundle.
The separately packaged Power app is optional. Ad hoc builds lack Apple
notarization and macOS may require approval. Quit Desk and delete its app
to remove it. Revoke its Accessibility permission in System Settings if granted.
