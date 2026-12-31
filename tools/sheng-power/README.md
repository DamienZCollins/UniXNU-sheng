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
seconds with the display on and a charger attached. A connected USB probe needs a new
tick after opening the panel. A dash means the reading is unavailable.

On an otherwise cool device, tap the low power button to request mode 1.
The other button requests standard mode 0. These are the only writes. Each request
requires an explicit confirmation and uses the macOS administrator authorization dialog.
This tool has no network access paths, logging, login item, background helper, sleep
assertion or in-app credential field. Closing the panel stops polling. A mode request
overrides automatic policy for this boot, even after switching back to standard. A later
normal boot restores automatic control. The panel never changes the charger, refresh rate,
boot arguments, partitions or Data.

The mode indicators check the board policy and the governor. They cannot guarantee a
temperature change. The UI inhibits switching on high readings, missing pack data and
elevated thermal warnings. Without a fresh USB reading on external power, it blocks
returning to standard mode. This UI has no safety function. Stop use and charging if
the device is unusually hot. Never heat the device to test the panel.

Run `python3 scripts/check-sheng-power-host.py` for the portable parser tests.
