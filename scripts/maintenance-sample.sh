#!/bin/bash
# Read-only local summaries. Only print validated fields, never raw commands or errors.
set -euo pipefail
export LC_ALL=C
[[ $(uname -s 2>/dev/null) == Darwin ]] || { echo 'Run on the tablet in macOS Terminal.' >&2; exit 1; }
failed=0

# Keep successful groups even when another reader or parser fails.
problem() {
  printf '%s=%s\n' "$1" "$2"
  failed=1
}
summary() {
  case "$1" in
    pmset) battery_summary ;;
    WindowServer) cpu_summary ;;
    *) sysctl_summary "$1" ;;
  esac
}
report() {
  local group=$1 input output
  shift
  if ! input=$("$@" 2>/dev/null); then
    problem "$group" unavailable
  elif ! output=$(printf '%s\n' "$input" | summary "$group" 2>/dev/null) || [[ -z "$output" ]]; then
    problem "$group" invalid
  else
    printf '%s\n' "$output"
  fi
}

battery_summary() {
  awk '
    NR==1 && /^Now drawing from \047AC Power\047$/ { source="AC" }
    NR==1 && /^Now drawing from \047Battery Power\047$/ { source="Battery" }
    NR==2 && match($0, /[[:space:]][0-9]+%;/) {
      pct=substr($0,RSTART+1,RLENGTH-3)
      split($0,parts,";")
      state=parts[2]
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", state)
      if (source=="AC" && state=="AC attached" && parts[3] ~ /^[[:space:]]*not charging([[:space:]]+present:[[:space:]]+true)?[[:space:]]*$/)
        state="not charging"
    }
    END {
      if (!source || pct !~ /^[0-9]+$/ || pct+0>100 ||
          state !~ /^(not charging|discharging|charging|charged|finishing charge)$/) exit 1
      printf "pmset: source=%s pct=%d state=%s\n",source,pct,state
    }'
}

# Match only rows exported by BootDiagExport.c and AksDiagExport.h. Decode
# ShengBattery.cpp flags with arithmetic supported by the system awk.
sysctl_summary() {
  awk -v group="$1" '
    function hex(s,    i,n) {
      for (i=1; i<=length(s); i++) n=n*16+index("0123456789abcdef",tolower(substr(s,i,1)))-1
      return n
    }
    function sint(v) { return v ~ /^(0|-?[1-9][0-9]*)$/ && v+0 >= -2147483648 && v+0 <= 2147483647 }
    function valid(row,key,v,    pair) {
      if (key=="auth" || key=="valid" || key=="fl" || (row=="charger-thermal:" && key=="lvl"))
        return v ~ /^[[:xdigit:]]+$/ && length(v)<=8
      if (key=="g1" || key=="g2" || (row=="charger-thermal:" && key=="fcc"))
        return split(v,pair,"/")==2 && sint(pair[1]) && sint(pair[2])
      if (key=="enabled" || key=="per_user_not_found") return v ~ /^[01]$/
      if (row=="aks:" && key=="stage") return v ~ /^[0-3]$/
      if (row=="aks:" && key=="lock_state") return v ~ /^[0-7]$/
      if (row=="aks:" || row=="[backlight bl_en]" || row=="[touch state]")
        return v ~ /^(0|[1-9][0-9]*)$/ && v+0<=4294967295
      return sint(v)
    }
    function read_row(row,start,names,    i,j,n,keys,key,v) {
      if (++seen[row]>1) bad=1
      line[row]=row
      n=split(names,keys," ")
      for (j=1; j<=n; j++) {
        key=keys[j]
        for (i=start; i<=NF; i++) {
          if ($i==key) bad=1
          if (index($i,key "=")!=1) continue
          v=substr($i,length(key)+2)
          if ((row,key) in data || !valid(row,key,v)) bad=1
          data[row,key]=v
          if (key=="auth" || key=="inhibited" || key=="temp_age_ms" ||
              (row=="charger-thermal:" && key=="fcc")) continue
          if (row=="charger-thermal:" && v=="-999999") v="unknown"
          if (row=="battery:" && key=="pct" && v=="-1") v="unknown"
          line[row]=line[row] " " key "=" v
        }
        if (!((row,key) in data) && key!="temp_age_ms" && key!="inhibited") bad=1
      }
    }
    group=="charger_diag" {
      if ($1=="battery:") read_row($1,2,"st pct mv ma temp fl ans usb")
      if ($1=="battery-raw:") read_row($1,2,"cap g1 g2 temp cur valid temp_age_ms inhibited")
      if ($1=="charger:") read_row($1,2,"on type adap real icl mv ma ct lvl fcc w auth")
      if ($1=="charger-thermal:") read_row($1,2,"v w chg usb lvl fcc fault ticks")
    }
    group=="aks_diag" && NR==1 {
      read_row("aks:",1,"enabled stage lock_state per_user_not_found refused_opens calls user_calls")
    }
    group=="disp_diag" {
      if ($1=="[sleep]") read_row($1,2,"stage sleeps lid pwr will woke btn_stage btn_irqs btn_rpts")
      if ($1=="[backlight" && $2=="bl_en]") read_row("[backlight bl_en]",3,"gate off on")
      if ($1=="[touch" && $2=="state]") read_row("[touch state]",3,"off lid")
    }
    END {
      if (bad) exit 1
      if (group=="user_charge_limit") {
        if (NR!=1 || $0 !~ /^(0|[678][0-9]|9[0-5])$/) exit 1
        print "user_charge_limit=" $0
      } else if (group=="aks_diag") {
        if (!seen["aks:"]) exit 1
        print line["aks:"]
      } else if (group=="disp_diag") {
        if (!seen["[sleep]"] || !seen["[backlight bl_en]"] || !seen["[touch state]"]) exit 1
        print line["[sleep]"]
        print line["[backlight bl_en]"]
        print line["[touch state]"]
      } else if (group=="charger_diag") {
        bat="battery:"; raw="battery-raw:"; chg="charger:"; th="charger-thermal:"
        if (!seen[bat] || !seen[raw] || !seen[chg] || !seen[th]) exit 1
        state=hex(data[bat,"fl"])
        if (data[bat,"st"]!="4" || data[bat,"ans"]+0<=0 || state>31 || state%2!=1) exit 1
        if (data[bat,"pct"]+0 < -1 || data[bat,"pct"]+0>100 || data[chg,"on"] !~ /^(-1|0|1)$/) exit 1
        external=int(state/2)%2
        if (!external && int(state/4)%4) exit 1
        mask=hex(data[raw,"valid"])
        has_pct=(int(mask/4)%2 || int(mask/8192)%16==15)
        if (!has_pct) sub(/ pct=[0-9]+ /," pct=unknown ",line[bat])
        source_known=int(mask/128)%2 && data[chg,"on"]+0==external
        flags=hex(data[chg,"auth"])
        request=int(flags/65536)%256
        configured=int(flags/16777216)%2
        if (request!=0 && (request<60 || request>95)) exit 1
        readback=(int(flags/4096)%2 ? int(flags/16)%2 : "unknown")
        modern=((raw,"temp_age_ms") in data)
        if (modern!=((raw,"inhibited") in data)) exit 1
        age=inhibited=status="unknown"
        if (modern) {
          if (data[raw,"temp_age_ms"]+0 < -1 || data[raw,"inhibited"] !~ /^(-1|0|1)$/) exit 1
          if (data[raw,"inhibited"]+0>=0 && source_known && has_pct && data[bat,"pct"]+0>=0) inhibited=data[raw,"inhibited"]
          # Never derive a positive inhibition from the configured limit.
          # Discard a contradictory snapshot if a publish overlapped the read.
          if (inhibited=="1" && (!external || int(state/4)%2 || !configured || !request ||
              !(int(mask/16)%2) || !(mask%2) || data[bat,"pct"]+0<request || data[bat,"ma"]+0>150))
            inhibited="unknown"
          if (data[raw,"temp_age_ms"]+0>=0) {
            age=data[raw,"temp_age_ms"]+0
            temp=data[raw,"temp"]+0
            if (source_known && int(mask/32)%2 && temp>=-4000 && temp<=9000 && temp==data[bat,"temp"]+0)
              status=(age>(external ? 25000 : 80000) ? "stale" : "fresh")
          }
        }
        split(data[th,"fcc"],fcc,"/")
        for (i=1; i<=2; i++) {
          if (fcc[i]+0<0 || fcc[i]+0>22000) exit 1
          if (fcc[i]+0==0) fcc[i]="unknown"
        }
        print "charger_diag=" (modern ? "ok" : "legacy")
        print line[bat]
        print line[raw], "temp_age_ms=" age, "temp_status=" status, "charge_inhibited=" inhibited
        print line[chg], "requested_pct=" request, "smart_configured=" configured,
              "smart_readback_nonzero=" readback, "limit_fault=" int(flags/33554432)%2
        print line[th], "requested_fcc_ma=" fcc[1], "acked_fcc_ma=" fcc[2]
      } else exit 1
    }'
}

cpu_summary() {
  awk -v pid="$pid" '
    $1==pid {
      if (NF!=2 || $2 !~ /^[0-9]+([.][0-9]+)?%?$/ || $2+0>800) bad=1
      if (++n==1) next
      cpu=$2+0; sum+=cpu
      if (cpu>peak) peak=cpu
    }
    END {
      if (bad || n!=16) exit 1
      printf "WindowServer samples=%d mean=%.2f%% peak=%.2f%%\n",n-1,sum/(n-1),peak
    }'
}

if ! product=$(sw_vers -productVersion 2>/dev/null) || ! build=$(sw_vers -buildVersion 2>/dev/null); then
  problem macOS unavailable
elif [[ $product =~ ^[0-9]{1,2}([.][0-9]{1,2}){1,2}$ && $build =~ ^[0-9]{1,3}[A-Z][0-9]{1,6}[a-z]?$ ]]; then
  printf 'macOS %s (%s)\n' "$product" "$build"
else
  problem macOS invalid
fi
# The maintenance build tag is optional on earlier kernels. Never pass
# through arbitrary sysctl output or assume this tag identifies a device.
if ! tag=$(sysctl -n kern.unixnu_sheng_build 2>/dev/null) || [[ -z $tag ]]; then
  echo 'sheng_build=legacy/unavailable'
elif [[ $tag =~ ^sheng/26C5035r/8gb/16k/[0-9a-f]{40}$ ]]; then
  printf 'sheng_build=%s\n' "$tag"
else
  echo 'sheng_build=invalid'
fi
report pmset pmset -g batt
report charger_diag sysctl -n kern.unixnu_charger_diag
report user_charge_limit sysctl -n kern.unixnu_charge_limit
report aks_diag sysctl -n kern.unixnu_aks_diag
report disp_diag sysctl -n kern.unixnu_disp_diag
if ! pid=$(pgrep -x WindowServer 2>/dev/null); then
  problem WindowServer unavailable
elif [[ $pid =~ ^[1-9][0-9]{0,9}$ ]]; then
  echo 'WindowServer CPU: 30 seconds. Discarding first sample.'
  report WindowServer top -l 16 -s 2 -pid "$pid" -stats pid,cpu
else
  problem WindowServer invalid
fi
exit "$failed"
