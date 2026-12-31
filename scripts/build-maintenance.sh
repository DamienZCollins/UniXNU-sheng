#!/usr/bin/env bash
# One source-build entry point for a clean macOS checkout and Actions.
set -euo pipefail
[[ $# == 2 ]] || { echo 'Usage: bash scripts/build-maintenance.sh ORIGINAL_DATA_DBR NEW_OUTPUT_DIR' >&2; exit 2; }
seed=$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$1")
dest=$(python3 -c 'import os,sys;print(os.path.abspath(sys.argv[1]))' "$2")
cd "$(dirname "$0")/.."
device=$PWD
work="$device/../UniXNU/out/sheng/macos-27.3-26C5035r/sheng_macos"
[[ ! -e "$dest" ]] || { echo "Select a new output directory" >&2; exit 1; }
python3 scripts/maintenance-boot.py check-seed "$seed"
[[ $(uname -s) == Darwin ]] || { echo 'Source packaging requires macOS and Xcode. See FORK.md for Windows repack.' >&2; exit 1; }
python3 - <<'PY'
import pathlib, subprocess, tomllib
pins = tomllib.loads(pathlib.Path('configs/companion-pins.toml').read_text())['companion']
for key, name in [('unixnu','UniXNU'), ('nativemetal','NativeMetal'), ('uefi','uefi-sheng')]:
    path = pathlib.Path('..') / name
    revision = subprocess.check_output(['git','-C',str(path),'rev-parse','HEAD'], text=True).strip()
    if revision != pins[key]['commit']:
        raise SystemExit(f'{name}: unexpected revision {revision}')
for path in ('.', '../UniXNU', '../NativeMetal', '../uefi-sheng'):
    if (pathlib.Path(path) / 'local.toml').exists():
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
export UNIXNU_UNIQUE_CHIP_ID=00000001
export NATIVE_METAL_DIR="$(cd ../NativeMetal && pwd)"
export UNIXNU_NATIVEMETAL_DIR="$NATIVE_METAL_DIR"
if [[ -e "$work/runtime/data.dbr" ]]; then
  python3 scripts/maintenance-boot.py check-seed "$work/runtime/data.dbr"
fi
bash scripts/package.sh --os macos --page-size 16k --ram 8gb --gpu-backend native \
  --unixnu ../UniXNU --uefi ../uefi-sheng --data-ramdisk "$seed"
python3 scripts/maintenance-boot.py publish "$work/boot/boot-8gb.img" --out "$dest"
python3 scripts/maintenance-boot.py verify "$dest/boot-8gb.img"
