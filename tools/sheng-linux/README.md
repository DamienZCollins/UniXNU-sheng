# ARM64 Linux and rootless Docker on sheng

The optional launcher runs a headless Linux guest in the macOS user session.
It defaults to **QEMU TCG software emulation**. Expect slower startup and higher
CPU load than hardware virtualization. Each guest has two virtual CPUs,
2 GiB of RAM and a 16 GiB virtual disk. The launcher starts only one of its
two profiles at a time. These limits leave room for macOS on the 8 GiB model.
Guest overhead and disk caches also use memory.

## Requirements

Use a native arm64 shell and trusted installations of
[Lima](https://lima-vm.io/docs/installation/) 2.3.2 or later and
[QEMU](https://www.qemu.org/download/#macos) 8.2.1 or later with
`qemu-system-aarch64`, `qemu-img`, TCG and the AArch64 UEFI firmware.
Homebrew packages are `lima` and `qemu`. A host Docker CLI is optional.
No guest, packages or login items are installed by the help or doctor command.

From the repository root, check prerequisites, start Ubuntu 24.04 and enter
the guest. Type `exit` to return to macOS before stopping it.

```sh
bash tools/sheng-linux/sheng-linux.sh doctor
bash tools/sheng-linux/sheng-linux.sh start linux
bash tools/sheng-linux/sheng-linux.sh shell linux
bash tools/sheng-linux/sheng-linux.sh stop linux
```

## Choosing a backend

The final argument of `doctor` or `start PROFILE` selects the backend for
that invocation. Omit it for `tcg`. On the current sheng port, expect TCG.
An eligible native arm64 macOS host can run QEMU with Apple's Hypervisor
framework (HVF). Check the choice without creating an instance first.

```sh
bash tools/sheng-linux/sheng-linux.sh doctor auto
bash tools/sheng-linux/sheng-linux.sh start linux auto
bash tools/sheng-linux/sheng-linux.sh status
bash tools/sheng-linux/sheng-linux.sh stop linux
```

| Backend | Behavior |
| --- | --- |
| `tcg` | Require software emulation and the `max` CPU. |
| `auto` | Prefer HVF when all checks pass. Otherwise print the reason and select TCG if Lima can use it. |
| `hvf` | Require HVF. A failed prerequisite stops the command before guest creation. |

The HVF checks use [Apple's documented requirements](https://developer.apple.com/documentation/hypervisor),
the installed QEMU accelerator list and a read-only signature check. The
launcher requires `kern.hv_support=1`, QEMU advertising `hvf`, a valid code
signature and a Boolean true `com.apple.security.hypervisor` entitlement.
It reads the entitlement with `codesign` and `xmllint`. No command grants
entitlements or re-signs QEMU. Creation and startup keep standard output
off the terminal to disable [Lima's interactive signing prompt](https://github.com/lima-vm/lima/blob/v2.3.2/pkg/driver/qemu/entitlementutil/entitlementutil.go).

[Lima's native accelerator choice](https://github.com/lima-vm/lima/blob/v2.3.2/pkg/driver/qemu/qemu.go#L1227-L1245)
uses the host sysctl. With HVF selected, Lima supplies the machine and CPU.
For TCG on a host reporting HVF the launcher supplies `-machine virt,accel=tcg -cpu max`
through `QEMU_SYSTEM_AARCH64`. This override depends on Lima's argument
handling. [Lima 2.3.2 checks its native accelerator first](https://github.com/lima-vm/lima/blob/v2.3.2/pkg/driver/qemu/qemu.go#L546-L550),
so a host advertising HVF also needs a QEMU build with HVF for that override.

Only preflight can switch `auto` to software. The launcher never retries
an unsuccessful boot with a different backend. Stop a running guest before
changing accelerators. `status` reports the live machine argument or
`unverified`. A successful `doctor` checks prerequisites only.

## Docker

The first explicit start downloads the selected Lima template's guest image
and may download guest packages. Allow extra time on TCG. The Docker profile
uses Lima's [rootless Docker template](https://github.com/lima-vm/lima/blob/v2.3.2/templates/docker.yaml).
It downloads and runs Docker's installation script as root **inside the guest**,
then disables the system Docker daemon and configures the guest user's
[rootless daemon](https://docs.docker.com/engine/security/rootless/).
Review the installed template and its network requirements before first use.

```sh
bash tools/sheng-linux/sheng-linux.sh start docker
bash tools/sheng-linux/sheng-linux.sh docker info
bash tools/sheng-linux/sheng-linux.sh docker run --rm --platform linux/arm64 hello-world
bash tools/sheng-linux/sheng-linux.sh shell docker
```

The example container is downloaded if absent. Docker commands run inside
the guest. Its working directory and files are separate from macOS. For an
existing host CLI, use the forwarded Unix socket on a single command.

```sh
socket=$(bash tools/sheng-linux/sheng-linux.sh endpoint) && docker --host="$socket" info
bash tools/sheng-linux/sheng-linux.sh stop docker
bash tools/sheng-linux/sheng-linux.sh status
```

## Isolation and recovery

Lima state is under `~/.sheng-linux`. The launcher leaves the normal
`~/.lima` directory, host Docker context and physical disks alone.
It rejects host filesystem mounts, additional disks, physical block devices,
SSH agent or X11 forwarding, host public-key import, Lima-managed containerd
and proxy environment propagation.
Lima still sets up its own SSH key, user-mode networking, local port and
socket forwarding. Keep the Docker socket private. There is no host root
daemon, launch agent, graphics, GPU or nested virtualization.

The launcher checks the selected configuration, live QEMU driver arguments,
guest architecture and Docker rootless status. A failed check requests a
normal stop only for an instance started by that invocation. An already
running instance is left alone. A timeout can leave partial provisioning.
Check `status` and the guest's cloud-init logs before retrying. After an
interrupted start, remove the empty `~/.sheng-linux/.starting` lock directory
only after verifying that no launcher is still starting a guest.

`stop` leaves files and Docker volumes on the virtual disk. To retire a guest,
back up its data, stop it and use Lima's delete command with
`LIMA_HOME="$HOME/.sheng-linux"` and the specific profile name. Deletion
destroys that guest's virtual disk. The launcher has no delete operation.

## SM8550 firmware evidence

The sheng firmware [uses the bootloader's FDT to determine available memory](https://github.com/UniXNU/uefi-sheng/blob/f8cd5789f33614fabee0901fbb512b050efbaa58/Platforms/Xiaomi/shengPkg/PORTING.md).
The [pinned DarwinBoot](https://github.com/UniXNU/DarwinBoot/blob/e27fa7b0708023282b7bc9850e2b913efe96b51c/DarwinBootPkg/Driver/DarwinBoot.c#L1032-L1037)
requires EL1. It locates the firmware FDT through a handoff block for
loader inputs and memory reservations. XNU receives the separate Apple
device tree (ADT). This loader has no Gunyah resource manager (RM) queue
handoff. The firmware watchdog gives no evidence of guest creation rights.

The [OnePlus implementation](https://github.com/yzddmr6/onepluspad-2pro-macos/tree/f54fbf6c57a8a744725562eb211d82712d6c9869/userland/virt)
uses an SM8750 driver, a Rust adapter, modified libkrun and guest firmware.
An SM8550 implementation would need board-specific authorization from
[Gunyah RM](https://github.com/quic/gunyah-resource-manager), IRQ ownership,
16 KiB host page accounting, guest memory sharing and reclamation, a
vCPU service and compatible userspace. None is provided here.
[KVM](https://www.kernel.org/doc/html/latest/virt/kvm/api.html) uses a
Linux host kernel and `/dev/kvm`. The [arm64 kernel checks EL2 availability](https://github.com/torvalds/linux/blob/master/arch/arm64/include/asm/virt.h#L98-L108).
Installing a Linux guest does not provide KVM to macOS.

### Read-only queue inspection

`sheng_rm.py` checks optional evidence separately from the launcher.
Use Python 3.11 or later. For an offline FDT use a trusted UniXNU checkout
matching `configs/companion-pins.toml` for its tree reader. Supply an existing
single sheng FDT saved **after** ABL's edits. A build-time hardware tree
cannot establish what the firmware published. An ADT sidecar shows the
packaging state. Only the live IODeviceTree shows what macOS received.

```sh
python3 tools/sheng-linux/sheng_rm.py --live
python3 tools/sheng-linux/sheng_rm.py --adt /path/to/kernel.macho.adt
python3 tools/sheng-linux/sheng_rm.py --core ../UniXNU --fdt /path/to/sheng-abl-live.dtb
```

Combine `--fdt` with `--live` or `--adt` only for inputs from the same boot.
The tool checks the exact sheng and SM8550 compatible strings. For this
macOS profile it accepts the additional `K114cAP` prefix in the ADT.
It recognizes the generic and Qualcomm duplex RM bindings directly below
`/hypervisor`. The two [TX and RX capabilities](https://github.com/quic/gunyah-resource-manager/blob/develop/src/vm_creation/dto_construct.c)
are opaque 64-bit values. They carry no MMIO size. The firmware GIC binding
can have [three or four interrupt cells](https://github.com/torvalds/linux/blob/master/Documentation/devicetree/bindings/interrupt-controller/arm%2Cgic-v3.yaml).
The inspector accepts distinct rising-edge SPIs with zero affinity.
It compares their normalized values with the 40-byte big-endian
`/chosen/gunyah-resource-manager` layout used by the reference loader.

Exit code 0 means the checked descriptors are well formed and agree if
paired. Code 1 indicates missing metadata. Code 2 indicates invalid,
foreign, mismatched or unreadable input. The inspector keeps capability
IDs private, makes no hypercalls and opens no VM service. A match cannot
establish VM permissions or enable an accelerator.

## Host checks

```sh
python3 scripts/check-sheng-linux-host.py
python3 scripts/check-sheng-rm-host.py --core ../UniXNU
```

These simulations use temporary files, command doubles and synthetic
device trees. They start no VM. Actual QEMU JIT support, firmware discovery,
network provisioning, boot time, rootless Docker and memory pressure still
require tablet tests. HVF also needs a test on a supported host.
