#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check Desk's input policy and integration without AppKit, user data or a device."""
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DESK = ROOT / "tools/sheng-desk"
OSK = ROOT / "tools/sheng-osk"
POWER = ROOT / "tools/sheng-power"


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def contracts():
    desk = (DESK / "main.m").read_text(encoding="utf-8")
    keyboard = (OSK / "ShengKeyboard.m").read_text(encoding="utf-8")
    combined = desk + keyboard + (POWER / "readings.h").read_text(encoding="utf-8")
    for token in ("CGEvent", "NSEvent", "AXUIElementPostKeyboardEvent", "AXUIElementSetAttributeValue",
                  "AXUIElementCopyParameterized", "AXUIElementCopyMultiple", "AXUIElementCreateSystemWide",
                  "kAXSelectedText", "IOHIDManager", "IOHIDUserDevice", "IOServiceOpen", "IOHIDDeviceOpen",
                  "TISEnableInputSource", "TISDeselectInputSource", "NSUserDefaults", "NSPasteboard",
                  "NSAppleScript", "NSTask", "NSURLSession", "dlsym(", "dlopen(", "NSLog(", "system(",
                  "popen(", "SMAppService", "LaunchAgent", "sysctl -w", "with administrator privileges"):
        require(token not in combined, "Unexpected Desk API: " + token)
    require(keyboard.count("kAXValueAttribute") == 1 and
            "AXUIElementIsAttributeSettable(field, kAXValueAttribute," in keyboard,
            "The field value may only be checked for writability")
    before, menu = keyboard.split("static BOOL showFromInputMenu(")
    menu, after = menu.split("@interface ShengKeyboard")
    require("kAXTitleAttribute" not in before + after and "AXUIElementPerformAction" not in before + after,
            "Menu titles and actions belong only to the system Input menu")
    require(all(s in menu for s in ("com.apple.TextInputMenuAgent",
            "/System/Library/CoreServices/TextInputMenuAgent.app", "kAXExtrasMenuBarAttribute",
            "belongsTo(item, pid)", "Show Keyboard Viewer", "显示虚拟键盘", "kAXCancelAction")),
            "Check the system menu path, owner, exact labels and cancellation")
    require(keyboard.count("AXObserverAddNotification(") == 1 and
            "kAXFocusedUIElementChangedNotification" in keyboard and
            "kAXValueChangedNotification" not in keyboard, "Only observe focus transitions")
    require(keyboard.count("AXIsProcessTrustedWithOptions(") == 1 and
            "AXIsProcessTrustedWithOptions(" in keyboard.split("- (BOOL)enableWithPermission {")[1].split("\n}")[0],
            "Only an explicit enable action may request Accessibility access")
    require(desk.count("enableWithPermission") == 1 and
            desk.index("[ask runModal] != NSAlertSecondButtonReturn") < desk.index("enableWithPermission"),
            "Keep auto-show off until the user consents")
    require(all(s in keyboard for s in ('IOServiceMatching("ShengKeyboardCover")', 'if (!cover) return NO;',
            'CFSTR("ShengCoverAttached")', 'CFSTR("ShengCoverInputEnabled")',
            'value == (__bridge id)kCFBooleanTrue', 'value == (__bridge id)kCFBooleanFalse',
            'physical != (coverInUse() || externalKeyboard())',
            '@"PrimaryUsagePage": @1', '@"PrimaryUsage": @6', 'kTISCategoryPaletteInputSource',
            'IsSecureEventInputEnabled()', 'switchControlEnabled', 'CFRunLoopRemoveSource(')),
            "Keep missing and legacy covers usable, and check external keyboards and secure input")
    require(all(s in desk for s in ("NSStatusBar.systemStatusBar", "power_freshness(&s, &chargeClock",
            "packTemperature(s)", "modeStatus(s)", "powerSource(s)", "NSWorkspaceWillSleepNotification",
            "NSWorkspaceSessionDidResignActiveNotification", "com.apple.Lock-Screen-Settings.extension",
            "1200, kIOPMAssertionTimeoutActionRelease", "IOPMAssertionRelease(", "Contents/Helpers/Sheng Power.app")),
            "Missing menu, shared readings, login settings, timeout or suspension handling")
    for action in ("showPower:", "showDesk:", "keyboard:", "toggleAuto:", "loginKeyboard:", "toggle:", "quit:"):
        require(f"action:@selector({action})" in desk and f"- (void){action}" in desk,
                "Missing menu action " + action)
    require(plistlib.loads((DESK / "Info.plist").read_bytes())["CFBundleExecutable"] == "ShengDesk",
            "Unexpected Desk executable")
    build = (DESK / "build.sh").read_text(encoding="utf-8")
    require("ShengKeyboard.m" in build and "-framework ApplicationServices" in build and
            build.index(" --embed") < build.index("codesign --force") < build.index("codesign --verify --deep"),
            "Build and sign the nested app before Desk")
    for path in [DESK / "build.sh", POWER / "build.sh"]:
        subprocess.run(["bash", "-n", str(path)], check=True)
    print("PASS Desk menu, input boundaries, fixed system destinations and package source checks")


def main():
    contracts()
    with tempfile.TemporaryDirectory() as tmp:
        for env, fallback, lang, standard in (("CC", "cc", "c", "c11"), ("CXX", "c++", "c++", "c++17")):
            exe = Path(tmp) / ("osk-" + lang)
            subprocess.run([os.environ.get(env, fallback), "-x", lang, "-std=" + standard,
                            "-Wall", "-Wextra", "-Werror", "-O1", "-g", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=all", "-fno-omit-frame-pointer",
                            str(OSK / "test.c"), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == "__main__":
    main()
