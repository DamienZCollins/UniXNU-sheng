# sheng internal display controls

These optional tools target the 26C5035r sheng kernel with the matching ALS
and display changes. Run them in an unlocked macOS user session. They neither
change boot arguments nor install a system service.

From this directory, `sh manage.sh build` compiles a local arm64 executable
under `~/Library/Application Support/Sheng/Rotation` using Xcode tools.
It signs the executable ad hoc. The target's normal code-signing and private
framework policy still applies. No installation runs during an image build.

| Command | Effect |
| --- | --- |
| `sh manage.sh probe` | Read panel, keyboard and service availability. Does not request an orientation stream or change the display. |
| `sh manage.sh panel-info` | Print the active built-in driver's dimensions and CoreGraphics vendor and product IDs as JSON. |
| `sh manage.sh override DIR` | Generate a display override and report in an empty directory, after checking the running identity. Requires Python 3 and the checkout's `scripts/build-display-override.py`. No files are installed. |
| `sh manage.sh observe` | Print the sensor angle, displayed angle, typing-cover state and latch count until interrupted. A sensor value of -1 means no current stable orientation. |
| `sh manage.sh set 90` | Request one angle. Accepts 0, 90, 180 or 270 degrees. |
| `sh manage.sh reset` | Request native landscape. |
| `sh manage.sh enable` | Create the user's Aqua LaunchAgent and start automatic rotation. |
| `sh manage.sh stop` / `start` | Stop or resume the installed job for the current login session. |
| `sh manage.sh disable` | Stop the agent and remove its LaunchAgent file. The current display angle remains in effect. |
| `sh manage.sh ambient` | Run front color-temperature adjustment in the foreground. Interrupt to stop. |
| `sh manage.sh enable-ambient` / `disable-ambient` | Enable or remove a separate per-user automatic color-temperature agent. |
| `sh manage.sh warm 25` | Disable automatic color control and request warmth from 0 to 100 on the internal panel. Zero restores the captured calibration. |
| `sh manage.sh uninstall` | Stop the agent and remove only its plist and executable. Run `warm 0` and `reset` after `stop` and before uninstalling if needed. |

Stop the installed job before running the one-shot or observation commands.
The keyboard cover holds native landscape when enabled for typing. Folding it
back releases this hold after 1.5 seconds. Missing metadata on a published
cover suspends automatic changes. The agent avoids sleeping, inactive, mirrored
and external displays. Manual changes hold until the sensor orientation changes.

The default touch path relies on WindowServer's paired digitizer rotation.
Only if four-corner testing shows the OS leaves input in physical coordinates,
use `sh manage.sh enable-compensation`. Use `enable` to restore the default.
The sensor and optional input compensation lease expires in four seconds.
The Desk child exits with a specific notice if communication fails for a
full lease on an active internal panel or a stable requested angle never
appears. A locked, sleeping, mirrored or inactive display suspends that
decision. The stand-alone observer continues to wait.
Turning the screen off drops the acceleration stream, preserving ALS.

Automatic warmth uses QSH `cct_front` and the existing ambient-light
service. The experimental policy needs valid samples between 5 and 40,000
lux, smooths changes below daylight and caps warmth at 65. Invalid or
expired readings revert to the last manual setting on the next frame.
This encoded-RGB correction leaves Apple brightness control in place.
It does not implement the native True Tone or Night Shift settings.

The optional internal override recognizes the pinned UNX EDID (0x55d8,
product 1) or the 0x610/0x8550 pair only when reported by the running
3048-by-2032 internal display. It stages five 2x choices. Keep the generated
directory separate from system paths. Removing that directory discards the
staged files. External displays are excluded.

Rotation uses the private SkyLight setter found on 26C5035r. The agent checks
CoreGraphics readback and a new internal DPU latch. A timeout triggers one
attempt to restore the prior mode. A latch cannot prove a visible image.
For a rejected, unconfirmed or visibly incorrect change, stop the agent and
use `reset`. Error 1 means unavailable, 2 refused, 3 restored, 4 unconfirmed
and 5 a competing manual angle. The agent stops after an unconfirmed rollback.

The default compositor keeps four layers. The existing `dpu-layers=1` option
selects full-frame GPU composition and 1:1 scaling on a separately configured
boot. The default physical rate remains 120 Hz. A separate experimental
`panel-auto=1` boot with `vsync=120`, hardware vblank and the paired GOP
frontend can lower an idle panel to 60 Hz after five seconds. Do not combine
it with `panel-hz`. In that profile, root can write `kern.unixnu_panel_hz`
with 0 for automatic or 60/120 for manual control. Reads return the confirmed
rate. The old `panel-hz=60` or `panel-hz=120` path still requires `vsync=60`.

For a 4K60 external sink, the separate `dp-hidpi=1` boot option allows
VIG2/3 scaling of a 5120-by-2880 source for 2560-by-1440 logical points.
The internal display and an external scaler cannot own those pipes at once.
On a failed external mode change the driver attempts the previous timing.
On an initial failure it can retry a lower-bandwidth advertised mode.
`dp-restore=0` selects the earlier startup behavior.

The display changes require hardware validation of all four touch corners,
pen strokes, typing/folded cover, display sleep and wake, DP hotplug, native
frame pacing and color uniformity across both halves. Host models cover the
decision logic and register writes. They cannot verify actual panel output,
the private API, the installed launch job or code-signing acceptance.
