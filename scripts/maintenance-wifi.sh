#!/bin/bash
# Read-only. Run locally on sheng, including kernels predating the maintenance build tag.
# Never echo raw logs, network identities, SSIDs, peer addresses or returned DHCP values.
set -eu
export LC_ALL=C
usage() { echo 'usage: maintenance-wifi.sh [--watch SECONDS (1..180)]' >&2; exit 2; }
watch=0
if (( $# )); then
  [[ $# == 2 && $1 == --watch && $2 =~ ^[1-9][0-9]{0,2}$ && $2 -le 180 ]] || usage
  watch=$2
fi
[[ $(uname -s 2>/dev/null) == Darwin ]] || { echo 'Run in macOS on sheng.' >&2; exit 1; }

# Take the counter from the first line only. Embedded names in scan summaries and
# messages in the notes ring are untrusted input.
counter() {
  sysctl -n kern.unixnu_wifi_diag 2>/dev/null | awk '
    NR==1 && $1=="wifi:" && $11 ~ /^lines=[0-9]+$/ {
      n=substr($11,7); if(length(n)<=10 && n+0<=4294967295) printf "%.0f\n",n
    }'
}
join_history() {
  # New kernels retain 64 typed records separately from verbose scan traffic.
  # A legacy or busy endpoint is optional, never a reason to skip the current sample.
  sysctl -n kern.unixnu_wifi_joins 2>/dev/null | awk '
    NR == 1 {
      if ($0 !~ /^join-v1 records=[0-9]+ dropped=[0-9]+$/ || length($0)>42) exit
      count=substr($2,9)+0
      if (count>64) exit
      print "association_history:",$2,$3
      split("request refused progress complete cancelled result delivery dhcp lost candidate",event," ")
      label[1]="layout profile fixed"; label[2]="layout errno"
      label[3]=label[4]=label[5]="sta owner operation status"
      label[6]="result sta channel pending"; label[7]="event bytes errno"
      label[8]="out type option_bits"; label[9]="reason"; label[10]="open protected channel selection"
      next
    }
    NR<=count+1 && NF==6 {
      for (i=1;i<=6;i++) if ($i !~ /^[0-9]+$/ || length($i)>10 || $i+0>4294967295) next
      if ($2<1 || $2>10) next
      n=split(label[$2],names," ")
      if (!n) next
      printf "history_ms=%.0f %s",$1,event[$2]
      for (i=1;i<=n;i++) printf " %s=%.0f",names[i],$(i+2)
      printf "\n"
    }'
}
inventory() {
  sysctl -n kern.unixnu_wifi_diag 2>/dev/null | awk '
    NR==1 && /^wifi: st=-?[0-9]+ ep=[0-9a-f]+ mhi=-?[0-9]+ nw_st=[0-9]+ scans=[0-9]+ frames=[0-9]+ beacons=[0-9]+ bss=[0-9]+ err=-?[0-9]+ lines=[0-9]+ notes=[0-9]+$/ {
      print "driver:",$2,$4,$5,$6,$7,$8,$9,$10
    }
    /^note:/ { notes=1 }
    !notes && /^chans: 2g=[0-9]+ 5g=[0-9]+\(no_ir=[0-9]+\) 6g=[0-9]+( |$)/ && !ch++ {print $1,$2,$3,$4}
    !notes && /^scan: bss2g=[0-9]+ bss5g=[0-9]+ ch149_bss=[0-9]+( |$)/ && !sc++ {print $1,$2,$3,$4}'
}
connection() {
  local addr=none route_state=unknown dns=unknown value
  if value=$(ipconfig getifaddr en0 2>/dev/null); then
    case "$value" in
      169.254.*) addr=link-local ;;
      0.0.0.0|'') addr=none ;;
      *) if [[ $value =~ ^[0-9]+(\.[0-9]+){3}$ ]]; then addr=assigned; else addr=unknown; fi ;;
    esac
  fi
  if value=$(route -n get default 2>/dev/null); then
    route_state=$(printf '%s\n' "$value" | awk '$1=="interface:" {ok=($2=="en0")} END{print ok?"en0":"other"}')
  fi
  if value=$(scutil --dns 2>/dev/null); then
    dns=$(printf '%s\n' "$value" | awk '/^[[:space:]]*nameserver\[[0-9]+\] : / {ok=1} END{print ok?"yes":"no"}')
  fi
  printf 'current: en0_ipv4=%s default_route=%s system_dns=%s\n' "$addr" "$route_state" "$dns"
}
events() {
  # WiFiProbe prefixes each entry with monotonic milliseconds and level.
  # No free-form messages or unvalidated fields ever reach the output.
  awk -v take="$1" '
    # The module may embed a newline in a message. Count record headers, not continuation lines.
    /^[0-9]+ [0-9] / {ring[++rows]=$0}
    function emit(i,   s,t,n,f) {
      s=ring[i]
      if(s!~/^[0-9]+ [0-9] wifi-net: /) return
      split(s,f," "); if(length(f[1])>10) return
      t="t_ms=" f[1] " "
      sub(/^[0-9]+ [0-9] wifi-net: /,"",s)
      if(match(s,/^state op (13 G|20 S|21 G) ret -?[0-9]+ sta [0-6] pending [01] res -?[0-9]+ rssi -?[0-9]+( |$)/)) {
        s=substr(s,1,RLENGTH); sub(/ $/,"",s); print t s
      }
      else if(s~/^join finished: module result [0-6]$/) {
        split("ok not-found timeout rejected key-error unsupported failed",r," ")
        print t "join_result=" r[substr(s,length(s))+1]
      }
      else if(s~/^join: layout [0-9]+, profile (open|personal|enterprise), bssid given [01]$/ ||
              s~/^join refused: (unsupported association version|802.1X unsupported|protected request without supported credentials)$/ ||
              s~/^link authorized: channel [0-9]+ rssi -?[0-9]+$/ ||
              s~/^join (cancelled|completed) ms=[0-9]+ sta=[0-6] owner=[01] last=[0-9]+ status=-?[0-9]+$/ ||
              s~/^link lost: reason -?[0-9]+$/ ||
              s~/^event [0-9]+ bytes [0-9]+ -> -?[0-9]+$/ ||
              s~/^unsupported association layout: [0-9]+ bytes$/ ||
              s~/^open candidates: open=[0-9]+ transition=[0-9]+ protected=[0-9]+ owe=[0-9]+ selected=(fixed|compatible|refused|any) channel=[0-9]+$/) print t s
      else if(s~/^join: layout [0-9]+, ssid length [0-9]+, bssid given [01], key length [0-9]+ cipher [0-9]+$/) {
        split(s,f," "); printf "%sjoin: layout %d, key_present=%d, bssid_given=%d\n",t,f[3]+0,(f[12]+0>0),f[9]+0
      }
      else if(s~/^dhcp (in|out) type [1-8] router=[01] dns=[01] portal=[01]$/) print t s
      else if(match(s,/^dhcp (in|out) type [1-8] (xid |options)/)) {
        split(s,f," "); if(f[5]=="xid") print t "dhcp "f[2]" type "f[4]
      }
    }
    END {
      start=rows-take+1; if(start<1) start=1
      for(j=start;j<=rows;j++) emit(j)
    }'
}

previous=-1
sample() {
  local before after raw count tries
  # Do not guess which entries are new when a producer races the snapshot.
  for ((tries=0; tries<4; tries++)); do
    before=$(counter)
    [[ -n $before ]] || { echo 'driver=unavailable'; return 1; }
    if [[ $before == "$previous" ]]; then return 0; fi
    raw=$(sysctl -n kern.unixnu_wifi_log 2>/dev/null) || { echo 'events=unavailable'; return 1; }
    after=$(counter)
    [[ $before == "$after" ]] || continue
    if (( previous < 0 )); then
      count=512
      if (( watch )); then count=0; echo 'scope=new-events'; else echo 'scope=history-mixed-networks'; fi
    elif (( after < previous )); then
      count=0
      echo 'gap=counter-reset'
    else
      count=$((after-previous))
      if (( count > 512 )); then count=512; echo 'gap=ring-wrapped'; fi
    fi
    if (( count )); then printf '%s\n' "$raw" | events "$count"; fi
    previous=$after
    return 0
  done
  echo 'gap=busy'
  if (( previous < 0 )); then return 1; fi
}
inventory
if (( !watch )); then join_history; fi
sample
connection
if (( watch )); then
  for ((i=0; i<watch; i++)); do sleep 1; sample; done
  connection
fi
echo 'No portal request made. A DHCP option or an IP address does not confirm sign-in.'
