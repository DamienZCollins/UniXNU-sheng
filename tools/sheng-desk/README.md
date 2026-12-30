# Sheng Desk

This optional macOS utility runs in a signed-in desktop session. It has no installer, background agent, login item, virtual HID device, remote commands, network requests, or input monitoring. It asks the system to show its enabled keyboard palette. If the palette is unavailable, it opens the Accessibility keyboard settings. The separate settings button is available even when a palette request succeeds but no window appears.

The Wi-Fi and key service views show selected numeric fields from the first line of the read-only board diagnostics. The Wi-Fi number represents the driver's cache. A key service state cannot establish account readiness. The app never signs into an account. The optional idle sleep assertions expire after 20 minutes or on exit. They do not override manual sleep.

Build on a Mac with Xcode using `bash tools/sheng-desk/build.sh "$PWD/build/sheng-desk"`. The script checks both CPU slices, applies an ad hoc signature, verifies it and runs the parser test. A downloaded ad hoc build is not notarized by Apple. The OS may require approval to open it. Use the normal system keyboard settings if the app is unavailable. Remove it by quitting and deleting the app.
