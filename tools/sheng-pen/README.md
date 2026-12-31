# Xiaomi Focus Pen on sheng

The first target is the original Focus Pen (M80p) on macOS 27.3, 26C5035r.
These changes depend on the updated kernel, touch and Bluetooth components.
The historical 8 GiB image and RC1 cannot acquire this driver from a desktop
app. The standard boot still uses normal finger scanning. The separate
`focus-pen` trial selects `touch-pen=4`. After one approved build, prepare
this single-feature trial using the repository's recovery guide.

## First use and verification

1. Verify normal touch, sleep and wake on the baseline before changing modes.
   In an authorized temporary pen boot, open the Desk menu. Check the pen
   row and use **触控笔配对设置…** for the system Bluetooth settings. A pen
   requires a working BLE input service for pressure.
2. Check short taps, continuous slow strokes, fast diagonals, sharp turns,
   the four corners, light-to-firm pressure and independent tilt axes.
   Check these in a pressure-aware app. Then lift, return to finger input,
   fold the keyboard cover and try each display orientation separately.
3. Check removal from the dock, a quick reconnect, Bluetooth keyboard input
   and sleep during a stroke. Verify an actual pen-up and no phantom contact.
   Disconnect the pen and check finger operation without any active stroke.
4. Read only aggregate counters locally. Compare two samples on the same boot.

```sh
sysctl -n kern.unixnu_pen_diag
```

| Fields | Interpretation |
| --- | --- |
| `mode=0` or missing | The trial is inactive or the kernel lacks the report. |
| `mode=4 m=1` | Primary stylus collection and M80p controller mode requested. |
| `cmd` and `svc` | Controller mode result and HID service availability. A nonzero command result triggers bounded recovery. |
| `f1d`, `dec` | Capacitive pen frames and usable decoded positions. Check for increments while drawing. |
| `ble=0/1/2` | No attached BLE device, observed attachment, or no fresh observation in two seconds. |
| `r5` | Distinct pressure-report timestamps seen by the touch worker. A stationary pen may not change the count. |
| `ev`, `failed`, `palm` | Dispatched events, HID delivery failures and suppressed palm frames. Event count includes proximity and lift. |

The driver never polls HID from a diagnostic read. No coordinates, keys,
pressures, reports or dock addresses appear in this summary. The values are
cumulative and do not establish application delivery.

## Behavior and limits

- Finger input remains available after failed mode setup. The touch worker
  retries with a deadline. It drops invalid samples, releases a disconnected
  pen, and cannot keep using pressure after an explicit zero. A missing
  report can bridge less than 50 ms on an existing stroke.
- Short frame gaps are distinct from real finger takeover. The palm window
  lasts 250 ms from the last usable pen position. A contact keeps one
  coordinate transform until lift. Panel rotation and optional manual
  digitizer correction have separate roles.
- Hardware mode 4 provides separate stylus collection and child events.
  Failed split reports close the partial contact before accepting a new
  one. The default suppresses mid-air cursor movement and barrel clicks.
  Existing administrator settings `kern.unixnu_pen_hover_move` and
  `kern.unixnu_pen_barrel_btns` accept 0 or 1 for this boot.
- The PMIC dock poll is lower priority than battery work. Stale readings
  expire. It neither commands dock charging nor establishes a charging rate.
- The BLE adapter also recognizes a P81c report profile. That alone cannot
  establish compatibility with the tablet, its digitizer or another pen model.

## Evidence

The board work builds on [sheng #318](https://github.com/UniXNU/UniXNU-sheng/pull/318),
[ShengHidInput #12](https://github.com/UniXNU/ShengHidInput/pull/12)
and [ShengNovatekTouch #9](https://github.com/UniXNU/ShengNovatekTouch/pull/9).
The author's hardware results apply to their revision and device. The fork
adds bounded recovery, display coordination, BLE lifecycle handling, power
scheduling and input failure tests. Run `scripts/check-sheng-pen-host.py`,
`scripts/check-sheng-pen-service-host.py`, `scripts/check-bluetooth-coex-host.py`
and `scripts/check-battery-host.py` in the repository for host coverage.
This fork still needs a real M80p test with the new kernel.
