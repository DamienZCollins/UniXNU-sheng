#!/usr/bin/env python3
"""Offline regression for the sheng OPEN station, cfg80211 and native adapter."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'scripts'))
from sheng_wifi_join import SOURCE_SHA256, stage_kernel, stage_supplicant

module = root / 'drivers/Ath12kWifi'
kit = root / 'package'


def section(text, first, following):
    start = text.index(first)
    return text[start:text.index(following, start)]


def function(text, signature):
    return section(text, signature, '\n}') + '\n}\n'


def staging_routes(out):
    """Exercise only source selection, without a toolchain, make or codesign."""
    tree = out / 'tree'
    (tree / 'kits').mkdir(parents=True)
    (tree / 'kits/sheng').symlink_to(kit, target_is_directory=True)
    kernel = (root / 'scripts/build-ath12k-wifi.py').read_text()
    selector = section(kernel, 'join_sources = {}', "subprocess.run(['bash'") + section(
        kernel, "trees = {'ath12k':", 'def build(job):')
    for target, build in [('macosx', '26C5035r'), ('ios', '24A446')]:
        env = dict(UNIXNU_XNU_TARGET=target, UNIXNU_IPSW_BUILD=build)
        ns = dict(__file__=str(tree / 'scripts/build-ath12k-wifi.py'), os=SimpleNamespace(environ=env),
                  Path=Path, module=module, out=out / 'targets' / target)
        exec(selector, ns)
        selected = [(src, extra) for src, _, extra in ns['jobs'] if src.name in {
            'nw_mainline.c', 'nw_cfg80211_control.c'}]
        assert len(selected) == 2
        for src, extra in selected:
            if target == 'macosx':
                assert src.parent == ns['out'] / 'sheng-join' and src.is_file()
                assert extra[-2:] == ['-iquote', str(tree / 'kits/sheng')]
            else:
                assert src.parent == module / 'src'
    # Simulate only the target-specific source handoff. The returned bytes
    # identify the selected adapter instead of an executable.
    user = (root / 'scripts/build-wifi-userspace.py').read_text()
    selected = section(user, 'macos = args.target ==', 'binary.chmod(')
    def capture(args, check):
        assert check and args[2:] == ['--target', 'macos']
        builder = args[1].parents[1]
        assert builder.parent == out and not (builder / 'out').exists()
        assert (builder / 'userspace/supplicant.config').samefile(module / 'userspace/supplicant.config')
        assert (builder / 'userspace/driver_sheng.c').samefile(module / 'userspace/driver_sheng.c')
        product = builder / 'out/wpa-macos'
        (product / 'bin').mkdir(parents=True)
        (product / 'bin/wpa_supplicant').write_bytes((builder / 'userspace/nw_supplicant_frontend.c').read_bytes())
        (product / 'report.json').write_text('{"fixture": true}')
    ns = dict(args=SimpleNamespace(target='macos27'), component=module, out=out, sys=sys, Path=Path,
              subprocess=SimpleNamespace(run=capture), tempfile=tempfile, shutil=shutil, json=json)
    exec(selected, ns)
    assert ns['supplicant']['fixture'] and not ns['builder'].exists()
    assert 'supplicant->wpa_proto = 0;' in ns['binary'].read_text()
    print('PASS assembled macOS/unchanged iOS source selection, private adapter, config and product handoff', flush=True)


def upstream(archive, out):
    """Read only pinned source excerpts. No fetch, upstream build or device."""
    spec = json.loads((module / 'tools/source-lock.json').read_text())['supplicant']
    if hashlib.sha256(archive.read_bytes()).hexdigest() != spec['sha256']:
        raise ValueError('Unexpected wpa_supplicant archive')
    with tarfile.open(archive) as files:
        base = spec['directory'] + '/wpa_supplicant/'
        units = {m.name[len(base):]: files.extractfile(m).read().decode(errors='replace')
                 for m in files if m.name.startswith(base) and m.name.endswith(('.c', '.h'))}
        common = files.extractfile(spec['directory'] + '/src/common/wpa_common.c').read().decode()
    core, events, sme = (units[name] for name in ('wpa_supplicant.c', 'events.c', 'sme.c'))
    # No additional wpa_proto assignments in the removal, deauthentication,
    # disconnect, selection and SME paths of 2.12. Audit all writes, including
    # the non-SME association code which DOES explicitly clear wpa_proto.
    writes = sorted((name, n) for name, text in units.items() for n, line in enumerate(text.splitlines(), 1)
                    if re.search(r'->wpa_proto\s*[-+|&^]?=(?!=)', line))
    assert writes == [('events.c', 3311)] + [('wpa_supplicant.c', n) for n in (1962, 1981, 4031, 4057, 4062)], writes
    assert 'sme_authenticate(wpa_s, bss, ssid);\n\t\treturn;' in function(core, 'void wpa_supplicant_associate(')
    assert 'sme_send_authentication(wpa_s, cwork->bss, cwork->ssid, 1);' in sme
    assert 'wpa_supplicant_set_non_wpa_policy(wpa_s, ssid);' in sme
    assert 'params.wpa_proto = wpa_s->wpa_proto;' in sme
    akm = function(common, 'u32 wpa_akm_to_suite(')
    assert 'WPA_KEY_MGMT_NONE' not in akm and akm.endswith('\treturn 0;\n}\n')
    completed = section(
        events[events.index('wpa_s->eapol_received = 0;', events.index('802.1X::portControl = Auto')):],
        'if (wpa_s->key_mgmt == WPA_KEY_MGMT_NONE', '} else if (!ft_completed)')
    assert 'wpa_supplicant_set_state(wpa_s, WPA_COMPLETED);' in completed
    assert '#ifndef IEEE8021X_EAPOL\n\t\twpa_drv_set_supp_port(wpa_s, 1);' in core
    assert 'CONFIG_IEEE8021X_EAPOL=y' not in (module / 'userspace/supplicant.config').read_text()
    # Actual upstream functions run on one in-memory interface, with only
    # unrelated timers, EAPOL, notifications and device operations stubbed.
    paths = [function(sme, 'void sme_clear_on_disassoc('), function(events, 'void wpa_supplicant_mark_disassoc(')]
    paths += [function(core, sig) for sig in (
        'static void wpa_supplicant_clear_connection(', 'void wpa_supplicant_deauthenticate(',
        'int wpa_supplicant_remove_all_networks(', 'void wpa_supplicant_select_network(',
        'void wpa_supplicant_set_non_wpa_policy(')]
    (out / 'upstream.inc').write_text(''.join(paths))
    (out / 'assoc_params.inc').write_text(section(sme, 'params.pairwise_suite = wpa_s->pairwise_cipher;',
                                                   '#ifdef CONFIG_HT_OVERRIDES'))
    (out / 'completed.inc').write_text(completed + '}\n')
    (out / 'authorize.inc').write_text(section(core, 'wpa_drv_set_operstate(wpa_s, 1);',
                                               'wpa_s->after_wps = 0;'))


def stage(out):
    paths = stage_kernel(module, out / 'kernel')
    userspace = out / 'adapter'
    userspace.mkdir()
    stage_supplicant(module, userspace)
    station = paths['src/nw_mainline.c'].read_text()
    cfg = paths['src/nw_cfg80211_control.c'].read_text()
    driver = (userspace / 'userspace/driver_sheng.c').read_text()
    assert '#include "WifiJoinScanCfg.inc"' in cfg and '#include "WifiJoinScan.h"' in station
    assert (userspace / 'tools/build-supplicant.py').resolve().is_relative_to(userspace)
    assert not (userspace / 'out').exists()
    for name, digest in SOURCE_SHA256.items():
        assert hashlib.sha256((module / name).read_bytes()).hexdigest() == digest
    for path in ('userspace/nw_supplicant_frontend.c', 'src/nw_mainline.c', 'src/nw_cfg80211_control.c'):
        assert (module / path).read_bytes() != ((userspace / path) if path.startswith('userspace') else paths[path]).read_bytes()
    (out / 'station.inc').write_text(
        section(station, 'struct ui_request {', 'static struct { bool pending, enabled;') +
        function(station, 'int nw_wifi_connect(') +
        section(station, 'static void event(unsigned operation', '  struct net_device *dev = nw_cfg80211_primary();') +
        '  uint32_t value; size_t length;\n' +
        section(station, '  lx_shared_spin_lock(&boundary_lock);\n  if (radio.pending || ui.operation',
                '  case NW_CONTROL_DISCONNECTED:') +
        '  }\n  sync_p2p_coex_locked();\n  lx_shared_spin_unlock(&boundary_lock);\n}\n')
    (out / 'encode.inc').write_text(section(station, 'result = nw_control_put(&b, NW_CONTROL_ATTR_SSID, pending.ssid,', '\n      }'))
    (out / 'control.inc').write_text(
        function(cfg, 'int nw_cfg80211_event_begin(') + function(cfg, 'int nw_cfg80211_event_send(') +
        section(cfg, 'static const u8 *span(', 'static int snapshot_build(') +
        section(cfg, 'static struct cfg80211_bss *find_bss(', 'static int set_key(') +
        function((module / 'src/nw_cfg80211_control.c').read_text(),
                 'static int associate(').replace('int associate(', 'int previous_associate('))
    (out / 'port.inc').write_text(section(cfg, '  case NW_CONTROL_SET_PORT: {', '  case NW_CONTROL_TX_EAPOL:'))
    frontend = 'userspace/nw_supplicant_frontend.c'
    (out / 'frontend.inc').write_text(
        function((module / frontend).read_text(), 'static int join(').replace('int join(', 'int previous_join(') +
        function((userspace / frontend).read_text(), 'static int join('))
    (out / 'driver.inc').write_text(function(driver, 'static int sheng_u32(') +
                                    function(driver, 'static int sheng_scan(') +
                                    function(driver, 'static int sheng_associate(') +
                                    function(driver, 'static int sheng_port('))
    # A changed source must fail before any replacement is staged.
    stale = out / 'stale'
    (stale / 'tools').mkdir(parents=True)
    (stale / 'tools/source-lock.json').write_bytes((module / 'tools/source-lock.json').read_bytes())
    (stale / 'src').mkdir()
    (stale / 'src/nw_mainline.c').write_bytes((module / 'src/nw_mainline.c').read_bytes() + b' ')
    try:
        stage_kernel(stale, out / 'unexpected')
    except ValueError as exc:
        assert 'nw_mainline.c' in str(exc)
    else:
        raise AssertionError('unreviewed driver accepted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--supplicant-archive', type=Path,
                        help='Also exercise disconnect, profile selection and NONE policy from the local 2.12 archive')
    args = parser.parse_args()
    archive = args.supplicant_archive or module / 'deps/wpa_supplicant-2.12.tar.gz'
    with TemporaryDirectory() as tmp:
        # Darwin typically reaches temp directories through /var -> /private/var.
        # Match the real paths used by the source selectors and containment tests.
        out = Path(tmp).resolve()
        stage(out)
        staging_routes(out)
        flags = []
        if args.supplicant_archive or archive.is_file():
            upstream(archive, out)
            flags.append('-DSHENG_PINNED_SME=1')
        else:
            print('SKIP upstream SME excerpts (supply --supplicant-archive for the pinned release)', flush=True)
        binary = out / 'join-test'
        resources = subprocess.check_output(['clang', '-print-resource-dir'], text=True).strip()
        for compiler, dialect, language in [('clang', 'gnu11', 'c'), ('clang++', 'c++17', 'c++')]:
            subprocess.run([compiler, '-x', language, '-std=' + dialect, '-fsyntax-only', '-ffreestanding',
                            '-nostdinc', '-isystem', module / 'shim/libc', '-isystem', Path(resources) / 'include',
                            '-I', module / 'include', '-I', kit, '-Wall', '-Wextra', '-Werror', '-'],
                           input='#include "WifiJoinScan.h"\n', text=True, check=True)
        subprocess.run(['clang', '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all', *flags,
                        '-I', module / 'include', '-I', kit, '-I', out,
                        kit / 'tests/wifi_join_scan_host.c', module / 'src/nw_control_wire.c',
                        '-o', binary], check=True)
        subprocess.run([binary], timeout=20, check=True)


if __name__ == '__main__':
    main()
