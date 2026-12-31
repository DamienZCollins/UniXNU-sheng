#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Use only the signed-in user's normal macOS authorization dialog.
set -euo pipefail
if [[ $# -gt 1 ]]; then
    printf 'Usage: bash tools/sheng-torch/torch.sh [status|on|off]\n' >&2
    exit 2
fi
result=0
case "${1:-status}" in
    status) ;;
    on)
        /usr/bin/osascript <<'APPLESCRIPT' || result=$?
display dialog "打开后置白光灯？限时 10 秒，目标电流不超过 25 mA。若设备发热或正在使用相机，请取消。" buttons {"取消", "点亮"} default button "取消" cancel button "取消"
do shell script "/usr/sbin/sysctl -w kern.unixnu_torch=1" with administrator privileges
APPLESCRIPT
        ;;
    off)
        /usr/bin/osascript <<'APPLESCRIPT' || result=$?
do shell script "/usr/sbin/sysctl -w kern.unixnu_torch=0" with administrator privileges
APPLESCRIPT
        ;;
    *) printf 'Usage: bash tools/sheng-torch/torch.sh [status|on|off]\n' >&2; exit 2 ;;
esac
/usr/sbin/sysctl -n kern.unixnu_torch_diag
exit "$result"
