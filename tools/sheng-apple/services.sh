#!/bin/bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Local readiness facts only. Never open account, keychain or identity files.
set -eu
export LC_ALL=C
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
mode=local
if [ "$#" -eq 1 ] && [ "$1" = --network ]; then
    mode=network
elif [ "$#" -ne 0 ]; then
    echo 'usage: bash tools/sheng-apple/services.sh [--network]' >&2
    exit 2
fi
if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ] ||
   [ "$(sw_vers -buildVersion 2>/dev/null)" != 26C5035r ]; then
    echo 'This check requires arm64 macOS 27.3 (26C5035r).' >&2
    exit 2
fi
echo 'service_check=1 account=unverified sync=unverified activation=unverified'
if route -n get default >/dev/null 2>&1; then
    echo 'ipv4_default_route=present'
else
    echo 'ipv4_default_route=not-observed'
fi
if ifconfig awdl0 >/dev/null 2>&1; then
    echo 'awdl_interface=present'
else
    echo 'awdl_interface=not-observed'
fi

# An older image may expose only aks_diag. Print neither recent-call rows
# nor unexpected fields. Duplicate, malformed or truncated rows are unknown.
summary() {
    local key=$1 snapshot
    if ! snapshot=$(sysctl -n "kern.unixnu_$key" 2>/dev/null); then
        printf '%s=unavailable\n' "$key"
        return
    fi
    printf '%s\n' "$snapshot" | awk -v topic="$key" '
    NR>1 && topic!="aks_diag" { bad=1 }
    NR==1 {
        if (topic=="aks_diag") spec="enabled stage lock_state refused_opens"
        else if (topic=="data_store") spec="version state fault"
        else spec="version policy data load sources"
        count=split(spec, names, " ")
        for(i=1;i<=count;i++) wanted[names[i]]=1
        for(i=1;i<=NF;i++) {
            n=split($i, pair, "=")
            k=pair[1]
            if (!(k in wanted)) continue
            if (n!=2 || k in seen || pair[2] !~ /^(0|[1-9][0-9]*)$/ ||
                length(pair[2])>10 || pair[2]+0>4294967295) bad=1
            seen[k]=pair[2]+0
        }
    }
    END {
        if (!count) bad=1
        for(i=1;i<=count;i++) if (!(names[i] in seen)) bad=1
        if (topic=="aks_diag") {
            if (seen["enabled"]>1 || seen["stage"]>3 || seen["lock_state"]>7) bad=1
        } else if (topic=="data_store") {
            if (seen["version"]!=1 || seen["state"]>7 || seen["fault"]>1) bad=1
        } else if (seen["version"]!=1 || seen["policy"]>1 || seen["data"]>2 ||
                   seen["load"]>6 || seen["sources"]>7 ||
                   (seen["data"]==2 && seen["load"]!=6) ||
                   (!seen["policy"] && seen["load"]!=0 && seen["load"]!=6)) bad=1
        if (bad) { print topic "=unavailable"; exit }
        printf "%s",topic
        for(i=1;i<=count;i++) printf " %s=%.0f",names[i],seen[names[i]]
        printf "\n"
        if (topic=="aks_store") {
            split("waiting loading io-error loaded no-file rejected unavailable", label, " ")
            state=label[seen["load"]+1]
            if (!seen["policy"]) state="disabled"
            else if (!seen["data"] && !seen["load"]) state="data-not-ready"
            print "local_store=" state
            split("unobserved data-file device mixed missing incomplete incomplete incomplete", src, " ")
            print "identity_source=" src[seen["sources"]+1]
        } else if (topic=="data_store") {
            split("off blank resumed fresh refused degraded read-only not-adopted", states, " ")
            print "data_overlay=" (seen["fault"] ? "degraded" : states[seen["state"]+1])
        }
    }'
}
summary aks_diag
summary aks_store
summary data_store

# Do not ask launchd to start an on-demand job. Do not read process arguments.
for service in securityd trustd accountsd akd apsd cloudd bird fileproviderd \
    appstoreagent storeaccountd mediaremoted identityservicesd imagent \
    sharingd rapportd bluetoothd findmydeviced locationd; do
    if pgrep -x "$service" >/dev/null 2>&1; then
        printf '%s=observed\n' "$service"
    elif [ "$?" -eq 1 ]; then
        printf '%s=not-observed\n' "$service"
    else
        printf '%s=unavailable\n' "$service"
    fi
done
# Explicit launch overrides and process activity answer different questions.
# Only a fixed set of exact service labels can enter the summary.
inspect_overrides() {
    local domain=$1 label=$2
    (set -o pipefail; launchctl print-disabled "$domain" 2>/dev/null | awk -v group="$label" '
        BEGIN {
            n=split("securityd trustd accountsd akd apsd cloudd bird fileproviderd appstoreagent storeaccountd identityservicesd imagent sharingd rapportd bluetoothd findmydeviced locationd icloud.searchpartyd findmy.findmybeaconingd", list, " ")
            for(i=1;i<=n;i++) names["\"com.apple." list[i] "\""]=list[i]
        }
        /^[[:space:]]*disabled services[[:space:]]*=[[:space:]]*\{/ { opened=1; next }
        /^[[:space:]]*\}[[:space:]]*$/ { closed=1; next }
        opened && !closed && $1 in names && $2=="=>" {
            if (seen[$1]++) bad=1
            if ($3=="disabled" || $3=="true") disabled[names[$1]]=1
            else if ($3!="enabled" && $3!="false") bad=1
        }
        END {
            if (!opened || !closed || bad) exit 1
            for(i=1;i<=n;i++) if (list[i] in disabled) {
                printf "%s_disabled=%s\n",group,list[i]
                found=1
            }
            if (!found) print group "_disabled=none-observed"
        }') || return 1
}
if summary_system=$(inspect_overrides system system); then
    printf '%s\n' "$summary_system"
else
    echo 'system_disabled=unavailable'
fi
if summary_gui=$(inspect_overrides "gui/$UID" gui); then
    printf '%s\n' "$summary_gui"
else
    echo 'gui_disabled=unavailable'
fi
if [ "$mode" = local ]; then
    echo 'network_test=skipped'
    exit 0
fi
# Never bypass a managed proxy or inherit a custom trust/logging environment.
# Do not print proxy settings, values, paths or service-specific exceptions.
if [ -n "${https_proxy-}${HTTPS_PROXY-}${all_proxy-}${ALL_PROXY-}${http_proxy-}${HTTP_PROXY-}" ]; then
    echo 'network_test=proxy-configured'
    exit 0
fi
if [ -n "${CURL_CA_BUNDLE-}${SSL_CERT_FILE-}${SSL_CERT_DIR-}${SSLKEYLOGFILE-}${CURL_SSL_BACKEND-}" ]; then
    echo 'network_test=custom-tls-environment'
    exit 0
fi
proxy_state=$(set -o pipefail; scutil --proxy 2>/dev/null | awk '
    NR==1 && /^<dictionary>[[:space:]]*\{[[:space:]]*$/ { present=1 }
    {
        if (closed && NF) bad=1
        if (/\{[[:space:]]*$/) ++depth
        if (/^[[:space:]]*\}[[:space:]]*$/ && --depth==0) closed=1
        if (depth<0) bad=1
    }
    /^[[:space:]]*(HTTP|HTTPS|SOCKS|ProxyAutoConfig|ProxyAutoDiscovery)Enable/ {
        if (!/Enable[[:space:]]*:[[:space:]]*[01][[:space:]]*$/) bad=1
        else if (/:[[:space:]]*1[[:space:]]*$/) active=1
    }
    END { print present && closed && !bad && !depth ? (active ? "configured" : "clear") : "unknown" }
') || proxy_state=unknown
case "$proxy_state" in
    clear) ;;
    configured) echo 'network_test=proxy-configured'; exit 0 ;;
    *) echo 'network_test=proxy-state-unknown'; exit 0 ;;
esac
# One HEAD per documented service class. No user-supplied host, credentials,
# cookies, redirects, response bodies, retries, certificate exceptions or log.
https_check() {
    local label=$1 host=$2 response code error detail server epoch now delta
    if response=$(curl --disable --head --silent --proto '=https' --max-time 8 \
        --connect-timeout 4 --output /dev/null --write-out '%{http_code} %header{date}' \
        "https://$host/" 2>/dev/null); then
        code=${response%% *}
        case "$code" in
            [1-5][0-9][0-9]) printf '%s=tls-response http=%s\n' "$label" "$code" ;;
            *) printf '%s=unknown\n' "$label"; return ;;
        esac
        if [ "$label" = reachability ]; then
            server=${response#* }
            if [[ $server =~ ^[A-Z][a-z][a-z]\,\ [0-9]{2}\ [A-Z][a-z][a-z]\ [0-9]{4}\ [0-9]{2}:[0-9]{2}:[0-9]{2}\ GMT$ ]] &&
               epoch=$(date -ju -f '%a, %d %b %Y %T GMT' "$server" +%s 2>/dev/null) &&
               now=$(date -u +%s) && [[ $epoch =~ ^[1-9][0-9]{9}$ && $now =~ ^[1-9][0-9]{9}$ ]]; then
                delta=$((now - epoch))
                if (( delta > 300 || delta < -300 )); then
                    echo 'clock_hint=check-system-time'
                else
                    echo 'clock_hint=within-five-minutes'
                fi
            else
                echo 'clock_hint=unavailable'
            fi
        fi
    else
        error=$?
        case "$error" in
            5) detail=proxy ;;
            6) detail=dns ;;
            7) detail=connection ;;
            28) detail=timeout ;;
            35|51|60|77|83|90|91) detail=tls ;;
            *) detail=unavailable ;;
        esac
        printf '%s=%s\n' "$label" "$detail"
    fi
}
https_check reachability captive.apple.com
https_check account_host idmsa.apple.com
https_check cloud_host probe.icloud.com
https_check store_host itunes.apple.com
echo 'apns_delivery=untested sign_in=untested'
