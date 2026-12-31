#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""One-time acknowledgement of a verified fixed macOS boot on sheng Linux.

prepare only reads the device and saves evidence. A write requires a separate,
explicit command and validated off-device copies of both boot partitions.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import subprocess

import linux_capture as linux
import slot_transaction as tx
import slots
from sheng_gpt import SECTOR, inspect, match, need

BACKUP = 'before.sgpt'
READBACK = 'after.sgpt'


def build_info(args):
    if args.original_2a3fb9c:
        # The immutable Actions image, not RC1 and not an arbitrary legacy kernel.
        return dict(image_bytes=slots.REFERENCE_BYTES, image_sha256=slots.boot.OLD_IMAGE,
                    kernel_commit=slots.boot.OLD_COMMIT)
    build = slots.manifest(args.manifest)
    need(build['schema']==2 and not build['features']['encoder'],
         'Require a normal maintenance build with a feature record')
    return build


def authorized(args, build, values):
    """Bind a prior desktop observation and an independently trusted image to one slot."""
    need(args.expected_sha256 == build['image_sha256'] and args.expected_commit == build['kernel_commit'],
         'Trusted boot SHA or device revision differs')
    record = json.loads(slots.read_file(args.desktop,4096),object_pairs_hook=slots.unique)
    expected = dict(device_tag=values['device_tag'], slot=values['current-slot'], source='fixed',
                    desktop=True, persistent_data=True, image_sha256=args.expected_sha256,
                    sheng_build='sheng/26C5035r/8gb/16k/'+args.expected_commit)
    if args.original_2a3fb9c:
        # A historical boot has no kernel identity export. Require an explicit
        # statement that this particular pinned archive was the fixed install.
        expected.update(sheng_build='legacy-2a3fb9c', original_archive_sha256=slots.boot.OLD_ARCHIVE)
    need(isinstance(record,dict) and record.get('desktop') is True and record.get('persistent_data') is True
         and record==expected, 'No matching fixed-boot and persistent Data observation')


def evidence(meta, window, values, build):
    need(meta['slot']==values['current-slot'] and meta['device_tag']==values['device_tag'],
         'Snapshot and capture identify different devices or slots')
    need((meta['image_sha256'],meta['image_bytes'])==(build['image_sha256'],build['image_bytes']),
         'Installed boot does not match the trusted package')
    match(window,meta['blocks'],values)
    return tx.transaction_plan(window,meta['blocks'],meta['slot'])


def private_folder(path):
    slots.local_path(path)
    need(path.resolve(strict=True)==path.absolute() and path.is_dir() and
         not path.resolve().is_relative_to(slots.ROOT), 'Choose a private folder outside the repository')
    st=path.stat()
    need(st.st_uid==os.geteuid() and not st.st_mode & 0o077, 'Use an owner-only directory on separate storage')
    return st


def check_medium(folder, nodes):
    """Reject memory/tmp filesystems and any UFS device on the tablet."""
    st=private_folder(folder)
    mount=Path('/sys/dev/block') / f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'
    device=mount.resolve(strict=True)
    need('1d84000.ufshc' not in device.parts and 'virtual' not in device.parts and
         all(node.disk.name not in device.parts for node in nodes.values()),
         'Backups require independent physical storage')


def save_partitions(folder, source, meta, original):
    for slot,part in inspect(original,meta['blocks']).items():
        target=folder / f'boot_{slot}.full'
        digest=hashlib.sha256()
        with target.open('xb') as out:
            for pos in range(0,part.size,1024**2):
                length=min(1024**2,part.size-pos)
                data=source(part.first*SECTOR+pos,length)
                need(len(data)==length and out.write(data)==length,'Short boot backup')
                digest.update(data)
            out.flush()
            os.fsync(out.fileno())
        need(digest.hexdigest()==meta['boot_'+slot+'_sha256'], 'Content changed during backup')
        slots.verify_rollback(target, digest.hexdigest())


def prepare(folder, values, build):
    """Do all reads and reversible preparation before accepting a write command."""
    nodes=linux.discover()
    check_medium(folder,nodes)
    need(not any(folder.iterdir()), 'Use a new empty private backup directory')
    captured, window=linux.capture(build['image_bytes'])
    raw=slots.pack(captured,window)
    meta, _=slots.unpack(raw)
    changes=evidence(meta,window,values,build)
    if not changes:
        print('The verified active slot is already successful. Nothing to mark.')
        return
    need(tx.binding(meta,window)==nodes, 'Boot device changed')
    node=nodes['boot_a']
    need(shutil.disk_usage(folder).free > 2*slots.BOOT_BYTES + 1024**2, 'Insufficient space for rollback copies')
    with os.fdopen(os.open(node.disk,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC),'rb',buffering=0) as source:
        linux.check_node(os.fstat(source.fileno()),node.dev)
        def read(offset,length):
            return os.pread(source.fileno(),length,offset)
        need(linux.read_windows(read,node.blocks)==window,'GPT changed before backup')
        save_partitions(folder,read,meta,window)
        need(tx.binding(meta,window)==nodes and linux.read_windows(read,node.blocks)==window,
             'Device or table changed during backup')
    # Publish metadata only after the whole rollback files read back correctly.
    slots.publish(folder / BACKUP,raw)
    print(f'Prepared a read-only backup for slot {meta["slot"]}. backup_sha256={slots.digest(raw)}')


def commit(args, values, build):
    folder=args.folder
    raw=slots.read_file(folder/BACKUP,slots.PACK_SIZE)
    need(slots.digest(raw)==args.backup_sha256,'Original GPT backup hash mismatch')
    meta, window=slots.unpack(raw)
    changes=evidence(meta,window,values,build)
    need(changes,'No mark required for this original GPT')
    slot=meta['slot']
    undo=args.action=='recover'
    phrase=('recover-interrupted-' if undo else 'mark-successful-')+slot
    need(args.confirm==phrase,'Explicit confirmation does not match this operation and active slot')
    check_medium(folder,tx.binding(meta,window))
    for s in 'ab':
        slots.verify_rollback(folder/f'boot_{s}.full',meta['boot_'+s+'_sha256'],build if s==slot else None)
    target=folder/('restored.sgpt' if undo else READBACK)
    need(not any(os.path.lexists(folder/name) for name in ('restored.sgpt',READBACK)),
         'This transaction is closed. Use fresh evidence and a new backup for any later attempt.')
    if not undo:
        # Includes an independent qbootctl comparison, before any writable open.
        live, current=linux.capture(build['image_bytes'])
        need(live==meta,'Live payloads, slot or geometry changed')
        if current==changes[-1]:
            slots.publish(target,slots.pack(meta,current))
            print('Exact success mark already present. Saved readback without opening for write.')
            return
        need(current==window,'GPT changed after backup. Do not retry on a partial table.')
    # Recovery cannot depend on qbootctl interpreting a torn primary. It
    # instead requires the exact original, original payloads and a recognized
    # interrupted transition. The writer independently checks the other copy.
    try:
        with tx.exclusive(meta,window) as disk:
            result=tx.execute(disk,window,meta['blocks'],slot,undo=undo)
        live, observed=linux.capture(build['image_bytes'])
        need(live==meta and observed==result,'Independent readback did not match')
        slots.publish(target,slots.pack(meta,observed))
    except (ValueError,OSError,subprocess.SubprocessError,KeyboardInterrupt) as error:
        raise tx.Interrupted('Result unconfirmed. Preserve this session and both backups. No restart or retry.') from error
    if undo:
        print('Original tables verified. The original slot still needs a successful mark.')
    else:
        print(f'Verified bit 54 of boot_{slot} and both table CRCs. No switch, retry reset or reboot performed.')
        print('Confirm bootloader state independently before any cold-boot acceptance test.')


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    modes=parser.add_subparsers(dest='action',required=True)
    for verb in ('prepare','apply','recover'):
        p=modes.add_parser(verb,allow_abbrev=False)
        for field in ('snapshot','desktop','folder'):
            p.add_argument('--'+field,type=Path,required=True)
        choice=p.add_mutually_exclusive_group(required=True)
        choice.add_argument('--manifest',type=Path)
        choice.add_argument('--original-2a3fb9c',action='store_true')
        p.add_argument('--expected-commit',required=True)
        p.add_argument('--expected-sha256',required=True)
        if verb!='prepare':
            p.add_argument('--backup-sha256',required=True)
            p.add_argument('--confirm',required=True)
    args=parser.parse_args()
    try:
        tx.require_linux()
        os.umask(0o077)
        build=build_info(args)
        values=slots.snapshot(args.snapshot,bound=True)
        authorized(args,build,values)
        if args.action=='prepare':
            prepare(args.folder,values,build)
        else:
            commit(args,values,build)
        return 0
    except tx.Interrupted as error:
        print(error,file=sys.stderr)
        return 3
    except (OSError,ValueError,UnicodeError,subprocess.SubprocessError,RecursionError,KeyboardInterrupt):
        print('Stopped. Check the trusted snapshot, fixed desktop, payload, device and backup evidence.',file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
