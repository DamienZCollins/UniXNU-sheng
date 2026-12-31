# Open-network association on macOS 27.3

## Observed failure

The 8 GiB installation used a working protected phone hotspot. On an
open multi-AP network the system could scan and select a strong 5 GHz
candidate, but association timed out twice after about ten seconds per
attempt. The controlled attempt left the station pending at state 3.
The user interface reported -3905. A separate history entry reported
-3906. There was no evidence that the failing attempt reached an
authorized station or received an address. Returning to the protected
hotspot on the same channel restored the route and remote session.

This evidence comes from the previous installation. Its kernel lacked
the maintenance revision export. The installation history and archived
package identify the intended source. No identity, SSID, BSSID, network
address, credential, account or raw trace is needed to reproduce the
software defect.

## Reproduction and change

The component is [Ath12kWifi 247804b](https://github.com/UniXNU/Ath12kWifi/commit/247804bdb864f8ac7c7f3f105ed00954ebaae171)
with its locked wpa_supplicant 2.12. On a personal-to-open transition,
the previous WPA/RSN protocol can survive selection of the explicit NONE
profile. The old adapter then rejects a no-key request with EINVAL. The
pinned upstream function excerpts and station model reproduce this path.
The [board overlay](../scripts/sheng_wifi_join.py) clears that stale
protocol selection for explicit open profiles. The patched model reaches
the authorized state once. The match to the older tablet's symptom makes
this a credible cause. A new device run is still required.

- Keep the requested BSSID and only use eligible channel hints. A live
  record is checked before use. Hidden, stale and truncated results cannot
  turn a protected network into an open one.
- [WifiNet](../package/WifiNet.cpp) checks ownership while waiting for
  teardown and immediately before submission. Leave, power and sleep
  cancel a pending request. A late attempt cannot claim another session.
- [ShengEthernet](../package/ShengEthernet.cpp) checks actual request
  and descriptor sizes, wire completion, privilege and the observer
  session. SET buffers are cleared on failure or completion.
- The optional WPA2 enterprise adapter is for an explicit enterprise
  profile. It uses the normal platform authentication service. It is
  off by default and separate from a captive portal. It does not accept
  an arbitrary caller, credentials supplied by this project or substitute
  trust settings.
- The signed user-space program and its expected CDHash are bound through
  the build reports. Check installed artifacts before testing a new boot.
  A new kernel alone cannot demonstrate the correct helper is running.

## Host and device acceptance

Run the two adapter tests with the independently verified pinned archive.
They exercise selected upstream functions and simulated platform calls.
No access point is contacted.

```sh
python3 -B scripts/check-wifi-join-scan-host.py --supplicant-archive "$WPA_212"
python3 -B scripts/check-wifi-eap-host.py --supplicant-archive "$WPA_212"
python3 -B scripts/check-wifi-association.py
python3 -B scripts/check-wifi-control.py
python3 -B scripts/check-maintenance-wifi.py
```

On an approved new boot, use the [desktop verifier](../tools/README.md)
with a trusted build record first. Confirm the kernel, supplicant, launch
job and configuration. In a local terminal use
`bash scripts/maintenance-wifi.sh --watch 60` while joining the open network.
The rolling 64-event history is shared by all networks. Keep one observation
window per attempt. Test a clean open join, personal → open, open → personal,
wake, and a different AP advertising the same name.

| Stage | Evidence to seek |
| --- | --- |
| 3 | Request accepted and still pending. A scan alone is insufficient. |
| 5 | Associated, controlled port not yet authorized. |
| 6 and result 0 | The station reported authorization. |
| DHCP 5 and an assigned address | The system received an ACK. Check the route separately. |
| Portal and internet | Use the network's normal login page. Verify connectivity after completing the required login. |

A missed sample is inconclusive. The scripts never join a network, supply a
password or submit a portal form. Actual radio behavior, campus connectivity,
enterprise interoperation and AirDrop remain separate acceptance items.
