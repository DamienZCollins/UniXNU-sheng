# Sheng 8 GB desktop tools

These tools target the Xiaomi Pad 6S Pro on macOS 27.3 (26C5035r). Extract the
entire archive. Keep the directory structure. The ZIP contains reviewed source
and scripts. Desk and Power are separate signed app packages when built on a
Mac. Nothing installs or runs on extraction.

## First checks

Run these commands in the extracted directory, in a regular macOS Terminal
session. They do not join a network, request a password or contact a server.

```sh
bash scripts/maintenance-verify.sh
bash scripts/maintenance-wifi.sh
bash scripts/maintenance-sample.sh
```

Older kernels can report missing build or diagnostic fields. The sampler
takes about 30 seconds for WindowServer. A power cable can be connected
while the battery discharges. The temperature of the connector and the
temperature of the pack are independent readings.

To compare installed files, pass a trusted private build record to
`bash scripts/maintenance-verify.sh /path/to/boot-8gb.json`. Keep the record,
boot images, backup archives and installation data outside this directory.
The tool compares the active kernel tag and five installed files. File
matches do not prove that a particular service is running.

## Wi-Fi

Run `bash scripts/maintenance-wifi.sh --watch 60` locally, then use System
Settings to make a connection attempt during the observation window.
Changing networks can cut a remote session. The script never changes
network state. A plain invocation also reads the last 64 typed events on
newer kernels. Neither form prints network names, addresses, keys or portal
URLs. A history can include multiple networks.

| Reading | Interpretation |
| --- | --- |
| `profile=0/1/2` | Open, personal or optional enterprise profile |
| `sta=3` | An attempt is pending. The first scan and authentication share this state |
| `sta=5` | Associated, waiting for the controlled port |
| `sta=6` and `result=0` in the history | The station reports authorization |
| `delivery` with nonzero errno | Delivery of the association event failed |
| DHCP 1, 2, 3, 5 or 6 | Discover, offer, request, ACK or NAK |
| `option_bits` | Bits 0, 1 and 2 mean router, DNS and captive portal options are present |
| `dropped` or `gap` | Incomplete observation. A missing event cannot establish failure |

The network can still require a login in a web browser after authorization
and address configuration. Sign in only through the network operator's
normal page. These tools do not submit credentials.

An open network with a web sign-in uses profile 0. Leave the optional
enterprise switch off for this test. Profile 2 requires an explicitly
selected WPA2 enterprise service and a separate `wifi-eap=1` trial. It
uses the system authentication client. No credentials, certificate
exceptions or enterprise configuration ship with the tools. A completed
association alone does not establish enterprise authorization.

## Optional tools

- [Desk](sheng-desk/README.md) controls display rotation and ambient warmth for
  the session. Its menu opens [Power](sheng-power/README.md) and the
  [system keyboard](sheng-osk/README.md).
- [Display](sheng-rotation/README.md) also has a standalone source version.
  Avoid running its automatic mode and the same control in Desk together.
- [Focus Pen](sheng-pen/README.md) covers the optional M80p boot and passive
  HID and Bluetooth observations in Desk.
- [Apple services](sheng-apple/README.md) covers local storage, processes,
  connectivity and sign-in. The default check runs offline.
- [Audio](sheng-audio/README.md) explains microphone permissions, mute and
  the optional noise gate. The settings launcher only opens system pages.
- [Sleep](sheng-sleep/README.md) compares two local snapshots of a single wait.
  Capturing a snapshot never starts sleep or schedules a wake.
- [Rear light](sheng-torch/README.md) requires the matching driver. Start with
  `bash tools/sheng-torch/torch.sh status`. Reading status does not light it.
- [Linux and Docker](sheng-linux/README.md) includes a prerequisite check.
  Guest creation is an explicit action that requires network access, a
  separate disk and installed dependencies.
- [Video](sheng-video/README.md) describes optional encode acceptance. It
  generates patterns locally and never records the screen or camera.
- [Compute](sheng-compute/README.md) compares small offline workloads against CPU
  reference results. No weights are included.

The repository also contains the independent slot, backup and temporary
boot tools. They are excluded from this desktop ZIP. Desktop verification
does not write any boot partition or confirm slot success.
