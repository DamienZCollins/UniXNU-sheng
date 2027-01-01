#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Audit the pinned in-memory selection and temporary source layout. No product build."""
import argparse
import ast
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import tomllib
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import sheng_ota_overlay as overlay
from sheng_ota_overlay import require, sha


def sample(core,uefi,deps):
    key=bytes(range(32))
    return overlay.plan(core,uefi,deps,key,sha(key),7)


def rejected(function,*args):
    try: function(*args)
    except (ValueError,OSError): return
    raise AssertionError('Unexpected source or binding accepted')


def static_contracts(planned):
    package=planned.firmware
    ram=package[overlay.RAM+'/UniXNURamDiskDxe.c']
    entry=package[overlay.LIB+'/Boot.c']
    inf=package[overlay.RAM+'/UniXNURamDiskDxe.inf']
    require(ram.count(b'ShengOtaSelect (&Start, &End)')==1 and
            ram.index(b'End   = Mailbox[1] + Mailbox[2]')<ram.index(b'ShengOtaSelect (&Start')<
            ram.index(b'mRamBase = (UINT8 *)(UINTN)Start'),'Wrong selector hook')
    require(entry.index(b'ShengOtaArgs (Entry->Args')<entry.index(b'Request.BootArgs')<
            entry.index(b'Status = Loader->Boot')<entry.index(b'FreePool (OtaBootArgs)'),'Wrong boot arguments')
    for source in ('ShengOtaSelect.c','ShengOtaUfs.c','ShengOtaStream.c','monocypher.c','monocypher-ed25519.c','sha-256.c'):
        require(inf.count(b'  '+source.encode()+b'\n')==1 and overlay.RAM+'/'+source in package,'Missing DXE unit')
    for item in ('IoLib','CacheMaintenanceLib','UefiRuntimeServicesTableLib','gEfiCpuArchProtocolGuid',
                 'gEfiTimerArchProtocolGuid','gEfiRuntimeArchProtocolGuid'):
        require(item.encode() in inf,'Missing DXE service')
    branch=package[overlay.RAM+'/ShengOtaSelect.c'].decode()
    select=branch[branch.index('ShengOtaSelect(UINT64'):]
    for first,last in [('ShotaRescueRequested()', 'ShengOtaUfsOpen()'),('ReadMetadata(meta','shota_select('),
                       ('shota_select(','shota_decide('),('shota_decide(','ShengOtaUfsWriteRecord('),
                       ('ShengOtaUfsWriteRecord(','ShengOtaUfsClose()'),('ShengOtaUfsClose()','InstallProtocolInterface('),
                       ('InstallProtocolInterface(','*Start=(UINT64)')]:
        require(select.index(first)<select.index(last),'Inverted boot order')
    require(select.count('if (transient) goto release;')==3,'Allocation/I/O must not revoke a valid bank')
    require(b'!shota_store_sleep_barrier()' in planned.arm,'Missing sleep gate')
    require(b'SHOTA_FLOOR 7ULL' in planned.kernel['ShengOtaTrust.h'],'Wrong compiled sequence floor')
    profile=package[overlay.RAM+'/ShengOtaProfile.h']
    require(profile==package[overlay.LIB+'/ShengOtaProfile.h'] and
            b'CopyMem(Info.Profile,SHOTA_PROFILE' in package[overlay.RAM+'/ShengOtaSelect.c'] and
            b'CompareMem(info->Profile,SHOTA_PROFILE' in package[overlay.LIB+'/ShengOtaArgs.inc'],
            'Unbound DXE handoff')
    keys=package[overlay.RAM+'/ShengSpmiKeys.h']
    pin=json.loads((ROOT/'ota/upstream.json').read_bytes())[
        'uefi/Platforms/Xiaomi/shengPkg/Drivers/ShengKeyInputDxe/ShengSpmiKeys.h']
    original=overlay.once(keys,b'#include "ShengOtaTypes.h"',b'#include <stdint.h>')
    require(sha(original)==pin,'Unreviewed SPMI reader edit')
    for source in ('monocypher.c','monocypher-ed25519.c'):
        unit=package[overlay.RAM+'/'+source]
        require(unit.index(b'#undef MIN\n#undef MAX')<unit.index(b'#define MIN(') and
                b'#undef MIN\n#undef MAX' not in planned.kernel[source],'Incorrect EDK macro isolation')
    for name in ('ShengOtaTrust.h','ShengOtaPayload.h','ShengOtaLayout.h','ShengOtaJournal.h'):
        require(package[overlay.RAM+'/'+name]==planned.kernel[name], 'Kernel and DXE constants differ')
    for unit in ('ShengOtaUfs.c','ShengOtaStream.c','ShengOtaSelect.c'):
        require(b'boot_a' not in package[overlay.RAM+'/'+unit] and b'boot_b' not in package[overlay.RAM+'/'+unit],
                'Firmware must not select Android slots')
    key=bytes(range(32))
    for k,floor in ((bytes(32),0),(key,-1),(key,2**53-1),(key,True)):
        rejected(overlay.trusted_header,k,sha(k),floor)
    rejected(overlay.trusted_header,key,'f'*64,2)
    require(b'SHOTA_FLOOR 0ULL' in overlay.trusted_header(key,sha(key),0),'Missing zero floor')
    # Verify that each staged quote-include resolves to the correct module.
    for sub,items in ((overlay.RAM+'/',package),('',planned.kernel)):
        for name,data in items.items():
            if not name.startswith(sub) or Path(name).suffix not in ('.h','.c','.inc'): continue
            for rel in re.findall(rb'^#include\s+"([^"]+)"',data,re.M):
                leaf=rel.decode()
                if leaf=='ThermalProbe.h' and not sub:
                    require((ROOT/'package'/leaf).is_file(),'Missing thermal ABI')
                else:
                    require(sub+leaf in items,'Unresolved source include: '+leaf)
    manifest=planned.digests()
    require(all(not p.startswith(('storage/','firmware/')) for p in manifest),'Unusable source manifest')
    shell=(ROOT/'scripts/build-maintenance.sh').read_text()
    require('unset SHENG_OTA_WORK SHENG_OTA_OWNER SHENG_OTA_FLOOR' in shell and
            '== --ota-owner' in shell and 'SHENG_OTA_WORK/out' in shell,'Bootstrap must be opt-in and isolated')
    workflow=(ROOT/'.github/workflows/package.yml').read_text()
    require('--ota-owner' not in workflow and 'refs/heads/dev' not in workflow and
            'refs/heads/main' in workflow, 'Development branch cannot dispatch stable jobs')
    print('PASS fixed inputs, loader order, emergency bypass, shared verification API and isolated workflow')


def firmware_identity(core,planned):
    folders=tomllib.loads((ROOT/'board.toml').read_text('utf-8'))['firmware']['packages']
    original=folders.copy()
    for _ in range(2):
        overlay.select_package(folders,Path('/fixture/stage'))
    index=original.index('{tree}/package')
    original[index]=str(Path('/fixture/stage')/'package')
    require(folders==original,'More than one package on the firmware search path')
    rejected(overlay.select_package,[],Path('/fixture/stage'))
    rejected(overlay.select_package,folders+['{tree}/package'],Path('/fixture/stage'))
    sys.path.insert(0,str(core/'scripts'))
    from unixnu import boot_template as t
    from unixnu import test_boot_template as f
    import lzma
    import struct
    # Compact, inert PE placeholders. Exercise the pinned reader entirely
    # in memory without a firmware image, EDK checkout or running binary.
    verify=runpy.run_path(str(ROOT/'scripts/maintenance-boot.py'))['verify_ota_firmware']
    guid='75ca63ad-fbae-4a06-92a0-f937c671251d'
    app='9b665204-a133-47a2-9396-9e2b370a4e25'
    pin=sha(bytes(range(32)))
    marker=planned.firmware[overlay.RAM+'/ShengOtaProfile.h'].split(b'"')[1]+b'\0'
    def volume(first,second):
        inner=f.fv([f.file(guid,f.section(0x10,b'MZ'+first)),f.file(app,f.section(0x10,b'MZ'+second))])
        body=f.section(0x19,b'')+f.section(0x17,inner)
        guided=t.LZMA_GUID+struct.pack('<HH',24,1)+lzma.compress(body,format=lzma.FORMAT_ALONE)
        return f.fv([f.file(f.OTHER,f.section(2,guided),kind=0x0b)])
    env=type('Env',(),{'environ':dict(SHENG_OTA_OWNER=pin,SHENG_OTA_FLOOR='7')})
    with patch.dict(verify.__globals__,os=env):
        verify(volume(marker,marker),t.loader_pe)
        for wrong in (b'',marker[:-2]+b'8\0',marker.replace(pin.encode(),b'f'*64),marker+b'sheng-ota-dxe/'):
            rejected(verify,volume(marker,wrong),t.loader_pe)
            rejected(verify,volume(wrong,marker),t.loader_pe)
    print('PASS unique firmware source, both module IDs, 8 missing or mixed identities rejected')


def staged_itinerary(core,planned):
    # Just the conditional input-selection block. All compile calls are recorders.
    source=(ROOT/'scripts/build-gop-legacy-display-27.py').read_text()
    fragment=source[source.index("ota_root = os.environ.get('SHENG_OTA_WORK')"):source.index(
        "if maintenance_commit:",source.index("ota_root = os.environ.get('SHENG_OTA_WORK')"))]
    with tempfile.TemporaryDirectory(prefix='ota-source-test-') as tmp,patch.object(overlay,'CORE',core):
        root=Path(tmp).resolve()
        stage=root/'stage'
        tree=root/'out/sheng/macos-27.3-26C5035r/sheng_macos/tree'
        tree.mkdir(parents=True)
        overlay.materialize(stage,planned)
        rejected(overlay.materialize,stage,planned)
        memory=root/'uefi-sheng'/overlay.MEMORY
        memory.parent.mkdir(parents=True)
        memory.write_bytes(planned.memory)
        require(json.loads((stage/'sources.json').read_bytes())==planned.digests(),'Stage manifest differs')
        if os.name=='posix':
            (tree/'drivers').mkdir()
            (tree/'scripts').mkdir()
            for name,location in [('ArmCpu',core/'drivers/ArmCpu'),('ShengUfs',ROOT/'drivers/ShengUfs')]:
                (tree/'drivers'/name).symlink_to(location.resolve(),target_is_directory=True)
            target=tree/'scripts/build-sheng-source-storage.py'
            target.write_bytes(overlay.text_file(core/'scripts/build-sheng-source-storage.py'))
            overlay.reroute(tree,stage)
            require((tree/'drivers/ArmCpu/ArmCpu.cpp').read_bytes()==planned.arm,'Missing sleep barrier')
            require((tree/'drivers/ShengUfs/NativeUfs.cpp').read_bytes()==planned.storage['NativeUfs.cpp'],
                    'Board store not connected')
            require(b"ufs_source = tree / 'drivers/ShengUfs/NativeUfs.cpp'" in target.read_bytes(),
                    'Saved driver path has precedence')
        def record(active=True):
            cl=[]
            env={'SHENG_RAM_GB':'8','UNIXNU_QCOM_IRIS_ENABLE_ENCODER':'0'}
            if active:env['SHENG_OTA_WORK']=str(root)
            ns=dict(Path=Path,ROOT=tree,os=type('Env',(),{'environ':env}),json=json,hashlib=hashlib,
                    require=require,MACOS=True,PAGE_SIZE=16384,BUILD='26C5035r',maintenance_commit='af'*20,
                    board_dir=root/'unused',board_objects=[],obj='display',
                    compile_c=lambda p,unused,recipe,extra:cl.append((p.name,recipe,extra)))
            exec(compile(fragment,'<ota source selection>','exec'),ns)
            require(not (root/'unused').exists() and ns['obj']=='display','Unexpected build or variable capture')
            return cl
        require(not record(False),'Regular build selected OTA')
        calls=record()
        require([p[0] for p in calls]==['ShengOtaControl.c','monocypher.c','monocypher-ed25519.c'],
                'Missing OTA source')
        for item in ('kernel/ShengOtaControl.c','ShengUfs/NativeUfs.cpp','ArmCpu/ArmCpu.cpp',
                     'package/'+overlay.RAM+'/ShengOtaSelect.c','memory'):
            path=memory if item=='memory' else stage/item
            original=path.read_bytes()
            path.write_bytes(original+b' ')
            rejected(record)
            path.write_bytes(original)
    print('PASS 3 recorded source selections, normal build excluded, 5 modified inputs rejected')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('core','uefi','sources'):
        p.add_argument('--'+arg,required=True,type=Path)
    args=p.parse_args()
    core=args.core.resolve(strict=True)
    planned=sample(core,args.uefi.resolve(strict=True),args.sources.resolve(strict=True))
    static_contracts(planned)
    firmware_identity(core,planned)
    staged_itinerary(core,planned)
    print('PASS',len(planned.digests()),'tracked source adaptations. No compiler, build or block I/O.')
