#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Prepare an explicitly requested sheng OTA profile without editing source checkouts.

The read-only plan() function performs no build, network access, checkout or
write. CLI materialization operates in a new private working directory.
"""
from dataclasses import dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tomllib

ROOT=Path(__file__).resolve().parents[1]
OTA=ROOT/'ota'
RAM='UniXNUPkg/Driver/UniXNURamDiskDxe'
LIB='UniXNUPkg/Library/UniXNULib'
MEMORY='Platforms/Xiaomi/shengPkg/Library/MemoryMapLib/MemoryMapLib.c'
SOC='macos-27.3-26C5035r'
CORE=ROOT.parent/'UniXNU'
UEFI=ROOT.parent/'uefi-sheng'


def require(test,msg):
    if not test:
        raise ValueError(msg)


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def text_file(path):
    require(path.is_file() and not path.is_symlink() and 0<path.stat().st_size<4*1024**2,'Unsafe source file')
    data=path.read_bytes().replace(b'\r\n',b'\n')
    require(b'\0' not in data and b'\r' not in data,'Non-text source')
    return data


def once(data,old,new):
    require(data.count(old)==1,'Pinned code no longer has the reviewed hook')
    return data.replace(old,new,1)


def read_sources(directory):
    files={}
    for entry in json.loads((OTA/'sources.json').read_bytes()):
        path=directory/entry['repository']/entry['revision']/entry['path']
        data=text_file(path)
        require(len(data)==entry['bytes'] and sha(data)==entry['sha256'] and path.name not in files,
                'Missing, duplicate or modified pinned source')
        files[path.name]=data
    require(set(files)=={'monocypher.c','monocypher.h','monocypher-ed25519.c','monocypher-ed25519.h',
                         'sha-256.c','sha-256.h','LICENSE.md','LICENCE.md'},'Unexpected source inventory')
    return files


def trusted_header(key,pin,floor):
    require(len(key)==32 and key not in (bytes(32),b'\xff'*32) and sha(key)==pin,'Wrong public key')
    require(type(floor) is int and 0<=floor<2**53-1,'Invalid initial floor')
    def arr(name,data):
        return 'static const unsigned char '+name+'[32]={'+','.join('0x%02x'%v for v in data)+'};\n'
    return ('#ifndef SHENG_OTA_TRUST_H\n#define SHENG_OTA_TRUST_H\n#define SHOTA_PIN_TEXT "'+pin+'"\n'+
            '#define SHOTA_FLOOR_TEXT "'+str(floor)+'"\n'+
            '#define SHOTA_FLOOR '+str(floor)+'ULL\n'+arr('shota_key',key)+
            arr('shota_pin',bytes.fromhex(pin))+'#endif\n').encode()


def crypto_files(locked,firmware):
    # Namespacing avoids collisions with shared XNU and Mu libraries. Only
    # adapt includes, type declarations and conflicting preprocessor names.
    files={n:blob for n,blob in locked.items() if n.startswith('monocypher')}
    exported=sorted(set(re.findall(rb'\bcrypto_\w+',b'\n'.join(files.values()))))
    # The types in Monocypher are ISO C fixed-width values. EDK II supplies
    # these types in Uefi.h and does not provide a hosted libc.
    prefix=b'#ifndef SHOTA_PRIMITIVES_H\n#define SHOTA_PRIMITIVES_H\n'
    if firmware:
        prefix+=b'''#include <Uefi.h>
#include <Library/BaseMemoryLib.h>
typedef UINT8 uint8_t;
typedef UINT16 uint16_t;
typedef UINT32 uint32_t;
typedef UINT64 uint64_t;
typedef INT8 int8_t;
typedef INT16 int16_t;
typedef INT32 int32_t;
typedef INT64 int64_t;
typedef __SIZE_TYPE__ size_t;
'''
        files.update({n:locked[n] for n in ('sha-256.h','sha-256.c')})
        # EDK's Base.h defines MIN/MAX. Monocypher supplies local definitions
        # in its two C units. Keep those changes out of all shared headers.
        for name in ('monocypher','monocypher-ed25519'):
            include=b'#include "'+name.encode()+b'.h"'
            files[name+'.c']=once(files[name+'.c'],include,include+b'\n#undef MIN\n#undef MAX')
        files['sha-256.c']=b'#include "ShengOtaTypes.h"\n#define memcpy(d,s,n) CopyMem((d),(s),(n))\n#define memset(d,c,n) SetMem((d),(n),(c))\n'+files['sha-256.c']
        files['sha-256.h']=files['sha-256.h'].replace(b'#include <stdint.h>',b'#include "ShengOtaTypes.h"').replace(b'#include <string.h>',b'')
    else:
        prefix+=b'#include <stdint.h>\n#include <stddef.h>\n'
    prefix+=b''.join(b'#define '+n+b' shota_'+n+b'\n' for n in exported)
    files['ShengOtaTypes.h']=prefix+b'#endif\n'
    files['monocypher.h']=once(files['monocypher.h'],b'#include <stddef.h>',b'#include "ShengOtaTypes.h"')
    files['monocypher.h']=once(files['monocypher.h'],b'#include <stdint.h>',b'')
    return files


def loader(data):
    data=once(data,b'#include <Uefi.h>',b'#include <Uefi.h>\n#include "ShengOtaBoot.h"')
    return once(data,b'    End   = Mailbox[1] + Mailbox[2];',
                b'    End   = Mailbox[1] + Mailbox[2];\n    ShengOtaSelect (&Start, &End);')


def boot_args(data):
    data=once(data,b'#include "Internal.h"',b'#include "Internal.h"\n#include "ShengOtaArgs.inc"')
    data=once(data,b'  Request.BootArgs       = Entry->Args;',b'''  CHAR16 *OtaBootArgs = NULL;
  Status = ShengOtaArgs (Entry->Args, &OtaBootArgs);
  if (EFI_ERROR (Status)) {
    UniXNUFreeKexts (Kexts, KextCount);
    return Status;
  }
  Request.BootArgs       = OtaBootArgs ? OtaBootArgs : Entry->Args;''')
    return once(data,b'  Status = Loader->Boot (Loader, &Request);',
                b'  Status = Loader->Boot (Loader, &Request);\n  if (OtaBootArgs) FreePool (OtaBootArgs);')


def inf(data):
    data=once(data,b'  UniXNURamDiskDxe.c\n',b'''  UniXNURamDiskDxe.c
  ShengOtaSelect.c
  ShengOtaUfs.c
  ShengOtaStream.c
  monocypher.c
  monocypher-ed25519.c
  sha-256.c
''')
    data=once(data,b'  BaseMemoryLib\n',b'''  BaseMemoryLib
  IoLib
  CacheMaintenanceLib
  UefiRuntimeServicesTableLib
''')
    return once(data,b'[Depex]\n  TRUE',b'''[Depex]
  gEfiCpuArchProtocolGuid AND gEfiTimerArchProtocolGuid AND gEfiRuntimeArchProtocolGuid AND gEfiDecompressProtocolGuid''')


def armcpu(data):
    data=once(data,b'static void sleepBootWait (void)\n{',b'''extern "C" int shota_store_sleep_barrier(void);
static void sleepBootWait (void)
{''')
    return once(data,b'  st.phase = 2;\n  if (gDist == 0) {',
                b'  st.phase = 2;\n  if (gDist == 0 || !shota_store_sleep_barrier()) {')


def memory_map(data):
    patch=text_file(OTA/'firmware/transport/MemoryMapLib.patch').splitlines(keepends=True)
    rows=patch[next(i for i,row in enumerate(patch) if row.startswith(b'@@'))+1:]
    require(sum(row.startswith(b'+') for row in rows)==2 and all(row[:1] in (b' ',b'+') for row in rows),
            'Unsupported MMIO patch')
    original=b''.join(row[1:] for row in rows if row.startswith(b' '))
    replacement=b''.join(row[1:] for row in rows)
    return once(data,original,replacement)


def read_store():
    p=ROOT/'scripts/sheng_ota_store.py'
    spec=importlib.util.spec_from_file_location('ota_store',p)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@dataclass
class Overlay:
    firmware: dict
    kernel: dict
    storage: dict
    arm: bytes
    memory: bytes

    def digests(self):
        result={'ArmCpu/ArmCpu.cpp':sha(self.arm),'memory':sha(self.memory)}
        for section,entries in (('package',self.firmware),('kernel',self.kernel),('ShengUfs',self.storage)):
            for name,data in entries.items():
                result[section+'/'+name]=sha(data)
        return result


def plan(core,uefi,source_cache,key,pin,floor):
    inputs={}
    for name,expected in json.loads((OTA/'upstream.json').read_bytes()).items():
        scope,rel=name.split('/',1)
        path={'core':core,'uefi':uefi}[scope]/rel
        data=text_file(path)
        require(sha(data)==expected,'Changed companion source: '+name)
        inputs[name]=data
    def original(rel):
        return inputs['core/package/'+rel]
    trust=trusted_header(key,pin,floor)
    locked=read_sources(source_cache)
    common={p:text_file(OTA/'common'/p) for p in
            ('ShengOtaLayout.h','ShengOtaJournal.h','ShengOtaPayload.h')}
    common['ShengOtaTrust.h']=trust
    firmware={**common,**crypto_files(locked,True)}
    firmware['ShengOtaProfile.h']=('#define SHOTA_PROFILE "sheng-ota-dxe/v1/'+pin+'/'+str(floor)+'"\n').encode()
    firmware['ShengOtaGeometry.h']=text_file(OTA/'common/ShengOtaGeometry.h')
    for n in ('ShengOtaSelect.c','ShengOtaBoot.h','ShengOtaRescue.h'):
        firmware[n]=text_file(OTA/'firmware'/n)
    firmware['ShengSpmiKeys.h']=once(
        inputs['uefi/Platforms/Xiaomi/shengPkg/Drivers/ShengKeyInputDxe/ShengSpmiKeys.h'],
        b'#include <stdint.h>',b'#include "ShengOtaTypes.h"')
    for n in ('ShengOtaUfs.h','ShengOtaUfs.c','ShengOtaInternal.h','ShengOtaStream.c'):
        firmware[n]=text_file(OTA/'firmware/transport'/n)
    firmware['UniXNURamDiskDxe.c']=loader(original(RAM+'/UniXNURamDiskDxe.c'))
    firmware['UniXNURamDiskDxe.inf']=inf(original(RAM+'/UniXNURamDiskDxe.inf'))
    deployed={RAM+'/'+p:v for p,v in firmware.items()}
    deployed[LIB+'/Boot.c']=boot_args(original(LIB+'/Boot.c'))
    deployed[LIB+'/ShengOtaArgs.inc']=text_file(OTA/'firmware/ShengOtaArgs.inc')
    deployed[LIB+'/ShengOtaBoot.h']=firmware['ShengOtaBoot.h']
    deployed[LIB+'/ShengOtaProfile.h']=firmware['ShengOtaProfile.h']
    kernel={**common,**crypto_files(locked,False)}
    for n in ('ShengOtaControl.c','ShengOtaStore.h'):
        kernel[n]=text_file(OTA/'kernel'/n)
    storage=read_store().render(ROOT/'drivers/ShengUfs')
    require(storage['ShengOtaLayout.h']==common['ShengOtaLayout.h'] and
            storage['ShengOtaGeometry.h']==firmware['ShengOtaGeometry.h'],'Mismatched OTA wire formats')
    return Overlay(deployed,kernel,storage,armcpu(inputs['core/drivers/ArmCpu/ArmCpu.cpp']),
                   memory_map(inputs['uefi/'+MEMORY]))


def tracked_copy(source,target):
    # Only the tracked contents of a clean source tree can become inputs.
    names=subprocess.check_output(['git','-C',source,'ls-files','-z','--','.']).split(b'\0')
    require(any(names),'Missing component checkout')
    target.mkdir(mode=0o700,parents=True)
    for raw in names:
        if not raw: continue
        rel=Path(os.fsdecode(raw))
        path=source/rel
        require(not rel.is_absolute() and '..' not in rel.parts and path.is_file() and
                not path.is_symlink(),'Unexpected tracked source')
        dest=target/rel
        dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        shutil.copyfile(path,dest)


def materialize(tree,overlay):
    # tree is always brand new, outside all release and dependency checkouts.
    require(tree.is_absolute() and not os.path.lexists(tree),'Need a new OTA staging path')
    tree.mkdir(mode=0o700)
    tracked_copy(CORE/'package/UniXNUPkg',tree/'package/UniXNUPkg')
    tracked_copy(CORE/'drivers/ArmCpu',tree/'ArmCpu')
    tracked_copy(ROOT/'drivers/ShengUfs',tree/'ShengUfs')
    (tree/'kernel').mkdir(mode=0o700)
    for area,inputs in (('package',overlay.firmware),('kernel',overlay.kernel),('ShengUfs',overlay.storage),
                        ('ArmCpu',{'ArmCpu.cpp':overlay.arm})):
        for name,data in inputs.items():
            target=tree/area/name
            require(not target.is_symlink() and target.resolve().is_relative_to(tree),'Unexpected overlay output')
            target.write_bytes(data)
    (tree/'sources.json').write_text(json.dumps(overlay.digests(),sort_keys=True,indent=2)+'\n')


def reroute(tree,overlay):
    # Unixnu's assembler links both modules under each isolated output root.
    # Change only the disposable links. No submodule is updated or rewritten.
    for name,expected in [('ArmCpu',CORE/'drivers/ArmCpu'),('ShengUfs',ROOT/'drivers/ShengUfs')]:
        link=tree/'drivers'/name
        require(link.is_symlink() and link.resolve()==expected.resolve(),'Unexpected assembled driver '+name)
        link.unlink()
        link.symlink_to(overlay/name,target_is_directory=True)
    storage=tree/'scripts/build-sheng-source-storage.py'
    src=text_file(storage)
    require(src==text_file(CORE/'scripts/build-sheng-source-storage.py'),'Storage selection changed')
    old=b"    ufs_source = device / 'drivers/ShengUfs/NativeUfs.cpp'"
    new=b"    ufs_source = tree / 'drivers/ShengUfs/NativeUfs.cpp'"
    storage.write_bytes(once(src,old,new))


def select_package(folders,stage):
    # Substitute one package source. Retain the original board search order
    # without leaving a second copy of UniXNUPkg on PACKAGES_PATH.
    ordinary='{tree}/package'
    selected=str(stage/'package')
    require(isinstance(folders,list) and folders.count(ordinary)+folders.count(selected)==1,
            'Ambiguous firmware source selection')
    if ordinary in folders:
        folders[folders.index(ordinary)]=selected
    require(folders.count(selected)==1 and ordinary not in folders,'Missing OTA firmware source')


def release(core,argv):
    # Called only from package.sh after explicit bootstrap selection.
    from unixnu import cli,tree
    work=Path(os.environ['SHENG_OTA_WORK']).resolve(strict=True)
    stage=work/'stage'
    require(core.resolve()==CORE.resolve() and argv[0]=='release' and
            Path(os.environ['UNIXNU_OUT']).resolve()==work/'out' and
            os.environ.get('SHENG_RAM_GB')=='8' and os.environ.get('UNIXNU_QCOM_IRIS_ENABLE_ENCODER')=='0',
            'Invalid OTA build profile')
    original=tree.assemble
    def assembled(ctx,modules):
        result=original(ctx,modules)
        require(ctx.device==ROOT and ctx.name=='sheng' and ctx.tree.resolve().is_relative_to(work/'out') and
                ctx.work.name=='sheng_macos' and ctx.work.parent.name==SOC,
                'Unexpected board assembly')
        reroute(ctx.tree,stage)
        folders=ctx.board['firmware']['packages']
        select_package(folders,stage)
        # The UEFI package root may also be searched from WORKSPACE directly.
        require(not (work/'uefi-sheng/UniXNUPkg').exists(),'Conflicting UEFI package')
        return result
    tree.assemble=assembled
    cli.main(argv)


def prepare(work,source_cache,key_path,pin,floor):
    require(work.is_absolute() and work.resolve(strict=True)==work and not any(work.iterdir()) and
            not work.is_relative_to(ROOT) and not work.is_relative_to(CORE) and
            not work.is_relative_to(UEFI),'Select an isolated OTA directory')
    require(all(not re.search(r'[\s,:{}]',str(root)) for root in (work,CORE,ROOT,UEFI)),
            'Unsupported build path separator for EDK or the archive linker')
    require(key_path.is_file() and not key_path.is_symlink() and key_path.stat().st_size==32,
            'Public key input must contain exactly 32 bytes')
    overlay=plan(CORE,UEFI,source_cache,key_path.read_bytes(),pin,floor)
    materialize(work/'stage',overlay)
    # Retain upstream Git metadata for Mu's submodule resolver, but patch
    # only the private clone. The original firmware checkout stays clean.
    source=work/'uefi-sheng'
    subprocess.run(['git','clone','-q','--no-hardlinks','--no-checkout',UEFI,source],check=True)
    expected=tomllib.loads((ROOT/'configs/companion-pins.toml').read_text())['companion']['uefi']['commit']
    subprocess.run(['git','-C',source,'checkout','--quiet','--detach',expected],check=True)
    require(text_file(source/MEMORY)==text_file(UEFI/MEMORY),'Unexpected firmware mapping')
    (source/MEMORY).write_bytes(overlay.memory)
    (work/'owner.sha256').write_text(pin+'\n')


if __name__=='__main__':
    if len(sys.argv)==7 and sys.argv[1]=='prepare':
        prepare(Path(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]),sys.argv[5],int(sys.argv[6]))
    elif len(sys.argv)>3 and sys.argv[1]=='release':
        sys.path.insert(0,str(CORE/'scripts'))
        release(CORE,sys.argv[2:])
    else:
        sys.exit('Use the explicit --ota-owner maintenance build option.')
