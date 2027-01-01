#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Create a local encrypted Ed25519 signing identity or recover its public half."""
import argparse
import getpass
import os
from pathlib import Path
import stat
import sys
import warnings

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from channel import fingerprint, require
import ota_state
import publisher
import transport


def external(target):
    require(target.is_absolute() and target.parent.resolve(strict=True)==target.parent
            and not os.path.lexists(target) and not target.is_relative_to(HERE.parents[1])
            and not any(os.path.lexists(p/'.git') for p in target.parents),
            'Choose a new path outside all checkouts')
    if os.name=='nt':
        require(not str(target).startswith('\\') and not target.is_reserved()
                and ':' not in str(target)[len(target.drive):] and
                all(not p.endswith((' ','.')) for p in target.parts),
                'Local drive path required')
    else:
        ota_state.folder(target.parent,private=False)


def record(target,data):
    flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0)
    with os.fdopen(os.open(target,flags,0o600),'wb') as out:
        require(out.write(data)==len(data),'Short key write')
        out.flush()
        os.fsync(out.fileno())
    info=target.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_size==len(data)
            and target.read_bytes()==data,'Key readback failed')
    if os.name=='posix':
        require(info.st_uid==os.geteuid() and stat.S_IMODE(info.st_mode)==0o600,'Unsafe key permissions')
        ota_state.sync(target.parent)


def create(directory):
    external(directory)
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        secret=getpass.getpass('New offline release signing passphrase: ').encode('utf-8')
        require(16<=len(secret)<=1023 and secret.strip() and b'\0' not in secret,
                'Use a long, nonempty signing passphrase')
        require(getpass.getpass('Repeat signing passphrase: ').encode('utf-8')==secret,
                'Passphrases differ')
    signer=Ed25519PrivateKey.generate()
    public=signer.public_key().public_bytes_raw()
    encrypted=signer.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                   serialization.BestAvailableEncryption(secret))
    check=serialization.load_pem_private_key(encrypted,password=secret)
    require(check.public_key().public_bytes_raw()==public,'Encrypted key readback failed')
    del check,secret,signer
    directory.mkdir(mode=0o700)
    if os.name=='posix':
        ota_state.folder(directory)
        ota_state.sync(directory.parent)
    record(directory/'owner-signing.pem',encrypted)
    record(directory/'owner.pub',public)
    return fingerprint(public)


def export(source,output):
    external(output)
    public=publisher.private_key(source).public_key().public_bytes_raw()
    record(output,public)
    return fingerprint(public)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    commands=parser.add_subparsers(dest='mode',required=True)
    new=commands.add_parser('create',allow_abbrev=False)
    new.add_argument('--new-directory',type=Path,required=True)
    recover=commands.add_parser('export-public',allow_abbrev=False)
    recover.add_argument('--signing-key',type=Path,required=True)
    recover.add_argument('--out',type=Path,required=True)
    check=commands.add_parser('fingerprint',allow_abbrev=False)
    check.add_argument('--public-key',type=Path,required=True)
    args=parser.parse_args(argv)
    mask=os.umask(0o077)
    try:
        if args.mode=='fingerprint':
            pin=fingerprint(transport.read_small(args.public_key,max_bytes=32))
        else:
            require(sys.stdin.isatty() and sys.stderr.isatty() and
                    (os.name!='posix' or os.getuid()==os.geteuid()!=0),'Use an ordinary local terminal')
            ota_state.no_core()
            pin=(create(args.new_directory) if args.mode=='create'
                 else export(args.signing_key,args.out))
        print('Ed25519 public key SHA-256',pin)
        return 0
    except (Exception,KeyboardInterrupt):
        print('Stopped. Check the operator session, local paths and passphrase. Preserve any new files.',
              file=sys.stderr)
        return 2
    finally:
        os.umask(mask)


if __name__=='__main__':
    raise SystemExit(main())
