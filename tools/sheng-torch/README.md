# Rear white torch

This optional macOS control uses the single rear white LED on Xiaomi Pad 6S Pro.
It defaults to off. A status read or an idle off request leaves the SPMI
arbiter unmapped. The front green microphone indicator, camera flash, flash
timer, PMIC temperature trips and hardware current clamp are untouched.

The [board DTS](https://github.com/ianchb/sm8550-mainline/blob/42f3b40c702abbc37c3a04c95af008cd283aeaf3/arch/arm64/boot/dts/qcom/sm8550-xiaomi-sheng.dts#L1393-L1405)
selects source 1 with a 400 mA LED rating. The
[PM8550 node](https://github.com/ianchb/sm8550-mainline/blob/42f3b40c702abbc37c3a04c95af008cd283aeaf3/arch/arm64/boot/dts/qcom/pm8550.dtsi#L35-L61)
places it at SID 1, peripheral 0xee00. The
[Qualcomm flash driver](https://github.com/ianchb/sm8550-mainline/blob/42f3b40c702abbc37c3a04c95af008cd283aeaf3/drivers/leds/flash/leds-qcom-flash.c)
numbers the first hardware channel zero. Sheng requests at most **25 mA**
in 5 mA torch steps and respects a lower existing clamp. There is no user
current, flash or timer setting.

## Manual control

Use only after a target build and hardware review. Check status first.

```sh
bash tools/sheng-torch/torch.sh status
bash tools/sheng-torch/torch.sh on
bash tools/sheng-torch/torch.sh off
```

The two writes require administrator authorization through macOS. Only
`0` and `1` are accepted. The on dialog defaults to Cancel. A second on
request cannot extend the original ten-second period. Avoid camera use
while testing. If the LED stays lit unexpectedly, request off and stop
testing. Keep the light away from eyes.

`kern.unixnu_torch_diag` reports the controller state, most recent reason,
target current and time remaining. State `0` means no outstanding request,
`1` means enabled with matching register readback, and `-1` means off could
not be confirmed. An idle controller does not claim to know whether another
client owns the lamp. Neither the target nor register readback measures
optical output or current.

| Reason | Interpretation |
| --- | --- |
| 0 | Explicit user control |
| 1 | Deadline reached or invalid clock |
| 2 | Sleep, power-off or restart |
| 3 | Missing, stale or elevated temperature or pressure |
| 4 | Arbiter, ownership or PMIC identity check failed |
| 5 | Module or channel already active |
| 6 | Fault, active flash timer or inconsistent live state |
| 7 | Register transaction or readback failure |

The controller requires a working timer and a priority sleep/wake notifier.
It checks the active light about every 100 ms. An error triggers shutdown
and a failed off blocks activation and schedules another off attempt while
awake. An outstanding light request keeps its sleep and camera reservations
until off is confirmed. A timed wake experiment blocks activation. The
controller never starts a light during sleep or relights it on resume.

**The deadline depends on kernel
scheduling and working SPMI communication.** The DTS's 300 ms timeout
applies to flash. A separate hardware cutoff for continuous torch mode has
not been established. A kernel freeze or persistent bus failure can prevent
software shutdown.

## Checks

`python3 scripts/check-sheng-torch-host.py` runs the production controller,
power and timer callbacks and sysctl handlers against simulated MMIO and
IOKit. Pass `--references DIR` with the three linked source files under
their original basenames to check the board and register definitions.
`python3 scripts/check-led-host.py` and `python3 scripts/check-power-policy-host.py`
cover the original front LED and power policy. Hardware identity, light,
current, cutoff timing and interaction with the camera remain unverified.
