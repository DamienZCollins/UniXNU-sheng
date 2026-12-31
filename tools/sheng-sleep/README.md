# Timed WFI trial on sheng

This local experiment targets the 8 GiB Xiaomi Pad 6S Pro, macOS 27.3
(26C5035r), with 16 KiB pages. The timer is **off by default**. No physical
result for this configuration is claimed. Save work, keep the power key
accessible and confirm a known recovery path before testing. A failed wake
can require a reset. Do not rely on the trial as an alarm.

## Enable and undo

Use the verified source bundle and the recovery tools under `tools/sheng-recovery`
in the device checkout. Select only `wake-after-120` in `trial.py`. Keep the
resulting temporary image private. Leave the normal image intact.

The trial adds `platform-sleep-wake-after=120 platform-sleep-psci=0` to the
existing macOS platform-sleep configuration. ArmCpu starts a **relative**
deadline at every CPU sleep wait, including another sleep after a dark wake.
The boot CPU waits in WFI and retains the watchdog callback. Secondary CPUs
still use CPU_OFF. No RTC alarm, calendar event or persistent PM setting is
created. A timer wake may leave the display dark. A key or lid event can
wake earlier and also takes priority when pending at the deadline.

Boot the unchanged normal image to undo the trial. On this kernel,
`sysctl -n kern.unixnu_sleep_diag` should then report `wake_after_s=0`.
The timed image cannot re-enable deep PSCI through the runtime control.

## Capture one trial

Run the commands from the checkout or extracted tools root in a local
Terminal. The scripts need no privileges. They never initiate sleep, wake
or a power change. Use new filenames for each run. Keep snapshots private
because they include a boot-session UUID and build revision.

1. Disconnect power and external peripherals for a battery comparison.
   Keep radio settings, power mode, room temperature and workload steady.
   First take an awake control. Leave the desktop idle for roughly the same
   wall time as the planned sleep observation, with no system sleep.

   ```sh
   bash tools/sheng-sleep/capture.sh > awake-start.txt
   # After the awake interval
   bash tools/sheng-sleep/capture.sh > awake-end.txt
   ```

2. With the lid open, run the first command below. Stop if it fails. The
   script checks the active trial, driver registration, counter frequency
   and power-key probe. A ready probe alone cannot guarantee a hardware wake.
   Select Sleep once from the Apple menu. Avoid input until after the
   deadline. Record any intervention, including a power-key press to return
   from a dark wake. After the system returns and the battery refreshes,
   capture the second sample.

   ```sh
   bash tools/sheng-sleep/capture.sh > before.txt
   # After the manual sleep and wake
   bash tools/sheng-sleep/capture.sh > after.txt
   ```

3. Compare offline on a computer with Python 3. Omit `--awake` for a
   sleep-only run. An inconclusive sleep returns status 2.

   ```sh
   python3 tools/sheng-sleep/compare.py before.txt after.txt --awake awake-start.txt awake-end.txt
   ```

   Record display and touch response, storage reads, Wi-Fi, Bluetooth,
   speakers and graphics activity after wake. Repeat under the same
   conditions and report early wakes and resets alongside completed runs.

## Read the result

- `wait_ms` covers one ArmCpu wait, including setup, interrupt handling and
  restore. It uses `asleep_ticks` and the reported CNTFRQ rate. It cannot
  identify physical CX collapse, DRAM self-refresh or the proportion of
  time the CPU actually spent in WFI. `overrun_ms` reports the amount beyond
  the deadline, with millisecond truncation.
- A clean trial requires one new PM sleep and resume, one board preparation
  and one completed ArmCpu entry, phase 5, timer reason 2 and virtual timer
  PPI 27. The tool checks the board tick count (11 callbacks at the current
  10-second interval). The deadline wins over the final tick. A callback
  count does not confirm that the hypervisor accepted watchdog pings.
  A cancellation, unarmed exit, interrupt storm, CPU_OFF failure, deep
  attempt, reset, ambiguous counter change or stale duration fails the check.
  The diagnostic row retains the last ArmCpu result across PM reversals.
  Always compare two snapshots.
- `drop_percentage_points` is the observed change in combined remaining
  charge divided by combined full charge. Both gauge pairs must be valid,
  with stable full counts, fresh cycles and no external power at either
  sample. Intermediate cable changes remain unobservable. A zero change can
  reflect gauge resolution. Missing or inconsistent samples leave this
  value unavailable. Match observation lengths when comparing charge loss.
- Only when independent meter readings cover the same two complete windows,
  append `--meter-mwh SLEEP_MWH AWAKE_MWH` using the measured energy totals,
  in that order. `meter_window_mw` is the average at the measurement point
  over each wall-clock window, including entry and resume. Adapter input can
  include charging losses. Battery percentages and instantaneous current
  readings are never converted to watts.

## Host verification

```sh
python3 scripts/check-sheng-sleep-host.py --armcpu ../UniXNU/drivers/ArmCpu --arm64e-syntax
python3 ../UniXNU/drivers/ArmCpu/tools/check-sleep-host.py
```

The optional `--armcpu` path selects the actual driver checkout for timer and
ABI tests. The optional syntax check requires Clang with an arm64e target.
The board test uses mocked IOKit callbacks and synthetic counters.
It passes the production diagnostic rows into the offline comparison.
