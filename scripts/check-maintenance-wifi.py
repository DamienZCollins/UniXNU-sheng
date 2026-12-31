#!/usr/bin/env python3
"""Replay synthetic macOS output. No test contacts a network or reads host Wi-Fi data."""
import os
from pathlib import Path
import subprocess
import tempfile

SCRIPT = Path(__file__).with_name("maintenance-wifi.sh")
MOCK = r'''
uname() { echo Darwin; }
sleep() { :; }
ipconfig() { [[ "$*" == "getifaddr en0" ]] && printf '%s\n' "$test_addr"; }
route() { [[ "$*" == "-n get default" ]] && echo '   interface: en0'; }
scutil() { [[ "$*" == "--dns" ]] && echo '  nameserver[0] : 192.0.2.20'; }
sysctl() {
  case "$*" in
    "-n kern.unixnu_wifi_diag")
      i=$(cat "$seqfile")
      echo $((i+1)) > "$seqfile"
      set -- $sequence
      if ((i > $#)); then i=$#; fi
      printf 'wifi: st=17 ep=110717cb mhi=21 nw_st=4 scans=86 frames=54851 beacons=0 bss=14 err=0 lines=%s notes=8\n' "${!i}"
      echo 'chans: 2g=13 5g=13(no_ir=0) 6g=0 ch149(PRIVATE)'
      echo 'scan: bss2g=2 bss5g=12 ch149_bss=5 best5g=5745MHz/-49dBm/PRIVATE'
      echo 'note: PRIVATE';;
    "-n kern.unixnu_wifi_log")
      printf '%s\n' "$ring"
      if [[ $broken == yes ]]; then echo PRIVATE >&2; return 1; fi;;
    "-n kern.unixnu_wifi_joins")
      printf '%s\n' "$history";;
    *) exit 42;;
  esac
}
script=$1; shift
source "$script"
'''
ROWS = """1 6 wifi-net: join: layout 656, ssid length 9, bssid given 0, key length 0 cipher 0
2 6 wifi-net: state op 20 S ret 22 sta 1 pending 0 res 2 rssi -46 (+0 same)
3 4 wifi-net: join finished: module result 2
4 6 wifi-net: dhcp out type 1 xid 0123abcd flags 80 to 00:11:22:33:44:55 yiaddr 192.0.2.14
5 6 wifi-net: dhcp out type 1 options PRIVATE
6 6 wifi-net: join: layout 592, profile open, bssid given 1
7 6 wifi-net: open candidates: open=3 transition=0 protected=0 owe=0 selected=any channel=149
8 6 wifi-net: join completed ms=9812 sta=6 owner=1 last=8 status=0
9 6 wifi-net: link authorized: channel 149 rssi -47
10 6 wifi-net: dhcp in type 5 router=1 dns=1 portal=1
11 6 wifi-net: link lost: reason 8
12 4 wifi-net: join refused: 802.1X unsupported
13 6 wifi-net: state op 21 G ret 0 sta 4 pending 1 res 0 rssi -53 (+0 same)
14 6 wifi-net: event 9 bytes 548 -> 12
15 6 wifi-net: join finished: module result 0"""
checks = 0


def run(*args, rows=ROWS, seq="15", addr="192.0.2.14", broken=False, status=0, history=""):
    global checks
    with tempfile.TemporaryDirectory() as td:
        seqfile = Path(td, "counter")
        seqfile.write_text("1")
        result = subprocess.run(["bash", "-c", MOCK, "mock", str(SCRIPT), *args], text=True,
                                capture_output=True, timeout=10, env=dict(os.environ, seqfile=str(seqfile), history=history,
                                    sequence=seq, test_addr=addr, ring=rows, broken="yes" if broken else "no"))
    assert result.returncode == status, (result.returncode, result.stderr, result.stdout)
    for private in ("PRIVATE", "192.0.", "00:11:", "0123abcd", "key length", "best5g"):
        assert private not in result.stdout + result.stderr
    checks += 1
    return result.stdout


def main():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    text = run()
    for token in ("scope=history-mixed-networks", "bss5g=12", "5g=13(no_ir=0)", "key_present=0",
                  "sta 1 pending 0", "join_result=timeout", "selected=any channel=149", "owner=1 last=8",
                  "channel 149 rssi -47", "portal=1", "reason 8", "802.1X unsupported", "op 21 G",
                  "event 9 bytes 548 -> 12", "system_dns=yes", "join_result=ok"):
        assert token in text, token
    assert text.count("dhcp out type 1") == 1
    assert "link-local" in run(addr="169.254.1.2")
    assert "key_present=1" in run(rows=ROWS.replace("key length 0", "key length 8"))
    assert "events=unavailable" in run(broken=True, status=1)
    assert "driver=unavailable" in run(seq="PRIVATE", status=1)
    assert "scope=new-events" in run("--watch", "1")
    retained = ("join-v1 records=6 dropped=2\n0 1 656 0 1 0\n110 3 3 1 4 0\n10210 5 3 1 5 0\n"
                "20555 6 0 6 149 1\n20556 8 0 5 7 0\n20 1 1 3 PRIVATE 0")
    timeline = run(history=retained)
    assert "request layout=656 profile=0 fixed=1" in timeline
    assert "cancelled sta=3 owner=1 operation=5 status=0" in timeline
    assert "dhcp out=0 type=5 option_bits=7" in timeline
    assert timeline.count("history_ms=") == 5
    assert "history_ms=" not in run("--watch", "1", history=retained)
    assert "history_ms=" not in run(history=retained.replace("records=6", "records=644"))
    assert "history_ms=" not in run(history=retained.replace("join-v1", "PRIVATE"))
    assert "t_ms=" not in run("--watch", "1")
    recent = run("--watch", "2", seq="13 13 13 15 15")
    assert recent.count("t_ms=") == 2 and "join_result=ok" in recent and "join_result=timeout" not in recent
    recent = run("--watch", "1", seq="14 14 14 15 15", rows=ROWS+"\nPRIVATE")
    assert recent.count("t_ms=") == 1 and "join_result=ok" in recent
    assert "counter-reset" in run("--watch", "1", seq="15 15 15 3 3")
    assert "ring-wrapped" in run("--watch", "1", seq="15 15 15 529 529")
    assert "gap=busy" in run(seq="0 1 2 3 4 5 6 7 8", status=1)
    for row in ("1 6 wifi-net: join finished: module result 2 PRIVATE", "6 5 wifi-net: link lost: reason -8 PRIVATE",
                "20 4 wifi-net: join refused: PRIVATE", "1 6 wifi-net: dhcp out type 4 options PRIVATE",
                "1 6 wifi-net: state op 20 S ret PRIVATE", "PRIVATE 6 wifi-net: join finished: module result 0"):
        assert "t_ms=" not in run(rows=row)
    for args in (("--watch", "181"), ("--watch", "0"), ("--watch", "01"), ("--watch", "-5"),
                 ("--watch", "1+1"), ("--watch", "PRIVATE"), ("--watch",), ("--join", "1")):
        run(*args, status=2)
    print(f"PASS {checks} Wi-Fi replay, redaction, history and live window cases")


if __name__ == "__main__":
    main()
