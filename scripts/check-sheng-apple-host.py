#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Verify passive service observations with simulated macOS tools and dummy storage."""
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
probe = (root/'package/KeyStoreProbe.cpp').read_text()
script = (root/'tools/sheng-apple/services.sh').read_text()


def section(first, after):
    begin = probe.index(first)
    return probe[begin:probe.index(after, begin)]


def storage(out):
    source = section('static volatile uint32_t gAksSourceFlags;', 'bool native_aks_state_enabled(')
    source += section('static bool keybag_data_ready(', 'void native_aks_keybag_lock(')
    source += section('static void native_aks_keybag_try_load(', '\n#endif\nvoid native_aks_store_snapshot')
    source += '\n' + section('void native_aks_store_snapshot(', 'static void aks_publish(')
    source += section('size_t native_aks_device_id(', 'void native_aks_opened(')
    (out/'store.inc').write_text(source)
    exe = out/'store'
    subprocess.run(['clang++','-std=c++17','-pthread','-O1','-g','-Wall','-Wextra','-Werror',
                    '-Wno-pointer-bool-conversion','-Wno-tautological-pointer-compare',
                    '-fsanitize=address,undefined','-fno-sanitize-recover=all','-I',out,
                    root/'package/tests/aks_store_host.cpp','-o',exe],check=True)
    subprocess.run([exe],check=True,timeout=20)


def desktop(out):
    # Bind all OS observations to shell functions. Even the network option
    # exercises only the mock. No host process or actual endpoint is queried.
    prelude = r'''
uname() { if [ "$1" = -s ]; then echo Darwin; else echo arm64; fi; }
sw_vers() { echo "$BUILD"; }
route() { echo PRIVATE; return "$ROUTE"; }
ifconfig() { echo PRIVATE; return 0; }
pgrep() { if [[ "$2" = trustd ]]; then return 2; fi; [[ "$1" == -x && "$2" == apsd ]]; }
scutil() { [[ "$1" = --proxy ]] || exit 1; printf '%s\n' "$PROXY"; }
launchctl() {
    [[ "$1" = print-disabled ]] || exit 1
    case "$2" in
        system) printf '%s\n' "$JOBS"; return "$JOB_ERROR" ;;
        gui/*) printf 'disabled services = {\n  "com.apple.bird" => enabled\n}\n' ;;
        *) exit 2 ;;
    esac
}
sysctl() {
    [ "$1" = -n ] && [ "$#" -eq 2 ] || exit 122
    case "$2" in
        kern.unixnu_aks_diag) printf '%s\n' "$AKS" 'PRIVATE account sample' ;;
        kern.unixnu_aks_store) printf '%s\n' "$STORE"; return "$FAIL" ;;
        kern.unixnu_data_store) printf '%s\n' "$OVERLAY" ;;
        *) exit 123 ;;
    esac
}
date() { if [ "$1" = -ju ]; then echo 1800000000; else echo "$CLOCK"; fi; }
curl() {
    echo "$*" >> "$OBSERVED"
    if [ "$NETWORK" != 0 ]; then echo PRIVATE >&2; return "$NETWORK"; fi
    printf '%s' "$RESPONSE"
}
'''
    mock = out/'services.sh'
    mock.write_text(prelude + script)
    observed=out/'calls'
    good='version=1 policy=1 data=1 load=3 sources=1'
    def run(*args, expect=0, **overrides):
        observed.write_text('')
        environment=dict(OBSERVED=str(observed), BUILD='26C5035r', ROUTE='0',NETWORK='0', FAIL='0',
                         JOBS='disabled services = {\n  "com.apple.apsd" => disabled\n  "PRIVATE" => disabled\n}', JOB_ERROR='0',
                         RESPONSE='403 Thu, 31 Dec 2026 12:00:00 GMT',CLOCK='1800000001',PROXY='<dictionary> {\n}',
                         OVERLAY='version=1 state=2 fault=0',
                         AKS='enabled=1 stage=3 lock_state=3 refused_opens=0 calls=5 recent=PRIVATE', STORE=good)
        environment.update(overrides)
        p=subprocess.run(['/bin/bash',mock,*args],env=environment,capture_output=True,text=True,timeout=6)
        assert p.returncode==expect and 'PRIVATE' not in p.stdout+p.stderr,(p.returncode,p.stderr)
        assert 'account=verified' not in p.stdout and 'sync=verified' not in p.stdout
        calls=observed.read_text().splitlines()
        if args==('--network',) and not expect and 'network_test=' not in p.stdout:
            assert len(calls)==4
            for line,host in zip(calls,['captive.apple.com','idmsa.apple.com','probe.icloud.com','itunes.apple.com']):
                assert line.startswith('--disable --head --silent --proto =https ')
                assert line.endswith(' https://'+host+'/')
                assert all(flag not in line for flag in ['--user', '--netrc', '--cookie', '--insecure', '--location'])
        else:
            assert not calls
        return p.stdout
    local=run()
    assert 'network_test=skipped' in local and 'local_store=loaded' in local and 'identity_source=data-file' in local
    for state, name in enumerate('off blank resumed fresh refused degraded read-only not-adopted'.split()):
        assert 'data_overlay='+name in run(OVERLAY=f'version=1 state={state} fault=0')
    assert 'data_overlay=degraded' in run(OVERLAY='version=1 state=2 fault=1')
    for bad in ('', 'version=1 state=8 fault=0','version=1 state=1 state=2 fault=0','version=1 state=2 fault=0\nPRIVATE'):
        assert 'data_store=unavailable' in run(OVERLAY=bad)
    assert 'apsd=observed' in local and 'bird=not-observed' in local and 'calls=' not in local
    assert 'trustd=unavailable' in local
    assert 'system_disabled=apsd' in local and 'gui_disabled=none-observed' in local
    assert 'system_disabled=unavailable' in run(JOBS='disabled services = {')
    assert 'system_disabled=unavailable' in run(JOB_ERROR='1')
    assert 'system_disabled=apsd' not in run(JOB_ERROR='1')
    assert 'system_disabled=unavailable' in run(JOBS='disabled services = {\n "com.apple.apsd" => invalid\n}')
    assert 'aks_store=unavailable' in run(STORE=good+'\nload=2')
    assert 'unavailable' in run(FAIL='1')
    assert 'ipv4_default_route=not-observed' in run(ROUTE='1')
    for bad in ('',good+' data=1',good+' load=9',good+'=PRIVATE',good.replace('version=1','version=2'),
                good.replace('load=3','load=7'),good.replace('data=1','data=-1'),good.replace('sources=1','sources=55')):
        assert 'aks_store=unavailable' in run(STORE=bad)
    assert 'identity_source=mixed' in run(STORE=good.replace('sources=1','sources=3'))
    assert 'local_store=rejected' in run(STORE=good.replace('load=3','load=5'))
    assert 'aks_diag=unavailable' in run(AKS='enabled=1 stage=3')
    assert 'aks_diag=unavailable' in run(AKS='enabled=1 stage=3 lock_state=8 refused_opens=0')
    assert 'local_store=disabled' in run(STORE='version=1 policy=0 data=1 load=0 sources=0')
    assert 'local_store=data-not-ready' in run(STORE='version=1 policy=1 data=0 load=0 sources=0')
    assert 'aks_store=unavailable' in run(STORE=good.replace('policy=1','policy=0'))
    assert 'aks_store=unavailable' in run(STORE=good.replace('data=1','data=2'))
    for variable in ['https_proxy','HTTPS_PROXY','ALL_PROXY','all_proxy','HTTP_PROXY','http_proxy']:
        assert 'network_test=proxy-configured' in run('--network',**{variable:'PRIVATE'})
    for variable in ['CURL_CA_BUNDLE','SSL_CERT_FILE','SSL_CERT_DIR','SSLKEYLOGFILE','CURL_SSL_BACKEND']:
        assert 'network_test=custom-tls-environment' in run('--network',**{variable:'PRIVATE'})
    for key in ['HTTP','HTTPS','SOCKS','ProxyAutoConfig','ProxyAutoDiscovery']:
        assert 'network_test=proxy-configured' in run('--network',PROXY='<dictionary> {\n  '+key+'Enable : 1\n}')
    assert 'network_test=proxy-state-unknown' in run('--network',PROXY='')
    for invalid in ('<dictionary> {','<dictionary> {\nHTTPSEnable=1\n}','<dictionary> {\n}\n}'):
        assert 'network_test=proxy-state-unknown' in run('--network',PROXY=invalid)
    assert 'network_test=proxy-configured' in run('--network',PROXY='<dictionary> {\nHTTPSEnable:1\n}')
    run('--network',expect=2,BUILD='unsupported')
    run('--network','https://invalid.invalid',expect=2)
    assert 'clock_hint=within-five-minutes' in run('--network')
    assert 'clock_hint=check-system-time' in run('--network',CLOCK='1800000301')
    assert 'clock_hint=unavailable' in run('--network',RESPONSE='302 PRIVATE')
    assert 'cloud_host=unknown' in run('--network',RESPONSE='PRIVATE')
    for code,expected in [(5,'proxy'),(6,'dns'),(7,'connection'),(28,'timeout'),(35,'tls'),(60,'tls'),(2,'unavailable')]:
        assert 'store_host='+expected in run('--network',NETWORK=str(code))
    print('PASS offline service checks, legacy and incomplete telemetry, no private output, four mocked TLS endpoints')


with tempfile.TemporaryDirectory() as directory:
    out = Path(directory)
    storage(out)
    desktop(out)
