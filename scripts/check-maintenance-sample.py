#!/usr/bin/env python3
"""Run the whole read-only sampler against synthetic macOS commands."""
import os
from pathlib import Path
import subprocess

SCRIPT = Path(__file__).with_name("maintenance-sample.sh")
COMMANDS = r'''
emit() {
  printf '%s\n' "${!1}"
  if [[ " $fail " == *" $1 "* ]]; then
    echo 'PRIVATE command error' >&2
    return 1
  fi
}
uname() { [[ "$*" == -s ]] && emit platform; }
sw_vers() {
  case "$*" in
    -productVersion) emit product_version ;;
    -buildVersion) emit build_version ;;
    *) return 1 ;;
  esac
}
pmset() { [[ "$*" == '-g batt' ]] && emit pmset_data; }
sysctl() {
  case "$*" in
    '-n kern.unixnu_sheng_build') emit sheng_build ;;
    '-n kern.unixnu_charger_diag') emit charger ;;
    '-n kern.unixnu_charge_limit') emit limit ;;
    '-n kern.unixnu_aks_diag') emit aks ;;
    '-n kern.unixnu_disp_diag') emit display ;;
    *) return 1 ;;
  esac
}
pgrep() { [[ "$*" == '-x WindowServer' ]] && emit process; }
top() { [[ "$*" == '-l 16 -s 2 -pid 4821 -stats pid,cpu' ]] && emit samples; }
awk() { command "${AWK:-awk}" "$@"; }
source "$1"
'''
# Match the row names, units, signedness and packed fields in BootDiagExport.c.
CHARGER = """battery: st=4 pct=59 mv=3920 ma=83 temp=3100 fl=17 cyc=42 ans=10 to=0 ntf=1 usb=6 full=9353 design=10000 cycles=7 drop=0 refuse=0
battery-raw: cap=5900 g1=300/500 g2=290/500 temp=3100 cur=-83000 valid=ffffffff lastto=-1 temp_age_ms=1500 inhibited=0
charger: on=1 type=6 adap=7 real=6 icl=1200 max=1500 mv=5000 ma=1060 st=1 ct=1 lvl=0 fcc=2000 w=10 auth=253c1f17 lim=0 res=0 serial=PRIVATE
charger-auth: state=1 valid=abcd
charger-pd: id=PRIVATE svid=deadbeef
charger-thermal: fl=1f00007 v=40578 q=34000 c=39100 w=30700 chg=32100 usb=31000 lvl=f9900 fcc=10000/8500 sets=4/3 res=0/0 fault=24 ticks=11
other: temp=12345 pct=5 ssid=PRIVATE"""
AKS = """enabled=1 stage=3 lock_state=4 per_user_not_found=0 opens=11 refused_opens=0 calls=12 user_calls=10 overflow_calls=0 last_overflow_sel=0x0
selectors: 15:9:0x0
recent: 123:pid=4821:sel=1:in=PRIVATE"""
DISPLAY = """[disp clock] uptime_us=45000 mach_abs=234000
[sleep] stage=-1 sleeps=10 lid=0 pwr=1 will=3 woke=3 btn_stage=2 btn_irqs=10 btn_rpts=9
[backlight bl_en] gate=1 a=0xabc b=0x123 off=2 on=2 mask=0x3
[touch state] off=0 lid=0 hit=145 ref=7 palm=2 skip=0 reb=0/0 pin=1 name=PRIVATE"""
PMSET = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=PRIVATE)\t59%; charging; 1:02 remaining"
SAMPLES = "PID %CPU\n4821 781.0%\n" + "\n".join(f"4821 {i}.0" for i in range(1, 16))
CPU = "WindowServer samples=15 mean=8.00% peak=15.00%"
BUILD = "sheng/26C5035r/8gb/16k/" + "abcde01234" * 4
DEFAULTS = dict(platform="Darwin", product_version="27.3", build_version="26C5035r",
                sheng_build=BUILD, pmset_data=PMSET, charger=CHARGER, limit="0", aks=AKS, display=DISPLAY,
                process="4821", samples=SAMPLES, fail="")
checks = 0


def check(*expected, error=False, missing=(), **data):
    global checks
    result = subprocess.run(["bash", "-c", COMMANDS, "fixture", str(SCRIPT)],
                            env={**os.environ, **DEFAULTS, **data}, text=True,
                            capture_output=True, timeout=10)
    forbidden = ("PRIVATE", "4821", "253c1f17", "deadbeef", "smart_active=", "target_pct=",
                 "selectors:", "recent:", " id=", "pin=", "mask=", *missing)
    if (result.returncode != int(error) or result.stderr
            or any(word not in result.stdout for word in expected)
            or any(word in result.stdout for word in forbidden)):
        raise SystemExit(f"case {checks + 1}: expected {expected}, exit {int(error)}, "
                         f"got {result.returncode}\n{result.stdout}{result.stderr}")
    checks += 1


subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
check("macOS 27.3 (26C5035r)", "sheng_build=" + BUILD, "pmset: source=AC pct=59 state=charging", "charger_diag=ok",
      "temp_age_ms=1500 temp_status=fresh charge_inhibited=0",
      "requested_pct=60 smart_configured=1 smart_readback_nonzero=1 limit_fault=0",
      "fault=24", "requested_fcc_ma=10000 acked_fcc_ma=8500", "user_charge_limit=0",
      "aks: enabled=1", "[sleep] stage=-1", "[backlight bl_en] gate=1", "[touch state] off=0", CPU)
legacy = CHARGER.replace(" temp_age_ms=1500 inhibited=0", "")
check("sheng_build=legacy/unavailable", "charger_diag=legacy",
      "temp_age_ms=unknown temp_status=unknown charge_inhibited=unknown",
      "smart_configured=1", CPU, charger=legacy, fail="sheng_build", missing=(BUILD,))
check("sheng_build=legacy/unavailable", CPU, sheng_build="")
for tag in (BUILD[:-1], BUILD + "a", BUILD[:-1] + "A", BUILD.replace("8gb", "16gb"),
            BUILD.replace("16k", "4k"), BUILD.replace("26C5035r", "26C91"),
            "PRIVATE" + BUILD, BUILD + " PRIVATE", BUILD + "\nPRIVATE"):
    check("sheng_build=invalid", CPU, sheng_build=tag, missing=("sheng_build=sheng/",))
inhibited = CHARGER.replace("pct=59", "pct=65").replace("fl=17", "fl=13").replace("inhibited=0", "inhibited=1")
check("charge_inhibited=1", charger=inhibited)
for old, new in (("pct=65", "pct=59"), ("fl=13", "fl=17"), ("ma=83", "ma=151"),
                 ("valid=ffffffff", "valid=ffffffef"), ("253c1f17", "243c1f17")):
    check("charge_inhibited=unknown", charger=inhibited.replace(old, new))
check("charge_inhibited=unknown", charger=inhibited.replace("fl=13", "fl=11").replace("on=1", "on=0"))
check("temp_age_ms=unknown temp_status=unknown charge_inhibited=unknown",
      charger=CHARGER.replace("1500 inhibited=0", "-1 inhibited=-1"))
for age, status in ((0, "fresh"), (25000, "fresh"), (25001, "stale")):
    check(f"temp_status={status}", charger=CHARGER.replace("1500 inhibited", f"{age} inhibited"))
for unknown in ("0", "1", "-1"):
    check("pct=unknown", "temp_status=fresh charge_inhibited=unknown", "charger: on=1",
          charger=CHARGER.replace("pct=59", "pct=-1").replace("inhibited=0", "inhibited=" + unknown))
for pct in (0, 100):
    check(f"battery: st=4 pct={pct} ", charger=CHARGER.replace("pct=59", f"pct={pct}"))
for pct in (-2, 101):
    check("charger_diag=invalid", error=True, charger=CHARGER.replace("pct=59", f"pct={pct}"))
check("pct=unknown", "charge_inhibited=unknown", "temp_status=fresh",
      charger=CHARGER.replace("valid=ffffffff", "valid=fb").replace("pct=59", "pct=0"))
check("pct=59", "charge_inhibited=0", charger=CHARGER.replace("valid=ffffffff", "valid=1e0fb"))
unplugged = CHARGER.replace("fl=17", "fl=11").replace("on=1", "on=0").replace("ma=83", "ma=-83")
for age, status in ((80000, "fresh"), (80001, "stale")):
    check(f"temp_status={status}", "smart_configured=1", "charge_inhibited=0",
          charger=unplugged.replace("1500 inhibited", f"{age} inhibited"))
for old, new in (("valid=ffffffff", "valid=1f"), ("cur=-83000", "cur=0"), ("fl=17", "fl=11"),
                 ("on=1", "on=-1"), ("temp=3100 cur", "temp=3099 cur")):
    check("temp_status=fresh" if new == "cur=0" else "temp_status=unknown", charger=CHARGER.replace(old, new))
check("v=unknown", "requested_fcc_ma=22000 acked_fcc_ma=unknown",
      charger=unplugged.replace("v=40578", "v=-999999").replace("10000/8500", "22000/0"))
for flags, request, configured, readback, fault in (
        ("1f07", 0, 0, "0", 0), ("02501F07", 80, 0, "0", 1),
        ("015F0010", 95, 1, "unknown", 0), ("00000000", 0, 0, "unknown", 0)):
    check(f"requested_pct={request} smart_configured={configured} "
          f"smart_readback_nonzero={readback} limit_fault={fault}", charger=CHARGER.replace("253c1f17", flags))
for old, new in (("253c1f17", "bad_value"), ("253c1f17", "123456789"), ("253c1f17", "00ff0010"),
                 ("253c1f17", "0 auth=1"), ("inhibited=0", "inhibited=2"), ("inhibited=0", ""),
                 ("temp_age_ms=1500", ""), ("temp_age_ms=1500", "temp_age_ms=-2"),
                 ("temp_age_ms=1500", "temp_age_ms=2147483648"), ("fault=24", "fault=1/2"),
                 ("charger-thermal:", "other:"), ("10000/8500", "12/3/4"), ("pct=59", "pct=101"),
                 ("st=4", "st=0"), ("ans=10", "ans=0"), ("fl=17", "fl=10"), ("fl=17", "fl=15"),
                 ("10000/8500", "22001/-1")):
    check("charger_diag=invalid", CPU, charger=CHARGER.replace(old, new), error=True, missing=("requested_pct=",))
for limit in ("60", "95"):
    check(f"user_charge_limit={limit}", limit=limit)
for limit in ("", "59", "96", "-1", "80\nPRIVATE", "80junk"):
    check("user_charge_limit=invalid", CPU, limit=limit, error=True)
check("charger_diag=unavailable", "user_charge_limit=unavailable", "aks_diag=unavailable",
      "disp_diag=unavailable", CPU, fail="sheng_build charger limit aks display", error=True,
      missing=("requested_pct=", "aks: ", "[sleep]"))
for field, label in (("charger", "charger_diag"), ("limit", "user_charge_limit"),
                     ("aks", "aks_diag"), ("display", "disp_diag"), ("pmset_data", "pmset"),
                     ("product_version", "macOS"), ("process", "WindowServer"), ("samples", "WindowServer")):
    check(f"{label}=unavailable", error=True, fail=field)
check("pmset: source=Battery pct=59 state=discharging",
      pmset_data=PMSET.replace("AC", "Battery").replace("charging", "discharging"))
check("pmset: source=AC pct=100 state=not charging", pmset_data=PMSET.replace("59%; charging", "100%; not charging"))
attached = PMSET.split("59%;")[0] + "55%; AC attached; not charging present: true"
check("pmset: source=AC pct=55 state=not charging", pmset_data=attached)
check("pmset=invalid", error=True, pmset_data=attached.replace("AC Power", "Battery Power"))
check("pmset=invalid", error=True, pmset_data=attached.replace("true", "PRIVATE"))
check("pmset=invalid", error=True, pmset_data=PMSET.replace("59%", "101%"))
check("pmset=invalid", "macOS=invalid", CPU, pmset_data="PRIVATE\n59%; charging",
      build_version="26C5035r PRIVATE", error=True)
check("aks_diag=invalid", "disp_diag=invalid", CPU, aks="", display="no rows", error=True)
check("aks_diag=invalid", "disp_diag=invalid", CPU, aks=AKS.replace("calls=12", "calls=-1"),
      display=DISPLAY.replace("[touch state]", "[other]"), error=True)
check("aks_diag=invalid", CPU, aks=AKS.replace("stage=3", "stage=4"), error=True)
check("aks_diag=invalid", CPU, aks=AKS.replace("lock_state=4", "lock_state=8"), error=True)
check("aks_diag=invalid", "disp_diag=invalid", CPU, aks=AKS.replace("stage=3", "stage=0 stage=3"),
      display=DISPLAY + "\n" + DISPLAY, error=True)
for samples in (SAMPLES.rsplit("\n", 1)[0], SAMPLES + "\n4821 2", SAMPLES.replace(" 1.0", " PRIVATE")):
    check("WindowServer=invalid", error=True, samples=samples, missing=(CPU,))
check("WindowServer=invalid", error=True, process="4821\n123", missing=(CPU,))
print(f"PASS {checks} read-only maintenance summaries, command failures and privacy checks")
