# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage native macOS EAP compatibility on top of the reviewed sheng OPEN adapter.

Protocol reference: UniXNU/Ath12kWifi#24. Keep the stock 2.12 configuration
and its WPA_COMPLETED callback. The system is the only EAP peer.
"""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from sheng_wifi_join import control, frontend, station, verified

REVISION = '247804bdb864f8ac7c7f3f105ed00954ebaae171'
OPEN_CFG_SHA256 = 'c2d3b6e2352b3e5a8b771af75e6742722b50d9dd19dbe2c1b662190f56d886e5'
# Hash the OPEN transforms too. A change to either layer requires a review
# of the final code that actually runs on both sides of the control channel.
BASE_SHA256 = {
    'include/nw_control.h': 'a76f9ecbe38da4dd3d202192cce5cd4d61b5d8ec1b03982995203b97c4423c32',
    'src/nw_cfg80211_control.h': '1b96734b1f8571715fb1760205a8c037d14f3943ea4479d6c79d848f693c08c4',
    'src/nw_mainline.c': 'dfe8356ed60510ae395b18c4cf05635914d799c6b5c5c58e198fe5acb39909fc',
    'src/nw_cfg80211_control.c': 'c1b18d012eca99dc8240b908a028151415431398de6ff8e93e4db3239a578e43',
    'userspace/nw_supplicant_frontend.h': '1a026e6de101128b3a982f52662c0224efd6698a7f9783889beea77539877d46',
    'userspace/nw_supplicant_frontend.c': '6b63369162034e35b4cebc160efc32ee49edf9d82c73bcfc3577d2159e72c450',
    'userspace/driver_sheng.c': '8897aea22abdf798a163225f018095008dd314c2414917a179023da57ec3f4ce',
    'tools/prepare-supplicant.py': '8451babb75f3856c41ab677db77a3b52e4e5d22502454672fc7d49c817e188f6',
    'src/nw_control_wire.c': '5296e45b05703da453f41972a21db917b894adf6d133ee85fc676047e0a6f792',
    'src/nw_control.c': '9bb985a99dc54eceaa9cf9b6e537ca93cd7a461378c4729f9ebe3f29a968004b',
    'include/nw_control_endpoint.h': '1c31a66dbde5608f0cefa2d077cf7e84d8921d15203c45cad2491da6c2774c9a',
    'include/nw_abi.h': '04cd128cfc04a79fabe43b4f28adc58ec5a9de254f3294428d52cb61932f9d7c',
    'userspace/nw_control_client.c': '9443823ce06bed2155e34c314da7ac95fe90a574dabe136b6f758c98dbe6a7ab',
    'userspace/supplicant.config': '8dedc9c1edbb077c1a8bab8718d9a713abd127589b2b64c42bc3c2602ee4dd90',
    'tools/build-supplicant.py': 'ce42f757726191ef6539892bffd9ea169582878cc50b53a28c6b0cc1603d57fe',
    'tools/fetch-sources.py': '1df42a5f68db83bc6c281fdd31a1d280f522aa123a10249b804527957f89cc1b'
}
STAGED_SHA256 = {
    'include/nw_control.h': '5378ec7cbcf4f8db5ce688a931d87be1f25725f4cece9c7b6dafe0a019cc5271',
    'src/nw_cfg80211_control.h': '464670a8ea34dd2f35fe6321963e1a18e0342ab956f8b4cd5f2b9a806863dda4',
    'src/nw_mainline.c': '69a3b0c67be620028d8c05816662e6d441abfa7bef4e977ecc98394b67f84e8b',
    'src/nw_cfg80211_control.c': '083ef834ef8dc9bd9063ba3d8a3b1fbafc69da3c12231795927b629e8f5c2005',
    'userspace/nw_supplicant_frontend.h': 'b3fd8ac90b046a6916d381f061bb850ee6fae1e2b2555446b7e54e2d20d8072e',
    'userspace/nw_supplicant_frontend.c': '1302e8caa4a3d5d6f2889e8ac31c8caaac73cfba158d84c486875907a8e1fb57',
    'userspace/driver_sheng.c': '16dc304a512ec1e242fcea621e0453cacd6d4ec650d383f44e9440cb2b476135',
    'tools/prepare-supplicant.py': 'e22a84f0daf47179e2e22654b34bc3096d6050707ab10d328a0aae0907a0a0e3'
}
KIT_SHA256 = {
    'ShengWifiEap.h': 'b178f2162bb3b0ff162c232d82b41c1e29cd71a43c7c7dfc5a4821f0bf659dc3',
    'ShengWifiEap.patch': 'f599aba92319e89ef84af90b10e435339463b442f6faa993c9bd455ec9d4b2d5',
    'ShengWifiEapCfg.inc': 'e7e296074470776629176a2db04b0eb02d99b42611f2a3694e15b52bae3e0e15',
    'ShengWifiEapClient.h': 'f55ed85fd19f5e85f92bf482b756b575f985fd0609d1d528c38544f93b38e9e6',
    'ShengWifiEapFrontend.h': '9ada828d959267fed8452567ef82eaf270d79cf33f8852b043986adbe35d583b',
    'ShengWifiEapProtocol.h': '0ee30cff2c2f1cec708a91920050dc3078ae92ff9e716dff2a4447eef73f242b',
    'ShengWifiEapStation.inc': '1032e9e01f86b66db42ba19803b3a8f258cb3013b3d892100d6a40246f98dad9',
    'ShengWifiEapTx.inc': '5f302e3a8e83b09c7bd670e7f87f573a01a290bda9b9dd4cd849aa56b4867f77'
}


def checked(data, digest, name):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'Review sheng native EAP with Ath12kWifi {REVISION}: {name}')
    return data


def render(module, kit=None):
    """Verify and patch a private source tree, without calling a builder."""
    module = module.resolve()
    if kit is None:
        root = Path(__file__).resolve().parents[1]
        kit = root / 'kits/sheng' if (root / 'kits/sheng').is_dir() else root / 'package'
    adapter = {name: checked((kit / 'wifi' / name).read_bytes(), digest, name)
               for name, digest in KIT_SHA256.items()}
    checked((kit / 'WifiJoinScanCfg.inc').read_bytes(), OPEN_CFG_SHA256, 'WifiJoinScanCfg.inc')
    patch = adapter.pop('ShengWifiEap.patch')
    verified(module, 'tools/source-lock.json')
    transforms = {'src/nw_mainline.c': station, 'src/nw_cfg80211_control.c': control,
                  'userspace/nw_supplicant_frontend.c': frontend}
    source = {}
    for name, digest in BASE_SHA256.items():
        path = module / name
        if path.resolve() != path:
            raise ValueError(f'Linked Ath12kWifi input: {name}')
        data = transforms[name](verified(module, name)).encode() if name in transforms else path.read_bytes()
        source[name] = checked(data, digest, name)
    with tempfile.TemporaryDirectory(prefix='sheng-eap-') as staging:
        work = Path(staging).resolve()
        if module in (work, *work.parents):
            raise ValueError('Native EAP staging must be outside Ath12kWifi')
        for name in STAGED_SHA256:
            (work / name).parent.mkdir(exist_ok=True)
            (work / name).write_bytes(source[name])
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env['GIT_CEILING_DIRECTORIES'] = str(work.parent)
        subprocess.run(['git', '-c', 'core.autocrlf=false', 'apply', '--whitespace=error', '-'],
                       cwd=work, input=patch, env=env, check=True)
        if {p.relative_to(work).as_posix() for p in work.rglob('*') if p.is_file()} != STAGED_SHA256.keys():
            raise ValueError('Unexpected native EAP patch output')
        for name, digest in STAGED_SHA256.items():
            source[name] = checked((work / name).read_bytes(), digest, name)
    return source, adapter


def stage_kernel(module, out, kit):
    """Use private headers and the matching wire codec only for the macOS station."""
    if module.resolve() in (out.resolve(), *out.resolve().parents) or out.is_symlink():
        raise ValueError('Wi-Fi EAP output overlaps the component or is linked')
    files, adapter = render(module, kit)
    names = ('src/nw_mainline.c', 'src/nw_cfg80211_control.c', 'src/nw_cfg80211_control.h',
             'src/nw_control_wire.c', 'src/nw_control.c', 'include/nw_control.h', 'include/nw_control_endpoint.h')
    contents = {Path(name).name: files[name] for name in names}
    contents.update({name: data for name, data in adapter.items()
                     if name not in ('ShengWifiEapClient.h', 'ShengWifiEapFrontend.h')})
    out.mkdir(parents=True, exist_ok=True)
    if any((out / name).is_symlink() for name in contents):
        raise ValueError('Linked Wi-Fi EAP output')
    with tempfile.TemporaryDirectory(dir=out) as private:
        for name, data in contents.items():
            path = Path(private) / name
            path.write_bytes(data)
            os.replace(path, out / name)
    return {name: out / Path(name).name for name in names if name.endswith('.c')}


def supplicant_sources(module):
    """Keep the original backend available beside its selected, reviewed copy."""
    source, adapter = render(module)
    files = {name: source[name] for name in ('include/nw_control.h', 'userspace/nw_supplicant_frontend.c',
                                             'userspace/nw_supplicant_frontend.h', 'tools/prepare-supplicant.py')}
    files['userspace/eap/driver_sheng.c'] = source['userspace/driver_sheng.c']
    files.update({'userspace/' + name: data for name, data in adapter.items() if name.endswith('.h')})
    return files
