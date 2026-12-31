#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# macOS user session only. No installation, automatic start, disk deletion or sudo.
set -euo pipefail
umask 077

die() { printf 'sheng-linux: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
Usage: bash tools/sheng-linux/sheng-linux.sh COMMAND
  doctor [BACKEND]         Check local tools and requested accelerator
  status                   Show both profiles, without starting them
  start [linux|docker] [BACKEND]
                           Create if missing, then start (first use downloads a guest)
  shell [linux|docker]     Enter an already running ARM64 guest
  docker [ARG ...]         Run the guest Docker CLI with its rootless context
  endpoint                 Print the running Docker profile's local Unix socket URI
  stop [linux|docker]      Shut down cleanly and retain the virtual disk
Linux and tcg are the defaults. BACKEND can be tcg (software), hvf (requires
macOS Hypervisor support) or auto (prefer eligible HVF, otherwise use TCG).
Both profiles use 2 vCPUs, 2 GiB RAM and a 16 GiB virtual disk.
Docker provisioning downloads packages inside its own guest.
EOF
}

action=${1:-help}
requested=tcg
selected=
if [[ $# -gt 0 ]]; then shift; fi
case "$action" in
    help|-h|--help) usage; exit 0 ;;
    doctor)
        [[ $# -le 1 ]] || die 'Specify only one backend.'
        requested=${1-tcg} ;;
    start|shell|stop)
        if [[ $action == start ]]; then
            [[ $# -le 2 ]] || die 'Specify one profile and at most one backend.'
            requested=${2-tcg}
        else
            [[ $# -le 1 ]] || die 'Specify only linux or docker.'
        fi
        profile=${1:-linux}
        case "$profile" in
            linux) other=docker; template=template:ubuntu-24.04 ;;
            docker) other=linux; template=template:docker ;;
            *) die 'Unknown profile. Use linux or docker.' ;;
        esac ;;
    docker) profile=docker ;;
    endpoint|status) [[ $# == 0 ]] || die 'Unexpected arguments.'; profile=docker ;;
    *) usage >&2; exit 2 ;;
esac
case "$requested" in tcg|auto|hvf) ;; *) die 'Use tcg, auto or hvf.' ;; esac

[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || die 'Requires an arm64 macOS user session.'
[[ $(id -u) != 0 ]] || die 'Run as the signed-in user.'
[[ $HOME == /* && $HOME != / && -d $HOME ]] || die 'No usable home directory.'
export LIMA_HOME="$HOME/.sheng-linux"
unset QEMU_SYSTEM_AARCH64 LIMA_INSTANCE LIMA_TEMPLATES_PATH LIMA_SHELL
unset DOCKER_HOST DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH DOCKER_CONFIG
[[ ! -L $LIMA_HOME && ( ! -e $LIMA_HOME || ( -d $LIMA_HOME && -O $LIMA_HOME ) ) ]] ||
    die 'Expected a user-owned directory at ~/.sheng-linux.'

need() { command -v "$1" >/dev/null 2>&1 || die "Missing $1. See tools/sheng-linux/README.md."; }

version_at_least() {
    local pattern='(^|[[:space:]])v?([0-9]+)\.([0-9]+)\.([0-9]+)($|[[:space:]])'
    [[ $1 =~ $pattern ]] || return 1
    local major=${BASH_REMATCH[2]} minor=${BASH_REMATCH[3]} patch=${BASH_REMATCH[4]}
    (( major > $2 || (major == $2 && (minor > $3 || (minor == $3 && patch >= $4))) ))
}

hvf_entitled() {
    local binary check
    binary=$(type -P qemu-system-aarch64) || return 1
    [[ $binary == /* ]] || return 1
    codesign --verify "$binary" 2>/dev/null || return 1
    # A string mentioning the key or a Boolean false does not grant access.
    check=$(codesign --display --entitlements - --xml "$binary" 2>/dev/null |
        xmllint --nonet --xpath 'boolean(count(/plist/dict/key[.="com.apple.security.hypervisor"]) = 1 and /plist/dict/key[.="com.apple.security.hypervisor"]/following-sibling::*[1][self::true])' - 2>/dev/null) || return 1
    [[ $check == true ]]
}

check_tools() {
    need limactl
    need qemu-system-aarch64
    need qemu-img
    local lima qemu support accelerators tcg=no hvf=no reason
    lima=$(limactl --version) || die 'Cannot query Lima.'
    qemu=$(qemu-system-aarch64 --version) || die 'Cannot query QEMU.'
    version_at_least "$lima" 2 3 2 || die 'Use Lima 2.3.2 or later.'
    version_at_least "$qemu" 8 2 1 || die 'Use QEMU 8.2.1 or later.'
    accelerators=$(qemu-system-aarch64 -M none -accel help) || die 'Cannot query QEMU accelerators.'
    if grep -Eq '^[[:space:]]*tcg[[:space:]]*$' <<<"$accelerators"; then tcg=yes; fi
    if grep -Eq '^[[:space:]]*hvf[[:space:]]*$' <<<"$accelerators"; then hvf=yes; fi
    support=$(sysctl -n kern.hv_support 2>/dev/null) || support=
    printf '%s\n%s\nkern.hv_support=%s  QEMU tcg=%s hvf=%s\n' \
        "$lima" "${qemu%%$'\n'*}" "${support:-unknown}" "$tcg" "$hvf"
    if [[ $support != 1 ]]; then
        reason='kern.hv_support is missing or differs from 1'
    elif [[ $hvf != yes ]]; then
        # Lima checks the accelerator it chose before applying any machine override.
        die 'Lima requires QEMU with HVF on this host, even for a TCG override.'
    elif ! hvf_entitled; then
        reason='cannot verify the QEMU signature and Hypervisor entitlement with codesign and xmllint'
    else
        reason=
    fi
    if [[ -n $reason ]]; then
        printf 'HVF unavailable. %s.\n' "$reason"
        [[ $requested != hvf ]] || die 'Explicit HVF request failed. No start attempted.'
    else
        printf 'HVF prerequisites found. Guest startup is untested by this probe.\n'
    fi
    if [[ $requested != tcg && -z $reason ]]; then
        # Native arm64 Lima chooses hvf and its host-specific CPU model.
        selected=hvf
    else
        selected=tcg
        [[ $tcg == yes ]] || die 'This QEMU binary has no TCG accelerator.'
        if [[ $support == 1 ]]; then
            export QEMU_SYSTEM_AARCH64='qemu-system-aarch64 -machine virt,accel=tcg -cpu max'
        fi
    fi
    printf 'Requested backend=%s  selected accelerator=%s\n' "$requested" "$selected"
}

if [[ $action == doctor ]]; then
    check_tools
    printf 'Guest memory 2 GiB. Disk limit 16 GiB per profile. Host mount count 0.\n'
    df -Pk "$HOME"
    exit 0
fi

if [[ $action == start ]]; then
    check_tools
    if [[ ! -d $LIMA_HOME ]]; then mkdir -m 700 "$LIMA_HOME"; fi
    mkdir "$LIMA_HOME/.starting" 2>/dev/null || die 'Another start is in progress. Check status first.'
    trap 'rmdir "$LIMA_HOME/.starting"' EXIT
fi

state() {
    local dir="$LIMA_HOME/$1"
    if [[ ! -e $dir && ! -L $dir ]]; then printf 'Absent\n'; return; fi
    [[ -d $dir && ! -L $dir && -O $dir && -f $dir/lima.yaml && ! -L $dir/lima.yaml ]] ||
        die "Unexpected instance directory for $1."
    need limactl
    limactl list --format '{{.Status}}' "$1"
}

check_profile() {
    local shape format
    format='{{.VMType}} {{.Arch}} {{.CPUs}} {{.Memory}} {{.Disk}}'
    format+=' {{len .Config.Mounts}} {{len .AdditionalDisks}} {{len .Config.BlockDevices}}'
    format+=' {{.Config.SSH.ForwardAgent}} {{.Config.SSH.LoadDotSSHPubKeys}} {{.Config.PropagateProxyEnv}}'
    format+=' {{.Config.SSH.ForwardX11}} {{.Config.SSH.ForwardX11Trusted}}'
    format+=' {{.Config.Containerd.System}} {{.Config.Containerd.User}}'
    format+=' {{.Config.NestedVirtualization}} {{.Config.Video.Display}} {{.Config.Audio.Device}}'
    shape=$(limactl list --format "$format" "$profile") || return 1
    [[ $shape == 'qemu aarch64 2 2147483648 17179869184 0 0 0 false false false false false false false false none none' ]]
}

running_backend() {
    local pid
    pid=$(limactl list --format '{{.DriverPID}}' "$1") || return 1
    [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
    # Match Lima's actual machine, reject conflicting overrides and fallback lists.
    # On some Apple CPUs Lima uses max with HVF as well as with TCG.
    ps -ww -p "$pid" -o command= | awk '
        NR != 1 || $1 !~ /(^|\/)qemu-system-aarch64$/ { exit 1 }
        {
            for (i = 2; i <= NF; ++i) {
                if ($i == "-machine") { machine = $(i+1); machines++ }
                else if ($i == "-cpu") { cpu = $(i+1); cpus++ }
                else if ($i ~ /^--?(M|machine|accel|cpu)(=|$)/) exit 1
            }
            if (machines != 1 || cpus != 1) exit 1
            if (machine == "virt,accel=tcg" && cpu == "max") print "tcg"
            else if (machine == "virt,accel=hvf" && (cpu == "host" || cpu == "max")) print "hvf"
            else exit 1
        }
        END { if (NR != 1) exit 1 }'
}

check_guest() {
    local actual arch security
    actual=$(running_backend "$profile") || return 1
    [[ -z $selected || $actual == "$selected" ]] || return 1
    arch=$(limactl shell --workdir=/ "$profile" uname -m) || return 1
    [[ $arch == aarch64 ]] || return 1
    if [[ $profile == docker ]]; then
        security=$(limactl shell --workdir=/ docker docker --context rootless info \
            --format '{{.OSType}} {{.Architecture}} {{json .SecurityOptions}}') || return 1
        [[ ( $security == 'linux aarch64 '* || $security == 'linux arm64 '* ) &&
           $security == *'"name=rootless"'* ]] || return 1
    fi
}

if [[ $action == status ]]; then
    for name in linux docker; do
        current=$(state "$name") || die "Cannot read $name state."
        if [[ $current == Running ]]; then
            backend=$(running_backend "$name") || backend=unverified
            current+="  accelerator=$backend"
        fi
        printf '%s  %s\n' "$name" "$current"
    done
    exit 0
fi

current=$(state "$profile") || die "Cannot read $profile state."
if [[ $action == stop ]]; then
    case "$current" in
        Absent|Stopped) printf '%s  %s\n' "$profile" "$current"; exit 0 ;;
        *) exec limactl stop "$profile" ;;
    esac
fi

if [[ $action == start ]]; then
    alternate=$(state "$other") || die "Cannot read $other state."
    [[ $alternate == Absent || $alternate == Stopped ]] || die "Stop $other before starting $profile."
    if [[ $current == Absent ]]; then
        printf 'Creating %s with %s. The guest and its packages may be downloaded.\n' "$profile" "$template"
        # Lima checks whether stdout is a TTY before offering to re-sign QEMU.
        # Keep both setup commands non-interactive, even with --tty=false.
        limactl create --tty=false --name="$profile" --vm-type=qemu --arch=aarch64 \
            --cpus=2 --memory=2 --disk=16 --video=false --audio-device=none --mount-none --containerd=none \
            --set='.ssh.forwardAgent = false | .ssh.loadDotSSHPubKeys = false | .propagateProxyEnv = false' \
            "$template" </dev/null | cat
        current=$(state "$profile") || die 'Cannot read the new guest configuration.'
    fi
    [[ $current == Stopped || $current == Running ]] || die "Unexpected $profile state: $current."
    check_profile || die 'Unexpected VM type, resource limit, host mount or forwarding policy. No start attempted.'
    if [[ $current == Stopped ]]; then
        if ! limactl start --tty=false --timeout=60m "$profile" </dev/null | cat; then
            printf 'Startup failed. Requesting a clean stop, retaining the disk.\n' >&2
            limactl stop "$profile" || die 'Stop failed. Check status before retrying.'
            exit 1
        fi
        if ! check_guest; then
            printf 'The accelerator, ARM64 or rootless service check failed. Requesting a clean stop.\n' >&2
            limactl stop "$profile" || die 'Stop failed. Check status before retrying.'
            exit 1
        fi
    else
        check_guest || die 'Cannot verify the running guest. It was left unchanged.'
    fi
    printf '%s ready on QEMU %s (aarch64, CPU only).\n' "$profile" "$selected"
    exit 0
fi

[[ $current == Running ]] || die "Use start $profile first."
check_profile || die 'Unexpected running guest configuration.'
check_guest || die 'Cannot verify accelerator, guest architecture or rootless Docker.'
case "$action" in
    shell) exec limactl shell --workdir=. "$profile" ;;
    docker) exec limactl shell --workdir=. docker docker --context rootless "$@" ;;
    endpoint)
        socket="$LIMA_HOME/docker/sock/docker.sock"
        [[ -S $socket && ! -L $socket && -O $socket ]] || die 'No local Docker socket. Use the guest CLI.'
        printf 'unix://%s\n' "$socket" ;;
esac
