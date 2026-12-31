# Built-in audio on sheng

This change targets macOS 27.3 (26C5035r) with the matching sheng kernel
and `ShengAudio.driver`. The macOS board configuration stays at `audio=4`
and uses 2 ms periods at 48 kHz. No helper, login item, or microphone
permission is needed to change these controls.

## Sound and recording

The existing **Speaker** keeps its UID `ShengAudioDevice`, volume curve,
mute control and stock DSP route. **Microphone** has a separate UID
`ShengAudioMicrophone`. Apps that saved the original duplex device as
their input may need the new input selected once.

Boot configures WCD938x, the analog front end, clocks and idle graphs.
The TX decimator remains digitally muted. Boot and speaker playback issue
no capture reads. The previous macOS 200-period boot capture test is
removed. This is a digital mute. It does not power off the analog circuit.

Only an input client can request the microphone through CoreAudio. Use
an app you trust and grant it microphone access through macOS. Muting
the input or deactivating the input stream stops its capture request.
The last input client releases that direction independently of playback.
The HAL discards stale and out-of-session data. The kernel retires pending
buffers and clears the host capture ring on stop. If either mute or stop
fails, the HAL retains cleanup state and retries the outstanding work.
A failed hardware transition cannot be treated as a confirmed mute.
A confirmed speaker fault blocks automatic replay for the amplifier group.

The input source selector offers two choices in CoreAudio. Check the
**Microphone** input in Audio MIDI Setup for the source menu.

| Source | Processing |
| --- | --- |
| Microphone | Default. Original AMIC3 samples and existing software volume. |
| Microphone (Quiet Gate) | Reduces quiet intervals by up to 12 dB. A peak near −48 dBFS opens the gate in 5 ms. It holds for 120 ms and closes over 100 ms. |

The gate can soften quiet speech. Choose **Microphone** to bypass it.
The hardware graph supplies one mono AMIC3 channel. Rotation cannot
steer this channel. There is no array beamforming or echo cancellation
in the gate. Supported apps can offer Apple's own
[Mic Modes](https://support.apple.com/en-euro/guide/mac-help/mchle82b42f0/27/mac/27).

## Optional voice features

From this directory, run the command for the settings you want to review.
The script only opens a named System Settings pane. It does not start
recording, grant permissions, toggle preferences or install a service.
Running it without arguments displays help. Add `--dry-run` before the
pane name to print the link without opening anything. If macOS ignores
a [settings link](https://github.com/ssbozy/macos-settings-urls), follow
the menu path below.

| Command | System Settings | How to stop |
| --- | --- | --- |
| `sh settings.sh voice-control` | Accessibility → Voice Control | Turn off Voice Control in this pane. |
| `sh settings.sh siri` | Siri | Turn off voice activation, or turn off Siri entirely. |
| `sh settings.sh privacy` | Privacy & Security → Microphone | Revoke access for the selected app. |
| `sh settings.sh speech-privacy` | Privacy & Security → Speech Recognition | Revoke recognition access for that app. |

**Manual activation.** If Siri is available and you want to use it, follow
the system setup. Leave voice activation and access while locked disabled.
Use the [Siri keyboard shortcut or menu bar icon](https://support.apple.com/en-euro/guide/mac-help/mchlb66b4ad6/mac)
for each request. Availability of [voice activation](https://support.apple.com/en-bh/guide/mac-help/mchl31570551/mac)
depends on device, language and region.

**Hands-free commands while awake.** Only turn on
[Voice Control](https://support.apple.com/en-gb/guide/mac-help/mchl63d14732/27/mac/27)
if you want the system to keep listening. It can download language files
on first use. Choose **Microphone** in the
[Voice Control microphone menu](https://support.apple.com/en-gb/guide/mac-help/mchl9899c8a5/27/mac/27)
to keep commands on AMIC3. Check the menu bar for listening status.
The [pause command](https://support.apple.com/en-ie/guide/mac-help/mh40719/27/mac/27)
pauses command processing. To end microphone use, switch the feature off
and close other recording clients. Review the
[microphone indicator and app permissions](https://support.apple.com/en-gw/guide/mac-help/mchla1b1e1fe/mac).
Approve only the app and function you requested. A microphone permission
and speech recognition permission are separate decisions.

**Limits on sheng.** The [OnePlus AOP plugin](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/userland/aop-audio-plugin/ErhaiAOPAudioPlugin.m)
uses an SM8750 input tap, a rolling audio buffer and a private speech
analyzer. This port has no such background tap or wake-word service.
Sleep stops capture. Neither speech activation during sleep nor system
voice recognition has been verified on sheng. Apple limits
[Vocal Shortcuts](https://support.apple.com/en-mt/guide/mac-help/mchlf4548bb6/27/mac/27)
to Apple silicon Macs. Do not assume support on SM8550.

## Speaker orientation and fault response

The built-in stereo writer follows the display angle reported by the
[rotation controls](../sheng-rotation/README.md). In native landscape
the mix is unchanged. Inverted landscape swaps left and right. At 90°
and 270° each channel receives the average of left and right. Opposite
phase content can cancel in portrait. The two program channels cannot
address individual corners. A full reversal crossfades over 20 ms.
The rotation path bypasses the test tone and silent DSP priming.
Bluetooth and USB audio use their existing devices.

The stock DAP, HALO firmware, coefficients, amplifier gain and hardware
fault masks stay unchanged. A successful EINT1 read that reports an
existing hard fault prevents automatic amplifier reset and re-enable for
that boot. A transport error alone retains bounded recovery. The fallback
route also stops if its existing status check observes a hard fault.
These changes do not provide new speaker calibration.

## Verification

Run from the device repository.

```sh
python3 scripts/check-audio-enhancement-host.py
python3 scripts/check-audio-lifecycle-host.py
python3 scripts/check-audio-mic-host.py
python3 scripts/check-audio-stock-host.py
```

Linux runs the HAL callbacks with simulated IOKit, CoreAudio and
CoreFoundation peers. Darwin additionally exercises native property
types. These tests do not open a physical audio device.

On hardware, check that speaker-only playback leaves microphone capture
idle. With an explicitly authorized recording, verify simultaneous playback,
input mute and unmute, a quick restart, sleep and wake, and both source
choices. In the macOS capture diagnostics, stage 5 indicates configured
graphs, 6 indicates a requested stream and 7 records returned samples.
Use the running flag to check current activity. Verify stereo placement
and transitions with a quiet channel-identification signal at each angle.
Speaker placement, perceived sound, source-menu visibility and recording
continuity still need hardware validation.

## DisplayPort audio

The new receiver capability fields and optional `dp-audio-check=1` query
are diagnostic only. `kern.unixnu_dp_status` distinguishes advertised
48 kHz stereo sample sizes from the separate `dp-audio boot-amdb` result.
`present` means the DSP reported a matching module. `absent`, `failed`,
`invalid`, `skipped` and `unqueried` are separate outcomes. The check
opens no graph and does not add a CoreAudio output. See
`reports/sheng-8gb-maintenance-validation.md` in the source checkout for
remaining dependencies.
