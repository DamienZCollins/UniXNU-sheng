#!/bin/bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Print one local snapshot. Do not change PM settings or initiate a sleep.
set -euo pipefail
export LC_ALL=C
fail() { printf '%s\n' "$1" >&2; exit 1; }
(( $# == 0 )) || fail 'Usage: bash capture.sh > snapshot.txt'
[[ $(uname -s) == Darwin && $(uname -m) == arm64 && $(sw_vers -buildVersion) == 26C5035r ]] ||
    fail 'Requires sheng macOS 27.3 (26C5035r).'
[[ $(sysctl -n hw.pagesize) == 16384 ]] || fail 'Requires the 16 KiB profile.'
tag=$(sysctl -n kern.unixnu_sheng_build) || fail 'No sheng kernel marker.'
[[ $tag =~ ^sheng/26C5035r/8gb/16k/[0-9a-f]{40}$ ]] || fail 'Unknown 8 GiB kernel.'
boot=$(sysctl -n kern.bootsessionuuid) || fail 'No boot session.'
[[ $boot =~ ^[0-9A-Fa-f-]{36}$ ]] || fail 'No boot session.'
before=$(sysctl -n kern.unixnu_sleep_diag) || fail 'No sleep diagnostics. Retry while awake.'
power_mode() { sysctl -n kern.unixnu_power_mode 2>/dev/null || printf '%s' -1; }
mode=$(power_mode)
[[ $mode =~ ^(-1|[012])$ ]] || fail 'Invalid power mode.'
epoch=$(date +%s)
read_gauges() {
    sysctl -n kern.unixnu_charger_diag 2>/dev/null |
        awk '/^(battery|battery-raw|charger): / {print}'
}
first=$(read_gauges || true)
last=$(read_gauges || true)
after=$(sysctl -n kern.unixnu_sleep_diag) || fail 'Transition in progress. Retry while awake.'
[[ $before == "$after" && $after == 'version=1 stage=2 sleeping=0 '* ]] ||
    fail 'No stable registered sleep callbacks. Retry while awake.'
[[ $after == *' wake_after_s=120 '* && $after == *' psci=0 '* && $after == *' power_ready=1 '* &&
   $after =~ " hz="[1-9][0-9]*" " ]] ||
    fail 'Check the wake-after-120 trial, counter rate and power key before attempting sleep.'
[[ $mode == "$(power_mode)" ]] || fail 'Power mode changed during capture.'
printf 'capture=1 boot=%s build=%s epoch_s=%s mode=%s\nsleep %s\n' "$boot" "$tag" "$epoch" "$mode" "$after"
# A cycle changing under the reader must not invalidate a useful wake trace.
without_age() { printf '%s\n' "$1" | sed -E 's/ temp_age_ms=-?[0-9]+//g'; }
if [[ -n $last && $(without_age "$first") == "$(without_age "$last")" ]]; then
    printf '%s\n' "$last"
else
    printf 'No stable gauge snapshot. Only the sleep result is available.\n' >&2
fi
