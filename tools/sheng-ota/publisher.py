#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Sign existing artifacts locally. Desktop releases require macOS codesign."""
import argparse
import getpass
import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
import warnings

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE=Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0,str(HERE))
import apps
import channel
from channel import require
from ota_state import hash_file, no_core
import ota_package


def require_desktop_host():
    require(sys.platform=='darwin','Desktop publishing requires macOS codesign')


def verify_desktop(files,revision):
    """Check the exact signed bundles the installer will recreate, without running them."""
    require_desktop_host()
    apps._validate(files,revision)
    with tempfile.TemporaryDirectory(prefix='.sheng-codesign-') as work:
        stage=Path(work)
        for name in sorted(apps._directories(apps.APP_FILES)):
            (stage/name).mkdir(mode=0o700)
        for name in apps.APP_FILES:
            apps._write(stage/name,files[name],name)
        apps._signatures(stage)


def private_key(path):
    st=path.lstat()
    require(path.is_absolute() and path.resolve(strict=True)==path and not path.is_relative_to(HERE.parents[1])
            and stat.S_ISREG(st.st_mode) and st.st_nlink==1 and 0<st.st_size<16384 and
            (os.name!='posix' or (st.st_uid==os.geteuid() and not st.st_mode&0o077)),
            'Use a protected signing key outside the source tree')
    require(sys.stdin.isatty(),'An interactive owner session is required for signing')
    pem=path.read_bytes()
    require(pem.startswith(b'-----BEGIN ENCRYPTED PRIVATE KEY-----'),'An encrypted PKCS8 signing key is required')
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        password=getpass.getpass('Release signing key passphrase: ').encode('utf-8')
    key=serialization.load_pem_private_key(pem,password=password)
    require(isinstance(key,Ed25519PrivateKey),'Expected Ed25519')
    return key


def sign(signer, fingerprint, seq, revision, sources, expires, *, image=None, now=None):
    channel.check_head(seq,revision)
    key=signer.public_key().public_bytes_raw()
    require(channel.fingerprint(key)==fingerprint,'Signing key and expected owner differ')
    require(set(sources) in (set(channel.DESKTOP),{channel.KERNEL},set(channel.LIMITS)),
            'Only a complete desktop set or an encrypted kernel is supported')
    files={name:hash_file(path,channel.LIMITS[name]) for name,path in sources.items()}
    if channel.DESKTOP[0] in files:
        extracted={}
        for name in channel.DESKTOP:
            payload=sources[name].read_bytes()
            require(len(payload)==files[name]['bytes'] and hashlib.sha256(payload).hexdigest()==files[name]['sha256'],
                    'Desktop archive changed')
            extracted.update(apps._unpack(payload,apps.PACKAGES[name]))
        verify_desktop(extracted,revision)
    if channel.KERNEL in files:
        require(image and image.revision==revision,'No matching verified boot')
        msg=channel.ticket_message(key,seq,revision,len(image.packed),hashlib.sha512(image.packed).digest(),image.floor)
        ticket=msg+signer.sign(msg)
        ota_package.journal.verify_payload(image.packed,key,ticket)
        files[channel.KERNEL].update(ticket=channel.text64(ticket),image_bytes=image.image_bytes,
                                     manifest_sha256=hashlib.sha256(image.manifest).hexdigest(),
                                     image_sha256=image.image_sha256)
    issued=int(time.time()) if now is None else now
    doc=dict(schema=1,sequence=seq,revision=revision,target=channel.PROFILE,files=files,issued=issued,expires=expires)
    raw=channel.envelope(channel.validate(doc,key,issued),signer)
    require(channel.authenticate(raw,key,issued)==doc,'Local signature check failed')
    return raw


def assemble(args,signer):
    directory=args.out
    require(directory.is_absolute() and not os.path.lexists(directory) and
            directory.parent.resolve(strict=True)==directory.parent and
            not directory.is_relative_to(HERE.parents[1]),'New release path required outside the repository')
    require(type(args.days) is int and 1<=args.days<=31,'Invalid lifetime')
    require(bool(args.kernel) or bool(args.apps),'Select at least one component')
    sources={}
    if args.apps:
        # Reject a combined release on an unsupported host before decrypting.
        require_desktop_host()
        sources.update({name:args.apps/name for name in channel.DESKTOP})
    candidate=None
    before=None
    if args.kernel:
        require(args.identity and args.age and args.image_sha256,'Missing protected image inputs')
        key=signer.public_key().public_bytes_raw()
        before=hash_file(args.kernel,channel.LIMITS[channel.KERNEL])
        candidate=ota_package.candidate(args.kernel,args.identity,args.age,key,args.revision,
                                        args.image_sha256,directory=directory.parent)
        require(candidate.transport_sha256==args.transport_sha256,
                'Release differs from the trusted fixed firmware and device tree')
        sources[channel.KERNEL]=args.kernel
    require(all(p.resolve(strict=True)==p.absolute() for p in sources.values()),'Links are not release inputs')
    now=int(time.time())
    envelope=sign(signer,args.fingerprint,args.sequence,args.revision,sources,now+args.days*86400,image=candidate,now=now)
    signed=channel.authenticate(envelope,signer.public_key().public_bytes_raw(),now)
    if before:
        require(before=={k:signed['files'][channel.KERNEL][k] for k in before},'Encrypted output changed')
    # No input directory copy. Only pinned public ZIPs and age ciphertext
    # can enter this folder. Publish the catalogue last, never private keys.
    directory.mkdir(mode=0o700)
    for name,src in sources.items():
        dst=directory/name
        with src.open('rb') as f,dst.open('xb') as out:
            shutil.copyfileobj(f,out,1024*1024)
            out.flush()
            os.fsync(out.fileno())
        require(hash_file(dst,channel.LIMITS[name])=={k:signed['files'][name][k] for k in ('bytes','sha256')},
                'Published artifact changed')
    with (directory/'release.json').open('xb') as out:
        require(out.write(envelope)==len(envelope),'Short catalogue write')
        out.flush()
        os.fsync(out.fileno())
    require((directory/'release.json').read_bytes()==envelope,'Release readback failed')
    return signed


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--signing-key',type=Path,required=True)
    parser.add_argument('--fingerprint',required=True)
    parser.add_argument('--revision',required=True)
    parser.add_argument('--sequence',type=int,required=True)
    parser.add_argument('--days',type=int,default=7)
    parser.add_argument('--apps',type=Path,help='Desktop ZIP directory. Requires macOS codesign verification.')
    parser.add_argument('--kernel',type=Path,help='Already encrypted sheng-8gb.tar.age')
    parser.add_argument('--age',type=Path)
    parser.add_argument('--identity',type=Path)
    parser.add_argument('--image-sha256')
    parser.add_argument('--transport-sha256',help='Trusted ota_transport_sha256 of the installed bootstrap')
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    if args.kernel:
        if not channel.SHA.fullmatch(args.transport_sha256 or '') or not channel.SHA.fullmatch(args.image_sha256 or ''):
            parser.error('Kernel publishing needs --image-sha256 and --transport-sha256')
    elif any((args.identity,args.age,args.image_sha256,args.transport_sha256)):
        parser.error('Kernel inputs require --kernel')
    os.umask(0o077)
    if args.apps and sys.platform!='darwin':
        print('Desktop publishing requires macOS codesign.',file=sys.stderr)
        return 2
    try:
        no_core()
        key=private_key(args.signing_key)
        require(channel.fingerprint(key.public_key().public_bytes_raw())==args.fingerprint,'Unexpected owner')
        doc=assemble(args,key)
        print('Signed existing release',doc['sequence'],doc['revision'],'artifacts',len(doc['files']))
        print('Distribution folder ready. No upload or build performed.')
        return 0
    except (Exception, KeyboardInterrupt):
        print('Release not approved. Check existing assets, owner, key permissions, version and signatures.',file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
