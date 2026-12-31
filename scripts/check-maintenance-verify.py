#!/usr/bin/env python3
"""Execute the actual field and digest comparisons with stub device commands."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

SCRIPT = Path(__file__).with_name('maintenance-verify.sh')
CONTROL = r'''
uname() { [[ "$*" == -s ]] && echo Darwin || echo arm64; }
sw_vers() { echo "$system_build"; }
sysctl() {
    case "$*" in
        "-n hw.memsize") echo "$memory";;
        "-n hw.pagesize") echo "$pagesize";;
        "-n kern.unixnu_sheng_build") echo "$tag_value";;
        "-n kern.unixnu_sheng_variant") echo "$variant_value";;
        "-n kern.unixnu_camera_diag") return 1;;
        "-n kern.unixnu_"*) echo PRIVATE;;
        *) exit 30;;
    esac
}
plutil() {
    [[ $1 == -extract && $3 == raw && $4 == -o && $5 == - && $6 == -- && $7 == "$reference" ]] || exit 31
    case "$2" in
        schema) echo "$schema";;
        device) echo sheng;;
        profile) echo macos-27.3-26C5035r;;
        kind) echo source;;
        ram_gb) echo 8;;
        cpu_page_bytes) echo 16384;;
        kernel_commit) echo "$reference_revision";;
        features.encoder) echo "$reference_mode";;
        features.installed.*) if [[ $2 == "$missing" ]]; then return 1; fi; echo "$digest";;
        *) exit 32;;
    esac
}
shasum() {
    [[ $1 == -a && $2 == 256 && $3 == "$tmp"/runtime/* ]] || exit 33
    if [[ $3 == *"$mismatch" ]]; then echo "000 PRIVATE"; else echo "$digest  PRIVATE"; fi
}
source "$1" "$2"
'''
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    runtime = root/'runtime'
    plugin = 'NativeAdrenoMetal.bundle/Contents/MacOS/NativeAdrenoMetal'
    installed = runtime/'Library/GPUBundles'/plugin
    mounted = runtime/'System/Library/Extensions'/plugin
    for path in ['private/var/ngpu/bin/unixnu-wpa_supplicant',
                 'Library/LaunchDaemons/org.unixnu.wifi.supplicant.plist',
                 'private/var/ngpu/etc/wifi/wpa_supplicant.conf',
                 'Library/Audio/Plug-Ins/HAL/ShengAudio.driver/Contents/MacOS/ShengAudio',
                 str(installed.relative_to(runtime))]:
        target = runtime/path
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(b'fixture')
    src = root/'extract.sh'
    text = SCRIPT.read_text()
    assert sum(line.lstrip().startswith('verify ') for line in text.splitlines()) == 5
    text = re.sub(r'(?<=[ =])/(?:System|Library|private)/', r'"$tmp"/runtime\g<0>', text)
    src.write_text(text)
    reference = root/'test record'
    reference.write_bytes(b'fake')
    tests = 0
    def check(token, *, success=False, **overrides):
        global tests
        env = dict(system_build='26C5035r', pagesize='16384', memory='7670431744',
                   tag_value='sheng/26C5035r/8gb/16k/'+'a'*40, variant_value='sheng-features/v1/encoder=0',
                   schema='2', reference_mode='false', reference_revision='a'*40, digest='f'*64,
                   mismatch='UNUSED', missing='UNUSED', reference=str(reference), tmp=folder)
        env.update(overrides)
        r = subprocess.run(['bash','-c',CONTROL,'test',src,reference],env={**os.environ,**env},
                           capture_output=True,text=True,timeout=10)
        assert (r.returncode==0)==success and token in r.stdout+r.stderr, (token,r)
        assert 'PRIVATE' not in r.stdout+r.stderr
        if success:
            assert r.stdout.count('=match\n')==5 and 'camera_diag=unavailable' in r.stdout
            assert 'pen_diag=readable' in r.stdout and 'aks_store=readable' in r.stdout
        tests+=1
    check('encoder=0',success=True)
    check('encoder=1',success=True,variant_value='sheng-features/v1/encoder=1',reference_mode='true')
    check('kernel=legacy',tag_value='PRIVATE')
    check('wrong-video-mode', reference_mode='true')
    check('wrong-profile',reference_revision='f'*40)
    check('wrong-profile',schema='1')
    check('Unexpected page',memory='12000000000')
    check('Unexpected page',pagesize='4096')
    check('Unsupported system',system_build='26C91')
    check('missing-reference',missing='features.installed.launchd')
    for path in ['unixnu-wpa_supplicant','supplicant.plist','supplicant.conf','ShengAudio','NativeAdrenoMetal']:
        check('=mismatch', mismatch=path)
    installed.unlink()
    check('metal=unavailable')
    mounted.parent.mkdir(parents=True)
    mounted.write_bytes(b'mounted')
    check('metal=match', success=True)
    installed.write_bytes(b'unmounted')
    check('metal=match', success=True, mismatch=installed.relative_to(runtime).as_posix())
    check('metal=mismatch', mismatch=mounted.relative_to(runtime).as_posix())
    # A broken or linked system bundle must never fall back to another matching copy.
    mounted.unlink()
    check('metal=unavailable')
    mounted.symlink_to(installed)
    check('metal=unavailable')
    mounted.unlink()
    for level in range(3):
        directory = mounted.parents[level]
        directory.rmdir()
        directory.symlink_to(installed.parents[level], target_is_directory=True)
        check('metal=unavailable')
        directory.unlink()
    check('metal=match', success=True)
    mounted.parents[2].symlink_to(root/'absent', target_is_directory=True)
    check('metal=unavailable')
    print(f'PASS {tests} device-side runtime and identity checks with simulated macOS commands')
