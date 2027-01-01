# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Inspect only authenticated maintenance bundles. Never construct or flash a boot image."""
from contextlib import contextmanager,redirect_stdout
from dataclasses import dataclass
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import zlib

import channel
from channel import require
import geometry
import journal
from ota_state import hash_file

ROOT=Path(__file__).resolve().parents[2]
AGE_HEADER=b'age-encryption.org/v1\n'
TAR_LIMIT=channel.BANK_LIMIT+1024**2
# recovery.stage retains the original tar, its verification copy and all
# extracted members while the FAT reader writes a 256 MiB scratch file.
# Each of those three sets is bounded by TAR_LIMIT, including before the
# boot image's smaller bank limit is checked. Keep another 128 MiB free.
SPACE_REQUIRED=3*TAR_LIMIT+(256+128)*1024**2


def recovery_module():
    source=ROOT/'tools/sheng-recovery/recovery.py'
    spec=importlib.util.spec_from_file_location('private_sheng_recovery',source)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True,repr=False)
class Candidate:
    packed: bytes
    seed_id: bytes
    image_bytes: int
    image_sha256: str
    revision: str
    manifest: bytes
    floor: int
    transport_sha256: str


def verify_kernel(kernel,key,revision):
    pin=channel.fingerprint(key).encode('ascii')
    marker=b'sheng-ota-boot/v1/'+pin+b'\0'
    stamp=b'sheng/26C5035r/8gb/16k/'+revision.encode('ascii')+b'\0'
    require(kernel.count(b'sheng-ota-boot/')==1 and kernel.count(marker)==1 and
            stamp in kernel and b'sheng-features/v1/encoder=0\0' in kernel and
            b'sheng-features/v1/encoder=1\0' not in kernel,
            'Require a matching owner and baseline OTA-capable kernel')
    matches=re.findall(rb'sheng-ota-floor/v1/(0|[1-9][0-9]{0,15})\x00',kernel)
    require(kernel.count(b'sheng-ota-floor/')==1 and len(matches)==1 and int(matches[0])<channel.MAX_SEQ,
            'Require a unique OTA baseline marker')
    return int(matches[0])


def from_verified_package(module,package,key,revision,expected):
    boot=module.boot
    require(package.receipt['kind']=='source','A release must be a normal source build')
    compact=package.files[boot.NAME].read_bytes()
    manifest=package.files[boot.MANIFEST].read_bytes()
    record=channel.decode(manifest)
    require(record['schema']==2 and record['kind']=='source' and record['features']['encoder'] is False and
            record['kernel_commit']==revision and record['image_sha256']==expected and
            record['image_bytes']==len(compact)<=channel.BANK_LIMIT and
            hashlib.sha256(compact).hexdigest()==expected,'Unexpected maintenance build')
    # stage() already validates SHA, EFI, FAT, the exact menu and original
    # installation seed. Keep only the packed FAT from the old boot ABI.
    header,prefix,dtb,_,raw=boot.unpack(compact)
    transport=boot.ota_transport_sha256(prefix,dtb)
    require(record['features'].get('ota_transport_sha256')==transport,'Wrong boot transport digest')
    def metadata(fs):
        kernel=fs.readbytes(boot.KERNEL)
        floor=verify_kernel(kernel,key,revision)
        with redirect_stdout(io.StringIO()):
            boot.check_board_addon(fs.readbytes(boot.KERNEL+'.gpuaddon'))
        seed=fs.readbytes(boot.DATA)
        require(hashlib.sha256(seed).hexdigest()==boot.SEED_SHA,'Wrong installation seed')
        return geometry.seed_identity(seed),floor
    identity,floor=boot.visit_payload(raw,metadata)
    del raw
    size=struct.unpack_from('<I',header,8)[0]
    stream=zlib.decompressobj(31)
    arm=stream.decompress(compact[boot.PAGE:boot.PAGE+size],boot.MAX)
    require(stream.eof and arm[:len(prefix)]==prefix and arm[len(prefix):].startswith(boot.MAGIC),
            'Incorrect embedded payload')
    return Candidate(arm[len(prefix):],identity,len(compact),expected,revision,manifest,floor,transport)


@contextmanager
def decrypt(archive,identity,age,folder):
    """Use age with a separate, explicit identity and bounded private plaintext."""
    require(age.is_absolute() and identity.is_absolute() and identity.resolve(strict=True)==identity,
            'Select a trusted age executable and a local decryption identity')
    age=age.resolve(strict=True)
    tool=age.lstat()
    require(stat.S_ISREG(tool.st_mode) and not age.is_relative_to(ROOT) and
            not identity.is_relative_to(ROOT) and not age.is_relative_to(folder)
            and not identity.is_relative_to(folder) and
            (os.name!='posix' or (os.access(age,os.X_OK) and tool.st_uid in (0,os.geteuid()) and
                                  not tool.st_mode & 0o6022)),
            'Use a trusted age executable outside the source and staging trees')
    st=identity.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size<=16384 and
            (os.name!='posix' or (st.st_uid==os.geteuid() and not st.st_mode&0o077)),
            'Decryption identity is missing or not private')
    # Accept native age identities only. The file is supplied by the owner,
    # never by a URL, release manifest or bundle.
    lines=identity.read_bytes().splitlines()
    keys=[v for v in lines if v and not v.startswith(b'#')]
    require(len(keys)==1 and re.fullmatch(rb'AGE-SECRET-KEY-(?:PQ-)?1[A-Z0-9]{40,4800}',keys[0]),
            'Expected a single native age key')
    del keys,lines
    with archive.open('rb') as source:
        require(source.read(len(AGE_HEADER))==AGE_HEADER,'Expected an encrypted age file')
        source.seek(0)
        env={'PATH':'/usr/bin:/bin','LC_ALL':'C','TMPDIR':str(folder)}
        if os.name=='nt':
            env.update(SystemRoot=os.environ['SystemRoot'],TEMP=str(folder),TMP=str(folder))
        proc=subprocess.Popen([str(age),'-d','-i',str(identity)],stdin=source,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,env=env)
        tar=folder/'input.tar'
        # A timeout on wait() alone would not bound a blocked pipe read.
        deadline=threading.Timer(120,proc.kill)
        deadline.daemon=True
        try:
            deadline.start()
            total=0
            with proc.stdout as stream,tar.open('xb') as out:
                while True:
                    part=stream.read(1024*1024)
                    if not part: break
                    total+=len(part)
                    require(total<=TAR_LIMIT and out.write(part)==len(part),'Oversized private archive')
            require(proc.wait(timeout=20)==0 and total>0,'age decryption failed')
            deadline.cancel()
            yield tar
        finally:
            deadline.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            tar.unlink(missing_ok=True)


def candidate(archive,identity,age,key,revision,image_sha,*,directory,expected=None):
    require(channel.REVISION.fullmatch(revision) and channel.SHA.fullmatch(image_sha),'Invalid requested build')
    before=hash_file(archive,channel.LIMITS[channel.KERNEL])
    if expected is not None:
        require(before=={k:expected[k] for k in ('sha256','bytes')},'Encrypted input changed')
    require(shutil.disk_usage(directory).free>SPACE_REQUIRED,'Not enough private verification space')
    recovery=recovery_module()
    with tempfile.TemporaryDirectory(prefix='.candidate-',dir=directory) as tmp:
        path=Path(tmp)
        # The shared FAT inspector creates its own temporary directory.
        # Keep it on the same private volume, including on an offline host.
        old=tempfile.tempdir
        try:
            tempfile.tempdir=str(path)
            with decrypt(archive,identity,age,path) as tar:
                package=recovery.stage(tar,path,revision,image_sha)
            result=from_verified_package(recovery,package,key,revision,image_sha)
        finally:
            tempfile.tempdir=old
    require(hash_file(archive,channel.LIMITS[channel.KERNEL])==before,'Encrypted file changed during inspection')
    if expected is not None:
        require(result.image_bytes==expected['image_bytes'] and
                hashlib.sha256(result.manifest).hexdigest()==expected['manifest_sha256'],
                'Signed image length or manifest mismatch')
        info=journal.verify_payload(result.packed,key,channel.binary(expected['ticket'],256))
        require(info['floor']==result.floor,'Boot baseline differs from the release')
    return result
