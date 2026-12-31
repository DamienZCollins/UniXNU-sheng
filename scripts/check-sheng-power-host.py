#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the same parser as the app. No device or privileges needed."""
from pathlib import Path
import os
import plistlib
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tools/sheng-power"
ui = (SRC / "main.m").read_text(encoding="utf-8")
controls = re.findall(r'do shell script \\"([^\\]+)\\" with administrator privileges', ui)
expected = ["/usr/sbin/sysctl -w kern.unixnu_power_mode=" + mode for mode in ("1", "0")]
if controls != expected or ui.count("do shell script") != 2 or ui.count("executeAndReturnError:") != 1:
    raise SystemExit("Unexpected helper command")
if ui.count("sysctlbyname(") != 2 or ui.count(",NULL,0)") != 2:
    raise SystemExit("Check read-only sysctl access")
reads = re.findall(r'(?:readText|sysctlbyname)\("([^"]+)"', ui)
if reads != ["kern.unixnu_power_mode", "kern.unixnu_charger_diag", "kern.unixnu_cpufreq"]:
    raise SystemExit("Unexpected power panel reads")
request = ui[ui.index("- (void)request:"):ui.index("- (BOOL)applicationShouldTerminate")]
guards = request.split("can_switch([self reading],target)")
if (len(guards) != 3 or "[ask runModal]!=NSAlertSecondButtonReturn" not in guards[1]
        or "executeAndReturnError:" not in guards[2]):
    raise SystemExit("Mode changes must be rechecked after user confirmation")
if any(token in ui for token in ("NSTask", "NSURL", "setuid(", "system(", "popen(", "NSUserDefaults")):
    raise SystemExit("Unexpected helper API")
info = plistlib.loads((SRC / "Info.plist").read_bytes())
if info["CFBundleExecutable"] != "ShengPower" or info["CFBundlePackageType"] != "APPL":
    raise SystemExit("Unexpected app bundle")
subprocess.run(["bash", "-n", str(SRC / "build.sh")], check=True)
with tempfile.TemporaryDirectory() as tmp:
    test = Path(tmp) / "power-test"
    subprocess.run([os.environ.get("CC", "clang"), "-std=c11", "-Wall", "-Wextra",
                    "-Werror", "-O1", "-g", "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all", "-fno-omit-frame-pointer",
                    str(SRC / "test.c"), "-o", str(test)], check=True)
    subprocess.run([str(test)], check=True)
print("PASS app packaging and fixed command contracts")
