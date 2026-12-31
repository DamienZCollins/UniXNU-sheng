# Sheng Power

This foreground macOS panel is for sheng with the 27.3 kernel and the mode 4 CPU governor.
Build it on a Mac with Xcode by running `bash tools/sheng-power/build.sh`.
The build signs the universal app ad hoc, checks both architectures and runs a synthetic
`--self-test` with no hardware access or authorization prompt. It is not notarized.

The panel samples three local sheng sysctls every four seconds while visible.
It displays cached pack and connector temperatures, the busiest CPU domain at the latest
governor sample, external power, system thermal pressure and the current mode.
These readings are neither simultaneous nor direct measurements of the case temperature,
wall power or charger temperature. A short app launch can fall between samples.
The firmware normally refreshes the pack every 60 seconds on battery and every 8 to 10
seconds with the display on and a charger attached. A dash means the reading is unavailable.

The panel checks the kernel's `battery-raw: temp_age_ms` against a 25-second limit on
external power or 80 seconds on battery. Both temperature fields must agree, the raw
temperature and USB online bits must be valid, and the charger and battery must agree
on the power source. A failed property request or an unrelated reply cannot renew a
temperature reading. Earlier kernels without this age field, including `2a3fb9c`, keep
the panel read-only. The panel hides the pack temperature on those kernels.

The USB probe must advance between valid readings within seven seconds. Opening or
restoring the window, waking from sleep, a gap in readings or a counter reset restarts
this check. On external power the panel waits for that check before allowing standard mode.

On an otherwise cool device, tap the low power button to request mode 1.
The other button requests standard mode 0. These are the only writes. Each request
requires an explicit confirmation and uses the macOS administrator authorization dialog.
This tool has no network access paths, logging, login item, background helper, sleep
assertion or in-app credential field. Closing the panel stops polling. A mode request
overrides automatic policy for this boot, even after switching back to standard. A later
normal boot restores automatic control. The panel never changes the charger, refresh rate,
boot arguments, partitions or Data.

The mode label shows the board setting. It is marked unconfirmed until a mode 4
governor sample at most three seconds old agrees. After authorization the panel waits
up to 12 seconds to confirm the requested mode. Sleep interrupts confirmation. The UI
inhibits switching on high readings, missing pack data and elevated thermal warnings.
It cannot guarantee a temperature change. This UI has no safety function. Stop use and charging if
the device is unusually hot. Never heat the device to test the panel.

Run `python3 scripts/check-sheng-power-host.py` for the portable parser tests.
