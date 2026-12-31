# Sheng Keyboard

This module runs inside [Sheng Desk](../sheng-desk/README.md). It asks macOS
to display its own keyboard. There is no separate app, background service,
virtual HID device, key event capture, event injection or preference edit.

## Desktop

1. In the Desk menu, choose **显示屏幕键盘**. If the enabled Apple palette is
   unavailable, open **无障碍键盘设置** and enable Accessibility Keyboard in
   System Settings → Accessibility → Keyboard. The Input menu also offers
   **显示虚拟键盘**. See [Apple's keyboard guide](https://support.apple.com/zh-cn/guide/mac-help/mchlc74c1c9f/27/mac/27).
2. For auto-show, enable **自动弹出屏幕键盘** in the Desk menu and confirm the prompt.
   If macOS asks for Accessibility permission, review Sheng Desk in
   System Settings → Privacy & Security → Accessibility. After granting permission,
   choose auto-show again. macOS may require reopening the app. The permission
   is system-wide for the app. Desk's opt-in ends when Desk quits.
3. Focus an ordinary editable field. If the system offers no selectable palette,
   leave the Input menu visible in System Settings → Keyboard → Text Input → Edit.
   In authorized auto-show mode, Desk can use the system Input menu's
   **Show Keyboard Viewer** command in English, Simplified Chinese or Traditional
   Chinese. Desk only targets the installed Apple TextInputMenuAgent. Unknown
   labels, a hidden menu or a different structure can prevent a request.
   The manual settings button remains available.

Automatic display follows focus changes, including application activation.
It cannot distinguish a tap from a mouse click or programmatic focus. Desk
observes only the foreground application's focus notification. It checks the
control's role, subrole, enabled state and whether the value is writable.
It never reads the value, selected text, caret, typed keys or clipboard.
It only checks menu titles inside the system Input menu. A successful request
does not prove that a window appeared. Close the keyboard using its own close
button. Desk never dismisses a keyboard the user may need.

Secure fields, secure input, Switch Control, inactive sessions and clients
without accessible editable controls do not trigger automatic display. A true
`ShengKeyboardCover.ShengCoverAttached` or a primary USB/Bluetooth HID keyboard
suppresses automatic display. A false `ShengCoverInputEnabled` restores auto-show
for a folded cover. An absent cover or missing presence property leaves the
feature available. Desk checks registry metadata on focus and at the Desk
sample interval, without opening a device. A change in keyboard availability
causes one fresh focus check. Composite peripherals can identify as keyboards.
An older driver reporting only attachment cannot tell whether a cover is folded.
Use manual display in these cases.

## Login and lock screen

Desk's **登录窗口键盘** shortcut opens the Lock Screen pane after showing
instructions. In System Settings → Lock Screen → Accessibility Options, turn on
Accessibility Keyboard. This is an Apple setting for **all users** at the login
window. It may require administrator authorization. See
[Apple's login guide](https://support.apple.com/zh-cn/guide/mac-help/mchlaa57f797/27/mac/27).
Desktop keyboard settings are separate.

Desk runs only after sign-in. It cannot supply first-login input, configure
loginwindow on the user's behalf or provide a preboot keyboard. Keep a physical
keyboard available until login and screen unlock have both been checked on
the target system. The login option alone does not establish lock-screen or
FileVault preboot support.

## Verification

Run `python3 scripts/check-sheng-osk-host.py` to exercise the portable policy
with C11 and C++17 and inspect the menu and permission boundaries.
The AppKit code, system menu structure, permission prompts and keyboard
visibility require a Mac. On sheng macOS 27.3, check these separately.

- Deny permission. Manual settings and power controls remain available.
- Grant permission, opt in again and focus an editable TextEdit document.
  Move to a read-only view, a password field and a different application.
- Repeat with the cover and a Bluetooth or USB keyboard. Fold the cover behind
  the screen or disconnect the keyboard while a field stays focused. Check the
  manual path with each device attached.
- Revoke permission, switch users, sleep and wake. Check that no stale focus
  reopens the keyboard and that a new session starts with automatic mode off.
- Check locked-screen input and a fresh login separately using the system
  option. Do not record credentials or screenshots of a login attempt.
