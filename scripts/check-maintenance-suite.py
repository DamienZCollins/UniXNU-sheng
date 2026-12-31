#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the 8 GiB board maintenance regression on Linux. No target build or device."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
BASE = 'd08f67e108e3a123ad42b42c308fbc417da20951'
CHECKS = """
adsp-host aks-diag-export-host ath12k-exports audio-client-host audio-command-host
audio-enhancement-host audio-lifecycle-host audio-mic-host audio-stock-host audio-stream-host
audioreach-host backlight-curve-host battery-host bluetooth-coex-host bluetooth-platform
bluetooth-shared boot-log-host boot-log-prev-host boot-progress-host boot-watchdog-policy
charge-thermal-host companion-pins cpufreq-snapshot-host cs35l43-host devauth-host
display-standby-host dpu9-backend-host dpu9-planar-host dpu9-video-diag-host dt-miss-export-host
fingerprint-db-host fingerprint-host fp-calls-export-host geni-i2c-host gpr-host
gpu-dcvs-policy-host gpu-power-host keyboard-cover-host keyboard-link-host keyboard-service-host
keyboard-trace-host led-host lid-clamshell-host log-formats maintenance-boot
maintenance-diag maintenance-sample maintenance-slots maintenance-verify maintenance-wifi
mhi-boot-host panel-power-host panel-rate-host plane-diag-host pmic-queue-host
power-policy-host qcom-iris-encoder-optin qrtr-host qsh-als-host sensors-fastrpc-host
sheng-apple-host sheng-camera-host sheng-compute-host sheng-desk-host sheng-display-override
sheng-dp-host sheng-dp-pipe-host sheng-dpu9-frontend-host sheng-dts-fetch sheng-frame-timing
sheng-linux-host sheng-pen-host sheng-pen-service-host sheng-power-host sheng-recovery
sheng-release sheng-rm-host sheng-rotation-host sheng-sleep-callbacks-host sheng-sleep-host
sheng-slot-observer-host sheng-slot-repair sheng-slots sheng-telemetry-host sheng-torch-host
sheng-trial sheng-usb-host thermal-level-host thermal-policy-host touch-diag-export-host
touch-host touch-lid-host touch-wake-host video-platform vt-surface-cache-host
wcn-power wifi-association wifi-awdl-host wifi-awdl-resume-host wifi-control
wifi-dma wifi-eap-host wifi-firmware wifi-join-scan-host wifi-link-host
wifi-log-export-host wifi-rx wifi-scan-host wifi-scan-policy-host wifi-scan-result-host
wifi-worker-host wn8030-host
""".split()


def git(repo, *args):
    return subprocess.check_output(['git','-C',repo,*args])


def stage(checkout, dest):
    """Copy tracked inputs only. Generated sources and binaries stay in the temporary tree."""
    names=git(checkout,'ls-files','--recurse-submodules','-z').split(b'\0')
    for item in names:
        if not item:
            continue
        rel = Path(os.fsdecode(item))
        source=checkout/rel
        if rel.is_absolute() or '..' in rel.parts or source.is_symlink() or not source.is_file():
            raise ValueError('Unexpected tracked input. Check recursive submodules')
        output=dest/rel
        output.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,output)
        output.chmod(0o700 if source.stat().st_mode & 0o111 else 0o600)


def firmware(src,dest):
    radio=json.loads((dest/'firmware/wcn7850/manifest.json').read_bytes())['files']
    expected={'wcn7850/'+name:value['sha256'] for name,value in radio.items()}
    for row in (dest/'proprietary-files.txt').read_text().splitlines():
        if row.startswith(('novatek/novatek_nt36532_n81a_fw_csot.bin|','nanosic/MCU_Upgrade.bin|')):
            name,digest=row.split('|')
            expected[name]=digest
    if len(expected)!=6:
        raise ValueError('Expected six pinned firmware inputs')
    for name,digest in expected.items():
        source=src/name
        if source.is_symlink() or not source.is_file() or source.stat().st_size>16*1024**2:
            raise ValueError('Missing or invalid firmware')
        data=source.read_bytes()
        if hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError('Unexpected firmware digest')
        entry=dest/('firmware' if name.startswith('wcn7850/') else '.cache/firmware')/name
        entry.parent.mkdir(parents=True,exist_ok=True)
        with entry.open('xb') as handle:
            handle.write(data)


def run_suite(args, work):
    core,soc,uefi=[p.resolve(strict=True) for p in (args.core,args.soc,args.uefi)]
    pins=tomllib.loads((ROOT/'configs/companion-pins.toml').read_text())['companion']
    feed=tomllib.loads((ROOT/'feeds.toml').read_text())['source']
    for tree,rev in ((core,pins['unixnu']['commit']),(uefi,pins['uefi']['commit']),
                     (soc,next(row['commit'] for row in feed if row['name']=='sm8550'))):
        if git(tree,'rev-parse','HEAD').decode().strip()!=rev:
            raise ValueError('Unexpected companion commit')
    for name,source in [('UniXNU',core),('UniXNU-sm8550-common',soc),('uefi-sheng',uefi),
                        ('macos/drivers/ArmCpu',core/'drivers/ArmCpu'),
                        ('macos/kits/Sm8550Platform',soc/'kits/Sm8550Platform')]:
        target=work/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.symlink_to(source,target_is_directory=True)
    device=work/'UniXNU-sheng'
    stage(ROOT,device)
    (device/'build').mkdir(exist_ok=True)
    (work/'upstream-board.toml').write_bytes(git(ROOT,'show',BASE+':board.toml'))
    options={
        'sheng-dp-pipe-host':['--with-usb'],
        'sheng-sleep-host':['--armcpu',core/'drivers/ArmCpu','--arm64e-syntax'],
        'sheng-camera-host':['--arm64e-syntax'],
        'video-platform':['--tree',work/'macos'],
        'sheng-dp-host':['--gop',core/'drivers/GopFramebuffer'],
        'touch-host':['--spi',core/'drivers/QcomGeniSpi'],
        'dpu9-backend-host':['--gop',core/'drivers/GopFramebuffer','--kit',soc/'kits/Sm8550Platform'],
        'sheng-torch-host':['--references',args.board_sources.resolve(strict=True)],
        'sheng-dpu9-frontend-host':['--kit',soc/'kits/Sm8550Platform'],
        'aks-diag-export-host':['--upstream-board',work/'upstream-board.toml'],
        'bluetooth-shared':['--tree',work/'macos'],
        'qcom-iris-encoder-optin':['--stack',args.iris_sources.resolve(strict=True)],
    }
    for case in ('wifi-eap-host','wifi-join-scan-host'):
        options[case]=['--supplicant-archive',args.supplicant_archive.resolve(strict=True)]
    if args.firmware:
        firmware(args.firmware,device)
    else:
        options['wifi-firmware']=['--vfs-only']
        print('Firmware coverage reduced. No touch, keyboard or wireless binary input.')
    # Exercise the same temporary directory aliasing as Darwin /var.
    (work/'private').mkdir()
    (work/'var').symlink_to(work/'private',target_is_directory=True)
    env=dict(os.environ,CC='clang',CXX='clang++',PYTHONDONTWRITEBYTECODE='1',
             CPLUS_INCLUDE_PATH=str(core/'drivers/Adreno740'),TMPDIR=str(work/'var'))
    if len(CHECKS)!=len(set(CHECKS)) or not set(options)<=set(CHECKS):
        raise ValueError('Duplicate test or unknown option target')

    def one(case):
        cmd=[sys.executable,'-B','scripts/check-'+case+'.py',*options.get(case,[])]
        try:
            cp=subprocess.run(cmd,env=env,cwd=device,stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=420)
            status=cp.returncode
            result=cp.stdout
        except subprocess.TimeoutExpired as exc:
            status=124
            result=exc.stdout or b''
        if args.results:
            (args.results/(case+'.txt')).write_bytes(result)
        if status:
            print(result[-1200:].decode('utf-8','replace'),file=sys.stderr,flush=True)
        print('FAIL' if status else 'PASS',case,flush=True)
        return case,status

    with ThreadPoolExecutor(args.jobs) as pool:
        results=dict(pool.map(one,CHECKS))
    if args.results:
        (args.results/'summary.json').write_text(json.dumps(dict(
            reference=BASE,device_head=git(ROOT,'rev-parse','HEAD').decode().strip(),
            external_firmware=bool(args.firmware),hardware_verified=False,
            results=results),indent=2)+'\n')
    print('Passed',list(results.values()).count(0),'/',len(results))
    return int(any(results.values()))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('core','uefi','soc','board-sources','iris-sources','supplicant-archive'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--firmware',type=Path,help='Private root containing novatek, nanosic and wcn7850')
    parser.add_argument('--results',type=Path,help='New local log folder outside the checkout')
    parser.add_argument('--jobs',type=int,choices=range(1,9),default=4)
    options=parser.parse_args()
    if sys.platform!='linux':
        parser.error('Use a Linux host with Clang and sanitizers')
    if options.results:
        if options.results.resolve().is_relative_to(ROOT):
            parser.error('Keep logs outside the checkout')
        options.results.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix='sheng-host-') as directory:
        sys.exit(run_suite(options,Path(directory)))
