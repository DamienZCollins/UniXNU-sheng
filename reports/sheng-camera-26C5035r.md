# Camera checks for sheng on macOS 27.3

The 26C5035r board profile uses the built-in macOS UVC stack and its camera
permissions. It publishes one 1280 × 720 YUY2 mode at a nominal 30 fps for
each matching sensor with an attached frame interrupt. The two cameras share
one RAW10 DMA pool. Close one capture before opening the other.

| Boot option | Effect |
| --- | --- |
| Default | Camera probing enabled, no lens power votes or motor commands |
| `sheng-cam-af=1` | Trial contrast autofocus for the rear S5KJN1 only |
| `sheng-cam-af=0` or omitted | Disable the trial on the next boot |
| `cam=0` | Skip the board camera probe and UVC publication |

The front OV32D40 has no lens actuator in the sheng device tree. The rear
GT9764 uses CCI0 master 1 at address 0x0c. It shares L4B with the sensor and
uses a dedicated 2856 mV L7M supply. The trial requires a matching sensor,
valid power resources, new frames with usable contrast, and an initial DAC
readback of 512. There is no verified unique actuator ID. The trial searches
384–640 in physical increments of 16, waits at least 7 ms for each move
and scores settled frames. These bounds are uncalibrated. A motor failure
stops autofocus for the session. The video path can continue. Closing a
stream parks a responsive lens and withdraws only the L7M enable vote.

A frame is accepted only after a new completion and a stable DMA read.
A frame change during CPU access invalidates the sample and its focus score.
The staged camera code checks CCI initialization, read length and sensor
control errors. CSI faults enter stream recovery. The YUY2 conversion
filters both chroma channels separately and preserves the luma layout.

The camera probe, stream, USB sleep transition and rear torch share one
reservation. Failed idle or power-down verification blocks further use
until reboot. The green LED in automatic mode follows microphone or camera
activity. A boot probe alone does not light it. Closing capture resets the
sensors, gates MCLK2 and MCLK4, and clears the retained DMA pool.

## Verification

Run from the device checkout with Clang and its sanitizer runtimes installed.

```sh
python3 -B scripts/check-sheng-camera-host.py --arm64e-syntax
python3 -B scripts/check-led-host.py
```

The tests use synthetic data and fake I/O. They cover the selected source
hash, UVC request routing and cancellation, missing or duplicate frames,
sensor retries, DMA cleanup, lens readbacks, focus peaks, filtering of the
two chroma channels, and mutual exclusion. The optional arm64e syntax check
uses mock kernel headers. The production SDK, PAC bindings and physical
capture still require independent verification.

For a separately authorized device test, start with the default settings.
Use a permitted macOS camera client with a test chart. Check the privacy
indicator, front and rear capture, close and reopen each camera, then verify
sleep and wake. Repeat with only `sheng-cam-af=1` added. Check rear focus on
near and far detail, a featureless surface and low light. Verify that the
front camera never drives the actuator. Check color, latency and frame rate
on hardware before drawing image-quality conclusions.

Read `sysctl -n kern.unixnu_camera_diag` while the client is active. The
summary contains counts and states. It does not contain pixels or contrast
measurements. Stage 0 means UVC has not started, 2 means no eligible sensors,
and 11 means enumeration has completed. Check the port and device counts
separately. `frames` counts complete delivered pictures. Failed grabs emit
header-only UVC error payloads. Three consecutive misses close the stream,
and further requests can retry after 500 ms.

| Field | Meaning |
| --- | --- |
| `failed`, `lost`, `restart` | Failed starts, failed or stale grabs, stall-triggered closures |
| `short`, `parkerr` | Incomplete writes and unconfirmed idle transitions |
| `af=enabled/state` | 0 off, 1 waiting, 2 coarse search, 3 fine search, 4 held, 5 fault |

## Hardware references

The [sheng device tree](https://github.com/ianchb/sm8550-mainline/blob/42f3b40c702abbc37c3a04c95af008cd283aeaf3/arch/arm64/boot/dts/qcom/sm8550-xiaomi-sheng.dts#L762-L975)
specifies the two sensors, motor and supplies. The
[actuator driver](https://github.com/ianchb/sm8550-mainline/blob/42f3b40c702abbc37c3a04c95af008cd283aeaf3/drivers/media/i2c/dw9768.c)
documents the register protocol and GT9764 compatibility. The
[RPMh regulator driver](https://github.com/ianchb/sm8550-mainline/blob/42f3b40c702abbc37c3a04c95af008cd283aeaf3/drivers/regulator/qcom-rpmh-regulator.c#L1321-L1329)
identifies the PM8010 rail. The board build stages a hash-checked overlay
for [QcomCamera 8d4d131](https://github.com/UniXNU/QcomCamera/commit/8d4d13150ff062154538525111593afec412b330).
The submodule stays unchanged.
