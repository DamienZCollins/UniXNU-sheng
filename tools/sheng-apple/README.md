# Apple service checks on the 8 GiB maintenance installation

The local check reads only the current system build, IPv4 route presence,
AWDL interface presence, a fixed list of process names and launch overrides,
two bounded key-service summaries and the storage backend. Run it on the
tablet in a signed-in desktop session.

```sh
bash tools/sheng-apple/services.sh
```

No account database, process arguments, keychain, identity file, credentials,
tokens, messages, serial numbers, addresses or key material are read by the
script. The check does not log in, authorize a device, restart services or
write settings. An on-demand process may be idle or absent. The presence of a
process does not establish service functionality. The system and current
GUI launch domains are checked separately. Only disabled entries for
known labels are shown. A missing override cannot prove a job is enabled.
The inherited board boot policy replaces the system launch override file on
startup. The default maintenance profile does not request the lite job list.
Verify any administrator overrides independently after an approved boot.

## What to check first

1. Check the running build with `scripts/maintenance-verify.sh`. The original
   boot used a different key-service configuration. A repacked boot still
   uses the original kernel. An absent diagnostic on that image is expected.
2. Establish a working network. A captive portal may block Apple services
   until the normal network login is complete. Check the system date and
   [Apple service status](https://www.apple.com/support/systemstatus/).
3. Review the local store and service startup stages. Record only the
   categorical results. Preserve the original installation and account.
   A load error or mixed identity sources warrants investigation before any
   account changes. Do not reset the keychain or regenerate an identity.
4. If a direct network check is appropriate, run the following option. It
   makes four HTTPS HEAD requests with normal certificate checks. It
   submits no account data and does not follow redirects. The target hosts
   see the client network address. No access to private account endpoints
   or account-specific paths is required.

```sh
bash tools/sheng-apple/services.sh --network
```

The four destinations are `captive.apple.com`, `idmsa.apple.com`,
`probe.icloud.com` and `itunes.apple.com` from
[Apple's enterprise network list](https://support.apple.com/zh-cn/101555).
DNS, connection, timeout and TLS errors are distinct. A response, even a
redirect or HTTP error, establishes only a TLS exchange. An HTTP Date header
can be cached. A five-minute difference is a local troubleshooting hint,
not Apple's authentication policy. No push connection is attempted.
Check the [APNs network requirements](https://support.apple.com/zh-cn/102266)
separately. A successful HTTPS test cannot establish notification delivery.
When macOS or the environment specifies a proxy, proxy status is unknown,
or TLS settings are overridden, the script skips the network step. Keep
managed proxy and trust settings intact.

## Reading local status

| Observation | Meaning |
| --- | --- |
| `aks_diag enabled=1 stage=3` | The board's service reached its start checkpoint. The reported lock state and per-user policy do not describe an Apple Account. |
| `policy=1` | The existing maintenance profile requests software keybag support. The original image can differ. |
| `data=0/1/2` | Data not ready, ready or the file backend is absent. |
| `data_overlay=resumed` | RamBlock reports the prior writable overlay. A pending write cache and service startup still require independent confirmation. |
| `data_overlay=fresh` | A new overlay was created. This is unexpected on a maintenance boot. |
| `off`, `blank`, `refused`, `read-only` or `not-adopted` | Changes may not survive restart. A successful Data mount and a Data-backed identity alone do not prove persistence. |
| `degraded` or `fault=1` | The store reported an I/O failure. Preserve data. Avoid sign-in changes and unnecessary restarts. |
| `load=0/1` | Waiting for a normal client open, or a load in progress. Reading status never initiates loading. |
| `load=2/5` | Storage read failed or the component declined the loaded data. Preserve the installation for review. |
| `load=3/4` | Local loader accepted the file, or there was no file and the empty input was accepted. Neither indicates a sign-in. |
| `load=6` | No supported loader is linked. |
| `sources` | Cumulative flags for a Data-backed identity (1), the existing device path (2), or a failed request (4). Zero means unobserved. The device path can be normal on older installations. Multiple sources do not identify which service used each. |

The probe uses the existing AKS options and read-only Data identity policy.
Its cache publishes a complete result to concurrent readers. The diagnostics
record no identity bytes. They never change a load decision or unlock state.

## Independent acceptance checks

Use the owner's existing session and normal Apple UI. Stop at prompts for
account credentials or changes in trust. Store results as pass, fail or
untested. Keep identifiers and content private.

| Capability | Minimal evidence | Limits |
| --- | --- | --- |
| Apple Account | System Settings loads the existing account and reports no outstanding action. Check persistence separately after a future approved reboot. | A visible name can be cached. [Apple account help](https://support.apple.com/zh-cn/118446). |
| Passwords and Keychain | The owner can unlock Passwords using normal local authentication. Check sync independently with the owner's other device. | Local unlock and iCloud sync are distinct. Never export credentials. |
| iCloud Drive, Photos, Calendar, Notes, Contacts | Check a known non-sensitive item in each enabled service and its appearance on another signed-in device. | Each service has a separate enablement and storage state. Do not toggle any of them for diagnosis. |
| App Store and media | Load a listing, verify existing purchase access separately, then test a previously authorized item in the normal app. | Store browsing, entitlement and playback are separate. [Apple store guidance](https://support.apple.com/zh-cn/108093). |
| Push notifications and Find My | Observe an expected notification and check the existing device entry's freshness in the owner's UI. | Avoid tracking, lock, erase, alarm or activation-state changes. |
| FaceTime and iMessage | Check activation in each app without sending a message or making a call. | Account login does not establish either service. [Apple's activation steps](https://support.apple.com/zh-cn/108791). |
| AirDrop, Handoff and Universal Clipboard | Check discovery in both directions. Use an owner-controlled test item and verify receipt and continuation separately. | AWDL enumeration alone is insufficient. See [Continuity requirements](https://support.apple.com/zh-cn/108046). |
| Touch ID | Check an existing enrollment, a permitted local unlock and the normal password fallback. | Firmware presence cannot establish enrollment or authentication. |

No real account, network endpoint, activation, protected media or physical
biometric test was performed during host verification. This branch does not
claim Apple's security hardware, Advanced Data Protection, FileVault or
guaranteed compatibility with Apple's services on this hardware.
