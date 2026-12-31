#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline native EAP adapter checks. No product build, client, socket or radio."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'scripts'))
from sheng_wifi_join import stage_kernel, stage_supplicant
import sheng_wifi_eap as eap

kit = root / 'package'
module = root / 'drivers/Ath12kWifi'


def section(text, first, following):
    start = text.index(first)
    return text[start:text.index(following, start)]


def function(text, signature):
    return section(text, signature, '\n}') + '\n}\n'


def rejected(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError('expected rejection')


def staging(out):
    kernel, user = out / 'kernel', out / 'user'
    paths = stage_kernel(module, kernel, eap_kit=kit)
    user.mkdir()
    stage_supplicant(module, user, enterprise=True)
    for name, digest in eap.STAGED_SHA256.items():
        if name == 'userspace/driver_sheng.c':
            path = user / 'userspace/eap/driver_sheng.c'
        elif name.startswith(('userspace/', 'tools/')):
            path = user / name
        else:
            path = kernel / Path(name).name
        assert not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest() == digest, name
    assert (kernel / 'nw_control.h').read_bytes() == (user / 'include/nw_control.h').read_bytes()
    assert (user / 'userspace/supplicant.config').samefile(module / 'userspace/supplicant.config')
    assert (user / 'userspace/driver_sheng.c').samefile(module / 'userspace/driver_sheng.c')
    assert '"src/drivers/driver_sheng.c": "userspace/eap/driver_sheng.c"' in (
        user / 'tools/prepare-supplicant.py').read_text()
    assert not (user / 'out').exists() and paths['src/nw_control_wire.c'].parent == kernel
    assert 'CONFIG_IEEE8021X_EAPOL=y' not in (user / 'userspace/supplicant.config').read_text()
    build = (root / 'scripts/build-ath12k-wifi.py').read_text()
    for name in ('connect_enterprise', 'set_pmk', 'external_eap_active', 'external_eap_session'):
        assert repr('_nw_wifi_' + name) in build
    assert "eap_kit=kit" in build and 'enterprise=True' in (root / 'scripts/build-wifi-userspace.py').read_text()
    # Reject a stale base, unreviewed local overlay, modified expected result
    # and a linked output before touching any component or existing source.
    stale = out / 'stale'
    for name in [*eap.BASE_SHA256, 'tools/source-lock.json']:
        (stale / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(module / name, stale / name)
    (stale / 'userspace/driver_sheng.c').write_bytes(b'changed\n')
    rejected(lambda: stage_kernel(stale, out / 'invalid', eap_kit=kit))
    assert not (out / 'invalid').exists()
    altered = out / 'altered'
    shutil.copytree(kit / 'wifi', altered / 'wifi')
    shutil.copyfile(kit / 'WifiJoinScanCfg.inc', altered / 'WifiJoinScanCfg.inc')
    (altered / 'wifi/ShengWifiEap.h').write_bytes(b'changed\n')
    rejected(lambda: stage_kernel(module, out / 'invalid', eap_kit=altered))
    name = 'src/nw_mainline.c'
    digest = eap.STAGED_SHA256[name]
    try:
        eap.STAGED_SHA256[name] = '0' * 64
        rejected(lambda: stage_kernel(module, out / 'invalid', eap_kit=kit))
    finally:
        eap.STAGED_SHA256[name] = digest
    linked = out / 'linked'
    linked.mkdir()
    (linked / 'nw_control.h').symlink_to(stale / 'include/nw_control.h')
    rejected(lambda: stage_kernel(module, linked, eap_kit=kit))
    assert (stale / 'include/nw_control.h').read_bytes() == (module / 'include/nw_control.h').read_bytes()
    print('PASS fixed OPEN inputs, native overlay, staged hashes, codec, exports and private outputs', flush=True)
    return kernel, user


def fragments(out, kernel, user):
    station = (kernel / 'nw_mainline.c').read_text()
    cfg = (kernel / 'nw_cfg80211_control.c').read_text()
    driver = (user / 'userspace/eap/driver_sheng.c').read_text()
    frontend = (user / 'userspace/nw_supplicant_frontend.c').read_text()
    # Keep the real station, queue and callback code, omitting radio operations.
    (out / 'station.inc').write_text(
        section(station, 'struct ui_request {', 'static struct { bool pending, enabled;') +
        section(station, 'struct tx_slot {', 'static struct tx_slot *tx_ring;') +
        section(station, 'static void clear_connection(unsigned state);', 'static int input(') +
        function(station, 'static void clear_connection(unsigned state) {') +
        function(station, 'int nw_wifi_connect(') +
        function(station, 'void nw_wifi_disconnect(') +
        function(station, 'int nw_wifi_teardown_pending(') +
        section(station, '#include "ShengWifiEapTx.inc"', 'int nw_wifi_tx(const u8') +
        function(station, 'int nw_wifi_tx_packet_ex('))
    (out / 'event.inc').write_text(
        section(station, 'static void event(unsigned operation', '  struct net_device *dev = nw_cfg80211_primary();') +
        '  uint32_t value; size_t length;\n' +
        section(station, '  lx_shared_spin_lock(&boundary_lock);\n  if (radio.pending || ui.operation',
                '  case NW_CONTROL_REPORT_RESULT:') +
        '  }\n  sync_p2p_coex_locked();\n  lx_shared_spin_unlock(&boundary_lock);\n}\n')
    (out / 'control.inc').write_text(
        function(cfg, 'int nw_cfg80211_event_begin(') + function(cfg, 'int nw_cfg80211_event_send('))
    (out / 'port.inc').write_text(section(cfg, '  case NW_CONTROL_SET_PORT: {', '  case NW_CONTROL_TX_EAPOL:'))
    (out / 'encode.inc').write_text(section(station, 'result = nw_control_put(&b, NW_CONTROL_ATTR_SSID, pending.ssid,', '\n      }'))
    assert 'item.epoch == epoch' in function(station, 'static void transmit(void) {')
    assert 'sheng_eap_authorize(request)' in (out / 'port.inc').read_text()
    assert 'if (!result && sheng_eap_cfg.target.session) sheng_eap_record_key(request);' in cfg
    assert 'sheng_eap_key_request(' in function(cfg, 'static int set_key(')
    assert 'sheng_eap_bss(' in function(cfg, 'static struct cfg80211_bss *find_bss(')
    for signature in ('static int authenticate(', 'static int associate('):
        assert 'find_bss(rdev, request)' in function(cfg, signature)
    assert 'sheng_wifi_eap_hint(' not in (kernel / 'ShengWifiEapCfg.inc').read_text()
    assert 'sheng_eap_match_ies(t, ies->data, ies->len, 0)' in (kernel / 'ShengWifiEapCfg.inc').read_text()
    assert 'sheng_eap_associate(' in function(cfg, 'static int associate(')
    assert 'sheng_eap_receive(' in function(cfg, 'bool cfg80211_rx_control_port(')
    assert 'status.state == NW_STA_UP' in function(station, 'static int input(')
    assert 'sheng_eap_reset(driver);' in function(driver, 'static void sheng_event(')
    assert 'sheng_port(' not in function(driver, 'static int sheng_operstate(')
    assert 'if (!external && !password_length) supplicant->wpa_proto = 0;' in frontend
    (out / 'profile.inc').write_text(function(frontend, 'static int join('))
    (out / 'client.inc').write_text(function(driver, 'static int sheng_port('))
    return driver, frontend


def upstream(archive, out, user, driver, frontend):
    # Type-check adapter fragments with the exact 2.12 declarations and no
    # code generation. Never run the project's prepare/build commands.
    spec = json.loads((module / 'tools/source-lock.json').read_text())['supplicant']
    if hashlib.sha256(archive.read_bytes()).hexdigest() != spec['sha256']:
        raise ValueError('Unexpected supplicant archive')
    include = out / 'pinned'
    with tarfile.open(archive) as package:
        for entry in package:
            name = Path(entry.name).relative_to(spec['directory'])
            if not entry.isfile() or name.suffix != '.h':
                continue
            if '..' in name.parts or name.is_absolute():
                raise ValueError('Invalid archive path')
            path = include / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(package.extractfile(entry).read())
        core = package.extractfile(spec['directory'] + '/wpa_supplicant/wpa_supplicant.c').read().decode()
        rsn = package.extractfile(spec['directory'] + '/src/rsn_supp/wpa.c').read().decode()
    state = function(core, 'void wpa_supplicant_set_state(')
    assert state.index('wpa_drv_set_supp_port(wpa_s, 1);') < state.index('wpa_s->wpa_state = state;')
    assert '#ifndef IEEE8021X_EAPOL\n\t\twpa_drv_set_supp_port(wpa_s, 1);' in state
    assert 'pmksa_cache_add(' in function(rsn, 'void wpa_sm_set_pmk(')
    assert 'wpa_sm_set_state(sm, WPA_GROUP_HANDSHAKE);' in rsn
    flags = ['clang', '-x', 'c', '-std=gnu11', '-fsyntax-only', '-Wall',
             '-Werror=implicit-function-declaration', '-Werror=incompatible-pointer-types',
             '-Wno-unused-function', '-Wno-undefined-internal', '-DCONFIG_SAE', '-DCONFIG_SME',
             '-DCONFIG_DRIVER_SHENG', '-DCONFIG_CTRL_IFACE', '-DCONFIG_IEEE80211W',
             '-I', user / 'include', '-I', user / 'userspace',
             '-I', include / 'wpa_supplicant', '-I', include / 'src', '-I', include / 'src/utils',
             '-I', include / 'src/drivers', '-']
    # Declarations replace the transport, scan and SME entry points.
    prefixes = ('static int sheng_rpc(', 'static int sheng_begin(', 'static int sheng_invalid(',
                'static const u8 *sheng_span(', 'static u32 sheng_value(', 'static int sheng_u32(',
                'static void sheng_abort_scan(', 'void nw_sheng_report_auth_failure(',
                'void nw_sheng_report_request_failure(')
    types = driver[:driver.index('static void sheng_abort_scan(')]
    for sig in prefixes:
        types += section(driver, sig, '\n{') + ';\n'
    types += '#include "ShengWifiEapClient.h"\n'
    for sig in ('static int sheng_authenticate(', 'static int sheng_associate(', 'static int sheng_set_key(',
                'static int sheng_port(', 'static int sheng_eapol(', 'static void sheng_event('):
        types += function(driver, sig)
    subprocess.run(flags, input=types, text=True, check=True)
    types = frontend[:frontend.index('static int command(')]
    types += section(frontend, 'static int command(', '\n{') + ';\n'
    types += section(frontend, 'static int fixed_command(', '\n{') + ';\n'
    types += '#include "ShengWifiEapFrontend.h"\n' + function(frontend, 'static int join(')
    subprocess.run(flags, input=types, text=True, check=True)
    print('PASS pinned 2.12 callback declarations, RSN state, PMKSA and port ordering', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--supplicant-archive', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix='sheng-eap-check-') as tmp:
        out = Path(tmp).resolve()
        kernel, user = staging(out)
        driver, frontend = fragments(out, kernel, user)
        archive = args.supplicant_archive or module / 'deps/wpa_supplicant-2.12.tar.gz'
        if args.supplicant_archive or archive.is_file():
            upstream(archive, out, user, driver, frontend)
        else:
            print('SKIP optional 2.12 declarations (provide --supplicant-archive)', flush=True)
        resources = Path(subprocess.check_output(['clang', '-print-resource-dir'], text=True).strip())
        for cc, lang, std in [('clang', 'c', 'gnu11'), ('clang++', 'c++', 'c++17')]:
            subprocess.run([cc, '-x', lang, '-std=' + std, '-ffreestanding', '-fsyntax-only',
                            '-nostdinc', '-isystem', module / 'shim/libc', '-isystem', resources / 'include',
                            '-I', kernel, '-I', kit, '-Wall', '-Wextra', '-Werror', '-'],
                           input='#include "wifi/ShengWifiEap.h"\n#include "ShengWifiEapProtocol.h"\n',
                           text=True, check=True)
        (out / 'rsn_supp').mkdir()
        (out / 'rsn_supp/wpa.h').write_text('/* The model supplies a synthetic peer. */\n')
        for stem in ('wifi_eap_host', 'wifi_eap_client_host'):
            subprocess.run(['clang', '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                            '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', out,
                            '-I', kernel, '-I', user / 'userspace', '-I', module / 'include', '-I', kit,
                            kit / 'tests' / (stem + '.c'), kernel / 'nw_control_wire.c', '-o', out / stem],
                           check=True)
            subprocess.run([out / stem], check=True, timeout=15)


if __name__ == '__main__':
    main()
