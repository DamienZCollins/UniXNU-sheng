#!/bin/bash
# Read-only, local summaries. Do not collect raw login logs, identifiers or SSIDs.
set -eu
export LC_ALL=C
[[ $(uname -s) == Darwin ]] || { echo 'Run on the tablet in macOS Terminal.' >&2; exit 1; }
printf 'macOS %s (%s)\n' "$(sw_vers -productVersion)" "$(sw_vers -buildVersion)"
pmset -g batt | awk 'NR==1 {print} NR==2 && match($0, /[0-9]+%/) {
  pct=substr($0,RSTART,RLENGTH)
  if (/not charging/) state="not charging"
  else if (/discharging/) state="discharging"
  else if (/charging/) state="charging"
  else if (/charged/) state="charged"
  else state="unknown"
  print pct, state
}'
# The "auth" field is a packed integer in ShengBattery.cpp, not a credential.
# Use arithmetic for compatibility with the system awk in macOS.
charge_summary() {
  awk '
    /^(battery:|battery-raw:|charger:|charger-thermal:)/ {
      printf "%s", $1
      for (i=2; i<=NF; ++i) {
        if ($i ~ /^(pct|cap|g1|g2|ma|mv|usb|on|type|adap|real|icl|ct|lvl|fcc|w|temp|cur|valid|v|chg|fault|ticks)=[0-9a-f\/-]+$/)
          printf " %s", $i
        if ($1 == "charger:" && $i ~ /^auth=[[:xdigit:]]+$/ && length($i) <= 13) {
          flags=0
          for (k=6; k<=length($i); ++k)
            flags=flags*16+index("0123456789abcdef",tolower(substr($i,k,1)))-1
          printf " target_pct=%d smart_active=%d limit_fault=%d", int(flags/65536)%256, int(flags/16777216)%2, int(flags/33554432)%2
        }
      }
      print ""
    }'
}
sysctl -n kern.unixnu_charger_diag 2>/dev/null | charge_summary
printf 'user_charge_limit='
sysctl -n kern.unixnu_charge_limit 2>/dev/null || echo 'unavailable'
sysctl -n kern.unixnu_aks_diag 2>/dev/null | awk 'NR==1 {
  printf "aks:"
  for (i=1; i<=NF; ++i)
    if ($i ~ /^(enabled|stage|lock_state|per_user_not_found|user_calls|calls|refused_opens)=[0-9-]+$/) printf " %s", $i
  print ""
}'
sysctl -n kern.unixnu_disp_diag 2>/dev/null | awk '
  /^\[sleep\] |^\[backlight bl_en\] |^\[touch state\] / {
    label=$0; sub(/\] .*/,"]",label); printf "%s", label
    for (i=2; i<=NF; ++i)
      if ($i ~ /^(stage|sleeps|lid|pwr|will|woke|btn_stage|btn_irqs|btn_rpts|gate|off|on)=-?[0-9]+$/) printf " %s", $i
    print ""
  }'
pid=$(pgrep -x WindowServer | head -1)
[[ "$pid" =~ ^[0-9]+$ ]] || { echo 'WindowServer unavailable'; exit 1; }
echo 'WindowServer CPU: 30 seconds. Discarding first sample.'
top -l 16 -s 2 -pid "$pid" -stats pid,cpu | awk -v pid="$pid" '
  $1==pid && $2 ~ /^[0-9]+([.][0-9]+)?%?$/ {
     if (++n == 1) next
     cpu=$2+0; sum+=cpu
     if (cpu>peak) peak=cpu
  }
  END {
    if (n != 16) { print "Incomplete CPU sample"; exit 1 }
    printf "WindowServer samples=%d mean=%.2f%% peak=%.2f%%\n",n-1,sum/(n-1),peak
  }'
