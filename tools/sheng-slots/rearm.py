#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Last-resort retry recovery for a sheng already stopped in bootloader fastboot.

The default is an offline plan. Never flash or reboot, never switch to the
other slot, never infer success or claim to have verified the installed bytes.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import repair
import slots
from sheng_gpt import need


def exhausted(values):
    for s in 'ab':
        need(values['slot-successful:'+s]=='no' and values['slot-unbootable:'+s]=='yes'
             and values['slot-retry-count:'+s]==0,
             'This operation only covers two explicitly unbootable, exhausted slots')


def guard(args):
    before=slots.snapshot(args.snapshot,bound=True)
    exhausted(before)
    slot=before['current-slot']
    build=repair.build_info(args)
    repair.authorized(args,build,before)
    # This independently held known image is a recovery input, never flashed.
    # Fastboot getvar cannot tell us whether that image is still installed.
    if args.original_2a3fb9c:
        with slots.regular(args.original_archive,slots.boot.MAX) as archive:
            need(hashlib.file_digest(archive,'sha256').hexdigest()==slots.boot.OLD_ARCHIVE,
                 'Original archive verification failed')
    else:
        base=args.manifest.parent
        need(args.manifest.name==slots.boot.MANIFEST,'Use the verified boot package directory')
        for path in (args.manifest,base/slots.boot.NAME,base/(slots.boot.NAME+'.sha256')):
            with slots.regular(path,slots.BOOT_BYTES):
                pass
        slots.boot.verify(base/slots.boot.NAME,args.expected_commit,args.expected_sha256)
    return before,slot


def live(binary,serial):
    raw,fields=slots.getvars(serial,executable=binary)
    return raw,dict(fields,device_tag=slots.device_tag(serial))


def readback(before,after):
    """Exactly one known boot selection may have gained attempts."""
    slot=before['current-slot']
    changed={'slot-unbootable:'+slot,'slot-retry-count:'+slot}
    need(set(before)==set(after) and all(before[k]==after[k] for k in before.keys()-changed)
         and after['slot-unbootable:'+slot]=='no' and 0<after['slot-retry-count:'+slot]<=7,
         'Bootloader did not confirm precisely the expected visible changes')


def accepted(reply, slot):
    lines=[v.strip() for v in reply.splitlines() if v.strip()]
    if lines and re.fullmatch(r'Finished\. Total time: [0-9]+(?:\.[0-9]+)?s',lines[-1]):
        lines.pop()
    return len(lines)==1 and bool(re.fullmatch(
        r"Setting current slot to '"+slot+r"'\s+OKAY\s+\[\s*[0-9]+(?:\.[0-9]+)?s\]",lines[0]))


def action(args):
    before,slot=guard(args)
    if not args.apply:
        need(not any((args.serial,args.confirm,args.attempt,args.unchanged)),
             'A plan never contacts fastboot')
        print(f'Offline plan only. Both slots exhausted. Previously observed fixed slot {slot} matches the selection.')
        print('Fastboot cannot validate installed content. A retry reset is not a success acknowledgement.')
        return 0
    need(args.serial and args.attempt and args.unchanged and
         args.confirm=='restore-retries-only-'+slot and slots.device_tag(args.serial)==before['device_tag'],
         'Missing explicit same-slot and unchanged-installation confirmation')
    _,extra=slots.fastboot.parse_snapshot(slots.read_file(args.snapshot,128*1024).decode('utf-8-sig').splitlines(),
                                          boot_bytes=slots.BOOT_BYTES)
    need(extra.get('serialno')==args.serial, 'Bootloader serial must match exactly')
    binary=shutil.which('fastboot.exe' if os.name=='nt' else 'fastboot')
    need(binary and os.path.isabs(binary),'Use trusted platform-tools on a private workstation')
    # Two complete snapshots, not a single current-slot query. Never use a
    # state captured before another reactivation attempt.
    for _ in range(2):
        _,now=live(binary,args.serial)
        need(now==before,'Device, topology or flags changed')
    receipt=args.attempt
    result=receipt.with_name(receipt.name+'.readback')
    identity=hashlib.sha256(json.dumps(before,sort_keys=True).encode('ascii')).hexdigest()
    marker=args.snapshot.parent/('retry-'+identity+'.sheng-slot.json')
    need(not os.path.lexists(result) and not os.path.lexists(receipt) and not os.path.lexists(marker),
         'This attempt or snapshot has already been used')
    # Publish a durable no-retry marker before the only state-changing command.
    evidence=(json.dumps(dict(operation='restore-attempts-only',slot=slot,
                   device_tag=before['device_tag'],boot_sha256=args.expected_sha256,
                   status='attempted-result-unconfirmed'),sort_keys=True)+'\n').encode('ascii')
    slots.publish(marker,evidence)
    slots.publish(receipt,evidence)
    try:
        _,now=live(binary,args.serial)
        need(now==before,'Device changed before the command')
        try:
            done=subprocess.run([binary,'-s',args.serial,'set_active',slot],stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=15,encoding='utf-8',errors='strict')
        except subprocess.TimeoutExpired:
            done=None
        # The bootloader may have accepted a command even if transport timed out.
        # Never issue another one as a fallback.
        raw,after=live(binary,args.serial)
        slots.publish(result,raw)
        need(done and done.returncode==0 and accepted(done.stdout,slot),'Bootloader acknowledgement not verified')
        readback(before,after)
    except (OSError,ValueError,subprocess.SubprocessError,KeyboardInterrupt):
        print('Outcome unconfirmed. Do not retry or reboot. Preserve fastboot and review readback if available.',file=sys.stderr)
        return 3
    print(f'Bootloader reports {after["slot-retry-count:"+slot]} retries on {slot}. Still not marked successful.')
    print('No boot or flash was performed. Validate the fixed boot separately before acknowledging it.')
    return 0


def main():
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument('--snapshot',required=True,type=Path)
    p.add_argument('--desktop',required=True,type=Path)
    p.add_argument('--expected-commit',required=True)
    p.add_argument('--expected-sha256',required=True)
    image=p.add_mutually_exclusive_group(required=True)
    image.add_argument('--manifest',type=Path)
    image.add_argument('--original-archive',type=Path)
    p.add_argument('--apply',action='store_true',help='Explicitly issue one bootloader set_active request')
    p.add_argument('--serial')
    p.add_argument('--attempt',type=Path,help='New private file to record this attempt')
    p.add_argument('--unchanged',action='store_true',help='No flash, image or layout change since the fixed boot')
    p.add_argument('--confirm',help='restore-retries-only-a or restore-retries-only-b, matching the known active slot')
    args=p.parse_args()
    args.original_2a3fb9c=bool(args.original_archive)
    try:
        return action(args)
    except (OSError,ValueError,subprocess.SubprocessError,RecursionError,ImportError,KeyboardInterrupt):
        print('Stopped. Verify the two exhausted flags, boot evidence, known backup and device binding.',file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
