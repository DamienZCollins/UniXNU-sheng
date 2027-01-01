#!/usr/bin/env python3
"""Offline trial-menu checks. --efi uses a non-bootable payload with no private input."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import tomllib
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(ROOT / 'tools/sheng-recovery'))
import trial
boot = trial.boot


def load(name):
    spec = importlib.util.spec_from_file_location('test_' + name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reject(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError('Invalid trial input accepted')


fixture = load('check-maintenance-boot')
base = fixture.menu().ljust(2600, b' ')
for feature, arg in trial.OPTIONS.items():
    result = trial.menu(base, feature)
    assert len(result) == len(base)
    entries = tomllib.loads(result.decode())['entry']
    assert entries[0]['args'] == boot.profile() + ' ' + arg
    assert [r['id'] for r in entries] == ['xnu', 'reset', 'shutdown']
    assert b'data-reset' not in result and b'aks-data-identity=1' in result
    reject(boot.verify_menu, result)
    reject(trial.menu, result, feature)
    reject(trial.menu, fixture.menu(), feature)
    reject(trial.menu, base.replace(b'aks-keybag=1', b'aks-keybag=0'), feature)
    reject(trial.menu, base.replace(b'timeout = 1', b'timeout = 0'), feature)
    reject(trial.menu, base.replace(b'id = "reset"', b'id = "install"'), feature)
for invalid in ('', 'data-reset=1', 'focus-pen adaptive-panel', 'wifi-retention\n', 'install', 'focus-pen\0'):
    reject(trial.menu, base, invalid)
assert trial.CATALOG[:-1] in (ROOT / 'package/ShengMaintenanceId.c').read_bytes()
trial.trial_kernel(trial.CATALOG)
for other in (b'sheng-ota-boot/v1/', b'sheng-ota-floor/v1/0\x00', trial.CATALOG):
    reject(trial.trial_kernel,trial.CATALOG+other)
print(f'PASS {len(trial.OPTIONS)} distinct single-feature trial menus, bounded allocation and unchanged maintenance policy')


def exercise_efi():
    efi = load('check-sheng-recovery-efi')
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        fw = work / 'firmware/fingerprint'
        fw.mkdir(parents=True)
        (fw / 'manifest.json').write_text(json.dumps(fixture.BOARD_FW))
        (work / 'board.toml').write_bytes((ROOT / 'board.toml').read_bytes())
        fat = work / 'synthetic.fat'
        fields = efi.synthetic_payload(fat)
        feature = 'focus-pen'
        src = work / 'verified'
        src.mkdir()
        dest = work / 'out'
        with patch.object(boot, 'ROOT', work), patch.object(boot, 'SEED_SHA', boot.digest(fixture.SEED)):
            old = efi.synthetic_image(fat)
            reject(trial.prepare, old, feature, fixture.REVISION, boot.digest(old))
            del old
            fat.unlink()
            fields = efi.synthetic_payload(fat, config=base, catalog=trial.CATALOG+b'sheng-features/v1/encoder=0\0', release=True)
            image = efi.synthetic_image(fat)
            sha = boot.digest(image)
            reject(trial.prepare, image, feature, boot.OLD_COMMIT, sha)
            reject(trial.prepare, image, feature, fixture.REVISION, '0'*64)
            meta = boot.record(image, base, fields, fixture.REVISION,
                               dict(encoder=False, runtime={p:boot.digest(b) for p,b in fixture.RUNTIME}))
            assert meta['schema']==2 and not meta['features']['encoder']
            (src / boot.NAME).write_bytes(image)
            (src / (boot.NAME+'.sha256')).write_bytes(f'{sha}  {boot.NAME}\n'.encode())
            (src / boot.MANIFEST).write_text(json.dumps(meta), encoding='ascii')
            with patch.object(sys, 'argv', ['trial', str(src), feature, '--expected-commit', fixture.REVISION,
                                          '--expected-sha256', sha, '--out', str(dest)]):
                trial.main()
                reject(trial.main)
            assert (src / boot.NAME).read_bytes() == image
            candidate = (dest / 'trial-focus-pen.img').read_bytes()
            assert len(list(dest.iterdir()))==3
            updated, seed, hashes, revision = boot.inspect(boot.unpack(candidate)[-1])
            assert updated == trial.menu(base, feature) and seed == fixture.SEED
            assert hashes == fields and revision == fixture.REVISION
            reject(boot.verify_menu, updated)
            assert fixture.SEED not in (dest / 'trial-focus-pen.img.json').read_bytes()
    print('PASS synthetic EFI repack, trusted build selection, complete seven-file comparison and readback')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--efi', action='store_true')
    if parser.parse_args().efi:
        exercise_efi()
