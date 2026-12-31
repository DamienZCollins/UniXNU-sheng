#!/bin/bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Verify the active userspace files against trusted hashes from a separate release record.
# Never log a filename read from the record, launch a service, or request elevated access.
set -euo pipefail
export LC_ALL=C
usage() { echo 'usage: maintenance-verify.sh [trusted-boot-8gb.json]' >&2; exit 2; }
(( $# <= 1 )) || usage
[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || { echo 'Requires sheng macOS.' >&2; exit 1; }
[[ $(sw_vers -buildVersion 2>/dev/null) == 26C5035r ]] || { echo 'Unsupported system build.' >&2; exit 1; }
pages=$(sysctl -n hw.pagesize 2>/dev/null)
mem=$(sysctl -n hw.memsize 2>/dev/null)
if [[ $pages != 16384 || ! $mem =~ ^[1-9][0-9]{9}$ ]] || (( mem < 6442450944 || mem > 8589934592 )); then
  echo 'Unexpected page size or physical memory range.' >&2
  exit 1
fi
tag=$(sysctl -n kern.unixnu_sheng_build 2>/dev/null || true)
[[ $tag =~ ^sheng/26C5035r/8gb/16k/([0-9a-f]{40})$ ]] ||
  { echo 'kernel=legacy-or-unidentified'; exit 1; }
commit=${BASH_REMATCH[1]}
variant=$(sysctl -n kern.unixnu_sheng_variant 2>/dev/null || true)
[[ $variant =~ ^sheng-features/v1/encoder=([01])$ ]] ||
  { echo 'kernel=missing-feature-marker'; exit 1; }
encoder=${BASH_REMATCH[1]}
printf 'running_commit=%s encoder=%s\n' "$commit" "$encoder"
for name in wifi_joins camera_diag usb_sleep video_enc_diag torch_diag aks_store data_store pen_diag; do
  if sysctl -n "kern.unixnu_$name" >/dev/null 2>&1; then
    printf '%s=readable\n' "$name"
  else
    printf '%s=unavailable\n' "$name"
  fi
done
if (( $# == 0 )); then
  echo 'runtime=unchecked (no independently trusted build record supplied)'
  exit 0
fi
record=$1
[[ -f $record && ! -L $record && -r $record && $(wc -c < "$record") -le 16384 ]] || usage
field() { plutil -extract "$1" raw -o - -- "$record" 2>/dev/null; }
[[ $(field schema) == 2 && $(field device) == sheng && $(field profile) == macos-27.3-26C5035r &&
   $(field kind) == source && $(field ram_gb) == 8 && $(field cpu_page_bytes) == 16384 &&
   $(field kernel_commit) == "$commit" ]] ||
  { echo 'manifest=wrong-profile-or-commit'; exit 1; }
case "$(field features.encoder):$encoder" in
  true:1|false:0) ;;
  *) echo 'manifest=wrong-video-mode'; exit 1 ;;
esac
failed=0
verify() {
  local label=$1 key=$2 path=$3 hash expected
  if ! expected=$(field "features.installed.$key") || [[ ! $expected =~ ^[a-f0-9]{64}$ ]]; then
    echo "$label=missing-reference"; failed=1; return
  fi
  if [[ ! -f $path || -L $path ]] || ! hash=$(shasum -a 256 "$path" 2>/dev/null); then
    echo "$label=unavailable"; failed=1; return
  fi
  if [[ ${hash%% *} != "$expected" ]]; then
    echo "$label=mismatch"; failed=1
  else
    echo "$label=match"
  fi
}
verify wireless supplicant /private/var/ngpu/bin/unixnu-wpa_supplicant
verify wireless_job launchd /Library/LaunchDaemons/org.unixnu.wifi.supplicant.plist
verify wireless_config config /private/var/ngpu/etc/wifi/wpa_supplicant.conf
verify audio audio /Library/Audio/Plug-Ins/HAL/ShengAudio.driver/Contents/MacOS/ShengAudio
# The macOS gpu-bundle-system=1 mount exposes the plugin in Extensions and
# covers GPUBundles. A present but broken system bundle must fail verification.
metal_bundle=/System/Library/Extensions/NativeAdrenoMetal.bundle
if [[ ! -e $metal_bundle && ! -L $metal_bundle ]]; then
  metal_bundle=/Library/GPUBundles/NativeAdrenoMetal.bundle
fi
if [[ -L $metal_bundle || -L $metal_bundle/Contents || -L $metal_bundle/Contents/MacOS ]]; then
  echo 'metal=unavailable'
  failed=1
else
  verify metal metal "$metal_bundle/Contents/MacOS/NativeAdrenoMetal"
fi
echo 'File comparison only. Does not establish hardware operation or cold-boot slot success.'
exit "$failed"
