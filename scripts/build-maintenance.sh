#!/usr/bin/env bash
# One source-build entry point for a clean macOS checkout and Actions.
set -euo pipefail
umask 077
[[ $# == 2 || ( $# == 3 && $3 == --encoder ) || ( $# == 7 && $3 == --ota-owner ) ]] || {
  echo 'Usage: bash scripts/build-maintenance.sh ORIGINAL_DATA_DBR NEW_OUTPUT_DIR [--encoder | --ota-owner PUBLIC_KEY PIN FLOOR SOURCES]' >&2
  exit 2
}
# Never inherit an opt-in from a developer shell or runner.
unset SHENG_OTA_WORK SHENG_OTA_OWNER SHENG_OTA_FLOOR UNIXNU_QCOM_IRIS_ENABLE_MAIN10
if [[ ${3-} == --ota-owner ]]; then
  [[ "$4" == /* && "$5" =~ ^[a-f0-9]{64}$ && "$6" =~ ^(0|[1-9][0-9]{0,15})$ && "$7" == /* ]] || exit 2
fi
export UNIXNU_QCOM_IRIS_ENABLE_ENCODER=0
if [[ ${3-} == --encoder ]]; then export UNIXNU_QCOM_IRIS_ENABLE_ENCODER=1; fi
seed=$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$1")
dest=$(python3 -c 'import os,sys;print(os.path.abspath(sys.argv[1]))' "$2")
cd "$(dirname "$0")/.."
device=$PWD
work="$device/../UniXNU/out/sheng/macos-27.3-26C5035r/sheng_macos"
[[ ! -e "$dest" ]] || { echo "Select a new output directory" >&2; exit 1; }
python3 scripts/maintenance-boot.py check-seed "$seed"
[[ $(uname -s) == Darwin ]] || { echo 'Source packaging requires macOS and Xcode. See FORK.md for Windows repack.' >&2; exit 1; }
python3 -B -I scripts/check-sheng-release.py --clean
python3 - <<'PY'
import pathlib, subprocess, tomllib
pins = tomllib.loads(pathlib.Path('configs/companion-pins.toml').read_text())['companion']
for key, name in [('unixnu','UniXNU'), ('nativemetal','NativeMetal'), ('uefi','uefi-sheng')]:
    path = pathlib.Path('..') / name
    revision = subprocess.check_output(['git','-C',str(path),'rev-parse','HEAD'], text=True).strip()
    if revision != pins[key]['commit']:
        raise SystemExit(f'{name}: unexpected revision {revision}')
for path in ('.', '../UniXNU', '../NativeMetal', '../uefi-sheng'):
    if any((pathlib.Path(path) / name).exists() for name in ('local.toml', 'unixnu.local.toml')):
        raise SystemExit(f'{path}: remove local overrides from the build checkout')
    if subprocess.check_output(['git','-C',path,'status','--porcelain','--untracked-files=no']):
        raise SystemExit(f'{path}: tracked sources modified')
for path in ('.', '../UniXNU'):
    lines = subprocess.check_output(['git','-C',path,'submodule','status','--recursive'], text=True)
    if any(not line.startswith(' ') for line in lines.splitlines()):
        raise SystemExit(f'{path}: incomplete or modified submodules')
PY
# Do not inherit local board, firmware or seed overrides.
unset UNIXNU_FIRMWARE_DEFINES SHENG_VENDOR_SOURCE UNIXNU_DATA_GIB UNIXNU_ALLOW_MISSING_FIRMWARE
unset UNIXNU_BOOT_MENU_THEME UNIXNU_OUT UNIXNU_KERNEL UNIXNU_TRUST_CACHE UNIXNU_GPU_ADDON
unset UNIXNU_MACOS_TEST UNIXNU_WIFI_JOIN UNIXNU_COREFP_LOCAL_DIR UNIXNU_DTB UNIXNU_EDK2
unset ATH12K_WIFI_DIR QCA_BLUETOOTH_DIR QCOM_IRIS_DIR QCOM_CAMERA_DIR
unset SHENG_STOCK_AUDIO_MANIFEST SHENG_FINGERPRINT_SOURCE
SHENG_MAINTENANCE_COMMIT=$(git rev-parse --verify HEAD)
export SHENG_MAINTENANCE_COMMIT
export UNIXNU_UNIQUE_CHIP_ID=00000001
NATIVE_METAL_DIR="$(cd ../NativeMetal && pwd)"
export NATIVE_METAL_DIR
export UNIXNU_NATIVEMETAL_DIR="$NATIVE_METAL_DIR"
uefi=../uefi-sheng
if [[ ${3-} == --ota-owner ]]; then
  # Fresh, retained working tree. Keep caches and sensitive intermediates
  # out of the standard build tree. No default release job sets these.
  # Let the pinned UEFI checkout set its own reproducible source date.
  unset SOURCE_DATE_EPOCH
  python3 -I -B scripts/sheng_ota_sources.py "$7"
  SHENG_OTA_WORK=$(mktemp -d "$(cd .. && pwd -P)/.sheng-ota-build.XXXXXXXX")
  python3 -I -B scripts/sheng_ota_overlay.py prepare "$SHENG_OTA_WORK" "$7" "$4" "$5" "$6"
  export SHENG_OTA_WORK SHENG_OTA_OWNER="$5" SHENG_OTA_FLOOR="$6"
  export UNIXNU_OUT="$SHENG_OTA_WORK/out"
  work="$UNIXNU_OUT/sheng/macos-27.3-26C5035r/sheng_macos"
  uefi="$SHENG_OTA_WORK/uefi-sheng"
fi
if [[ -e "$work/runtime/data.dbr" ]]; then
  python3 scripts/maintenance-boot.py check-seed "$work/runtime/data.dbr"
fi
bash scripts/package.sh --os macos --page-size 16k --ram 8gb --gpu-backend native \
  --unixnu ../UniXNU --uefi "$uefi" --data-ramdisk "$seed"
python3 scripts/maintenance-boot.py publish "$work/boot/boot-8gb.img" --out "$dest"
python3 scripts/maintenance-boot.py verify "$dest/boot-8gb.img" --expected-commit "$SHENG_MAINTENANCE_COMMIT"
