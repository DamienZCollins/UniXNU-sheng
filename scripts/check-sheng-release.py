#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check maintenance source identity and optional tool package without building a product."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import struct
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DRIVER_PINS = {
    'Ath12kWifi':'247804bdb864f8ac7c7f3f105ed00954ebaae171',
    'QcaBluetooth':'ce1e365f52dec190dc8db9134e995792226039c4',
    'QcomCamera':'8d4d13150ff062154538525111593afec412b330',
    'QcomDwc3':'2727fde7029f513185f7c6e5f691293cd7fbeab5',
    'QcomIris':'3944d594347d39c4723e6fb41ac37018483e13e5',
    'ShengHidInput':'49c3721bbc16a0fb918a25bafc797067727f6507',
    'ShengNovatekTouch':'bde30ecfe4d1269727b83e8e6cd3d4c4466d5d74'
}


def require(value, message):
    if not value:
        raise ValueError(message)


def git(root, *args):
    return subprocess.check_output(['git','-C',root,*args])


def clean_sources(path, folders):
    # The assembly step copies the entire scripts directory, including ignored
    # paths. Never admit extra source files beside a stamped implementation.
    extra = git(path, 'ls-files','--others','-z','--',*folders).split(b'\0')
    extras = [p for p in extra if p and b'__pycache__' not in p.split(b'/') and
              not p.endswith((b'.pyc', b'.DS_Store'))]
    require(not extras, f'{path.name}: untracked release inputs. Use a clean build checkout.')


def check_tree(device, core, metal, uefi):
    for path in (device,core,metal,uefi):
        require(git(path,'status','--porcelain','--untracked-files=no','--ignore-submodules=untracked')==b'',
                f'{path.name}: changed tracked input')
    clean_sources(device, ['scripts','package','hal','patches','configs','dts','ota','tools/sheng-ota'])
    clean_sources(core, ['scripts','profiles','patches'])
    clean_sources(metal,['objc','cpp','rust','manifests','tools'])
    clean_sources(uefi,['Platforms/Xiaomi/shengPkg','Silicon/Silicium/SiliciumPkg/Library'])
    for name,expected in DRIVER_PINS.items():
        rel = 'drivers/'+name
        link = git(device,'ls-tree','HEAD','--',rel).split()
        require(link[:3]==[b'160000',b'commit',expected.encode()], 'Wrong gitlink for '+rel)
        require(git(device/rel,'rev-parse','HEAD').decode().strip()==expected,
                'Wrong checkout for '+rel)
        clean_sources(device/rel,['src','kernel','include','tools','userspace','shim',
                                  '*.cpp','*.c','*.h','*.inc',':(exclude)out/**',
                                  ':(exclude)deps/**',':(exclude)build/**',':(exclude).cache/**'])
    print('PASS maintenance source boundaries and seven board driver gitlinks')


def tests():
    pkg = runpy.run_path(str(ROOT/'scripts/package-sheng-tools.py'))
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)
        subprocess.run(['git','init','-q',root], check=True)
        (root/'scripts').mkdir()
        tracked=root/'scripts/driver.py'
        tracked.write_text('# fixture\n')
        git(root,'add','scripts/driver.py')
        (root/'.gitignore').write_text('*.py\n')
        clean_sources(root,['scripts'])
        shadow=root/'scripts/build-boot-runtime.py'
        shadow.write_text('untracked')
        try:
            clean_sources(root,['scripts'])
        except ValueError:
            pass
        else:
            raise AssertionError('Ignored assembly override accepted')
        shadow.unlink()
        tools=root/'text'
        for name in pkg['MEMBERS']:
            target=tools/name
            target.parent.mkdir(exist_ok=True,parents=True)
            target.write_text('fixture\n')
        (tools/'private').write_text('never include me')
        (tools/'scripts/join.txt').write_text('never include me')
        a,b=root/'one.zip',root/'two.zip'
        stamp='a'*40
        require(pkg['bundle'](tools,stamp,a)==pkg['bundle'](tools,stamp,b),'Non-repeatable tool ZIP')
        with zipfile.ZipFile(a) as z:
            require(len(z.namelist())==len(pkg['MEMBERS'])+1,'Unexpected ZIP entry')
            require(all(b'never include me' not in z.read(n) for n in z.namelist()),'Unlisted tool input')
        try:
            pkg['bundle'](tools,stamp,a)
        except FileExistsError:
            pass
        else:
            raise AssertionError('Overwrote tools')
        target.write_bytes(b'not a script\0')
        try:
            pkg['content'](tools,stamp)
        except ValueError:
            pass
        else:
            raise AssertionError('Embedded binary accepted')
        if os.name!='nt':
            target.unlink()
            target.symlink_to(tools/'private')
            try:
                pkg['content'](tools,stamp)
            except ValueError:
                pass
            else:
                raise AssertionError('Unexpected symlink')
        real = root/'reviewed.zip'
        pkg['bundle'](ROOT,stamp,real)
        with zipfile.ZipFile(real) as z:
            z.extractall(root/'extracted')
        directory = root/'extracted/Sheng-Tools'
        rm = runpy.run_path(str(directory/'tools/sheng-linux/sheng_rm.py'))
        def prop(key,data):
            return struct.pack('<32sI',key.encode(),len(data))+data+bytes(-len(data)%4)
        adt = root/'test.adt'
        adt.write_bytes(struct.pack('<II',2,1)+prop('name',b'device-tree\0')+prop('compatible',rm['BOARD'])+
                        struct.pack('<II',1,0)+prop('name',b'chosen\0'))
        require(rm['inspect_adt'](adt) is None, 'Invalid RM result from extracted desktop tools')
    workflow=(ROOT/'.github/workflows/package.yml').read_text()
    events=workflow.split('\non:',1)[1].split('\npermissions:',1)[0]
    require('workflow_dispatch:' in events and all(e not in events for e in ('push:', 'pull_request:', 'schedule:')),
            'Only explicit workflow dispatch is permitted')
    apps, boot = workflow.split('\n  build:\n')
    require('SHENG_SEED_URL' not in apps and 'boot-8gb.img' not in apps and 'Sheng-Tools.zip' in apps,
            'Tool job must be independent of installation data')
    require(boot.split('uses: actions/upload-artifact@v4')[-1].strip().endswith('sheng-8gb.tar.age'),
            'Unexpected boot artifact')
    print('PASS ignored input refusal, reproducible public archive, file allowlist and dispatch-only delivery')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--clean', action='store_true',help='Also validate the selected clean build checkouts')
    args=parser.parse_args()
    try:
        if args.clean:
            check_tree(ROOT,ROOT.parent/'UniXNU',ROOT.parent/'NativeMetal',ROOT.parent/'uefi-sheng')
        else:
            tests()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
