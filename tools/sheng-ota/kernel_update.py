#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Explicit on-tablet kernel operations. Always leaves reboot to the owner."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys

HERE=Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0,str(HERE))
from channel import KERNEL, authenticate, binary, decode, encode, fingerprint, generation, read_ticket, require
from ota_state import locked, no_core, private_read, save, sync
from updater import Client, tablet
import ota_package

HELPER=Path('/Library/PrivilegedHelperTools/org.unixnu.sheng-ota')
ENV={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','LC_ALL':'C'}
ACTIONS={'stage':1,'confirm':2,'rollback':3}
NONE=3
BOOT=re.compile(r'sheng-ota-boot/v1/([a-f0-9]{64}) mode=([0-4]) generation=([1-9]\d{0,18}) floor=(0|[1-9]\d{0,15})')
LEDGER=re.compile(r'version=1 sequence=([1-9]\d{0,18}) ceiling=(0|[1-9]\d{0,15}) bank=([013]) '
                  r'pending=([013]) previous=([013]) attempts=([012]) matched=([01])')
REV=re.compile(r'sheng/26C5035r/8gb/16k/([0-9a-f]{40})')


class Uncertain(RuntimeError):
    pass


def line(*cmd):
    return subprocess.check_output(cmd,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=12,
                                   env=ENV).decode('ascii').strip()


def read(name):
    return line('/usr/sbin/sysctl','-n','kern.unixnu_'+name)


def device():
    tablet()
    result=BOOT.fullmatch(read('ota_boot'))
    tag=REV.fullmatch(read('sheng_build'))
    require(result and tag and read('sheng_variant')=='sheng-features/v1/encoder=0' and
            read('data_store')=='version=1 state=2 fault=0','Missing active OTA handoff or writable persistent Data')
    require(os.stat('/dev/console').st_uid==os.getuid() and
            line('/usr/bin/pgrep','-u',str(os.getuid()),'-x','Finder').isdigit(),
            'Run in the active Finder desktop session')
    require(int(result[3])<2**63 and int(result[4])<2**53-1,'Invalid handoff values')
    return dict(key=result[1],mode=int(result[2]),count=int(result[3]),revision=tag[1],floor=int(result[4]))


def parse_ledger(line_):
    m=LEDGER.fullmatch(line_)
    require(m,'No complete journal status')
    state=dict(zip(('count','high','good','pending','previous','attempts','matched'),map(int,m.groups())))
    require(state['count']<2**63 and state['high']<2**53,'Out-of-range ledger')
    g,p,b=state['good'],state['pending'],state['previous']
    require((p==NONE or (p!=g and b==NONE)) and (b==NONE or (g!=NONE and b!=g)) and
            (p!=NONE or not state['attempts']),'Inconsistent ledger')
    return state


def trusted_helper():
    for path in (HELPER.parent.parent,HELPER.parent,HELPER):
        info=path.lstat()
        require(info.st_uid==0 and not info.st_mode&0o022 and
                (stat.S_ISREG(info.st_mode) and info.st_gid==0 and stat.S_IMODE(info.st_mode)==0o755 and
                 info.st_nlink==1 if path==HELPER
                 else stat.S_ISDIR(info.st_mode)), 'The root-owned OTA helper is missing or unsafe')
    return str(HELPER)


def privileged(action,payload=None):
    require(action in (*ACTIONS,'status'),'Unknown operation')
    tool=trusted_helper()
    # Explicit action only. No password is accepted through this process.
    # A user may establish sudo authorization in this Terminal beforehand.
    result=subprocess.run(['/usr/bin/sudo','-n','--',tool,action],input=payload if payload is not None else b'',
                          capture_output=True,env=ENV,timeout=240)
    require(result.returncode==0,'The system did not confirm the operation')
    return result.stdout.decode('ascii').strip()


def status():
    return parse_ledger(privileged('status'))


def message(action,system,ticket=None):
    require(action in ACTIONS and ((action=='stage')==(ticket is not None)), 'Wrong action')
    if ticket is None: ticket=bytes(256)
    require(len(ticket)==256,'Ticket size')
    header=struct.pack('<8sIIQ20s20x',b'SHOTACT1',ACTIONS[action],system['mode'],system['count'],
                       bytes.fromhex(system['revision']))+ticket
    require(len(header)==320,'Invalid control envelope')
    return header


def verify_installed(manifest):
    verify=HERE.parents[1]/'scripts/maintenance-verify.sh'
    report=line('/bin/bash',str(verify),str(manifest)).splitlines()
    for name in ('wireless','wireless_job','wireless_config','audio','metal'):
        require(report.count(name+'=match')==1,'Installed files differ from the expected payload')


def healthy(before,system,entry):
    trial=system['mode'] in (1,2)
    return (trial and before['pending']==system['mode']-1 and before['attempts']>0 and before['matched']
            and before['count']==system['count'] and before['high']==entry['sequence'] and
            system['revision']==entry['revision'])


def expected(before,action,sequence):
    require(action in ACTIONS,'Unknown action')
    value=before.copy()
    value.update(count=before['count']+1,attempts=0,matched=0)
    if action=='stage':
        require(before['pending']==NONE and sequence>before['high'],'Newer signed version required')
        value.update(high=sequence,pending=1 if before['good']==0 else 0,previous=NONE)
    elif action=='confirm':
        require(before['pending']!=NONE and before['attempts']>0,'No attempted boot')
        value.update(good=before['pending'],previous=before['good'],pending=NONE)
    else:
        require(before['good']!=NONE or before['pending']!=NONE,'Already on the embedded recovery')
        if before['pending']!=NONE: value.update(pending=NONE)
        else: value.update(good=before['previous'],previous=NONE)
    return value


def receipt_for(obj,action,selection):
    candidate=obj['kernel']
    if candidate and candidate['sequence']==selection: return candidate
    if action=='rollback' and obj['active'] and obj['active']['sequence']==selection:
        return obj['active']
    raise ValueError('No saved release matches this action')


def finish(obj,item,result,before):
    seq=item['sequence']
    if result=='confirmed' and (not obj['active'] or obj['active']['sequence']!=seq):
        obj['prior']=obj['active'] if before['good']!=NONE else None
        obj['active']=dict(item,state='confirmed')
    elif result=='staged':
        # A newly written inactive bank replaces any older fallback.
        obj['prior']=None
    elif result=='rolled-back' and before['pending']==NONE:
        if obj['active'] and obj['active']['sequence']==seq:
            obj['active']=obj['prior'] if before['previous']!=NONE else None
            obj['prior']=None
    if obj['kernel'] and obj['kernel']['sequence']==seq:
        obj['kernel']['state']=result
    return dict(sequence=seq,state=result,revision=item['revision'])


def cancelled_from_running(before,system):
    return (before['pending']!=NONE and not before['attempts'] and
            before['count']==system['count']+1 and not before['matched'] and
            system['mode'] in (0,3,4) and
            before['good']==(NONE if system['mode']==0 else system['mode']-3))


def verify_receipt(state,obj,item,system):
    """A saved catalogue may be expired when checking a past boot."""
    key=binary(obj['pin']['key'],32)
    signed=private_read(state.cache(item['sequence'])/'release.json')
    release=decode(signed).get('release')
    require(type(release) is dict and type(release.get('issued')) is int,'Malformed cached release')
    manifest=authenticate(signed,key,now=release['issued'])
    require(generation(manifest)==item['generation'] and manifest['sequence']==item['sequence'] and
            manifest['revision']==item['revision'] and KERNEL in manifest['files'],'Missing signed receipt')
    ticket=binary(manifest['files'][KERNEL]['ticket'],256)
    require(read_ticket(key,ticket)['floor']==system['floor'],'Receipt belongs to a different baseline')


def running_good(obj,system,ledger):
    active=obj['active']
    if system['mode']==0:
        return not active and ledger['good']==NONE
    return (system['mode'] in (3,4) and ledger['good']==system['mode']-3 and
            active is not None and system['revision']==active['revision'] and active['sequence']<=ledger['high'])


def fallback(state,obj,system,actual):
    """Recognize a firmware-only rollback. Never choose or write a boot bank."""
    active=obj['active']
    if not (actual['matched'] and actual['count']==system['count'] and
            actual['pending']==NONE and system['mode'] in (0,3,4)):
        return False
    if running_good(obj,system,actual):
        return False
    require(active and actual['previous']==NONE and actual['high']>=active['sequence'],
            'Unrecognized active kernel')
    verify_receipt(state,obj,active,system)
    if system['mode']==0:
        # require_bound already matched the running embedded revision.
        require(actual['good']==NONE,'Unexpected embedded selection')
        obj['active']=None
    else:
        prior=obj['prior']
        require(actual['good']==system['mode']-3 and prior and prior['revision']==system['revision']
                and prior['revision']!=active['revision'],'Unknown fallback kernel')
        verify_receipt(state,obj,prior,system)
        obj['active']=prior
    obj['prior']=None
    if obj['kernel']['sequence']==active['sequence']:
        obj['kernel']['state']='rolled-back'
    return True


def reconcile(state,obj,system,actual):
    """Repair only the local status after a client interruption or firmware fallback."""
    item=obj['kernel']
    require(item is not None,'No local kernel receipt')
    marker=state.directory/'transaction.json'
    if os.path.lexists(marker):
        pending=decode(private_read(marker))
        require(pending.keys()=={'action','before','entry','generation','sequence','revision'} and
                type(pending['before']) is dict and pending['before'].keys()==actual.keys() and
                all(type(v) is int for v in pending['before'].values()) and
                type(pending['sequence']) is int and type(pending['revision']) is str and
                re.fullmatch('[0-9a-f]{40}',pending['revision']), 'Malformed transaction record')
        action=pending['action']
        before=pending['before']
        applied=pending['entry']
        require(action in ACTIONS and type(applied) is dict and applied.keys()==item.keys() and
                applied['state'] in {'stage':('downloaded',),'rollback':('staged','confirmed'),
                                     'confirm':('staged',)}[action] and
                pending['generation']==applied['generation'] and applied['sequence']==pending['sequence'],
                'Foreign transaction')
        verify_receipt(state,obj,applied,system)
        item=applied
        after=expected(before,action,item['sequence'])
        result=item['state']
        if actual==before and ((system['count']==before['count'] and actual['matched']) or
                              (action=='rollback' and cancelled_from_running(before,system))):
            require(pending['revision']==system['revision'],'Foreign transaction')
        elif actual==after:
            require(pending['revision']==system['revision'],'Unexpected running revision after control write')
            result={'stage':'staged','confirm':'confirmed','rollback':'rolled-back'}[action]
        elif (actual['matched'] and actual['count']==system['count'] and actual['count']>after['count'] and
              system['mode']==0 and actual['high']==after['high'] and
              actual['good']==actual['pending']==actual['previous']==NONE and not actual['attempts']):
            # An interrupted operation may be followed by corruption of
            # both banks. Only an independently bound embedded cold boot
            # at the exact expected high-water mark resolves this case.
            result='rolled-back'
        elif action in ('rollback','confirm') and healthy(actual,system,item) and actual['count']>before['count']:
            # The prior confirmation/cancellation never took effect. The
            # firmware counted another genuine trial, so it is still pending.
            result='staged'
        elif (action in ('rollback','confirm') and before['pending']!=NONE and actual['pending']==NONE
              and actual['matched'] and actual['high']==before['high'] and
              actual['good']==before['good'] and actual['count']>=after['count'] and
              system['revision']!=item['revision']):
            result='rolled-back'
        elif (action=='stage' and actual['high']==item['sequence'] and
              actual['count']>after['count'] and actual['matched']):
            if healthy(actual,system,item):
                result='staged'
            else:
                require(actual['good']==before['good'] and actual['pending']==NONE and
                        system['revision']==pending['revision'],'Unrecognized fallback')
                result='rolled-back'
        elif (actual['count']==after['count'] and actual['matched'] and
              actual==dict(after,matched=1) and system['count']==actual['count']):
            require(action!='stage','An unattempted stage cannot be running')
            if action=='confirm':
                require(system['revision']==item['revision'] and system['mode'] in (3,4),'Unexpected running kernel')
            result='confirmed' if action=='confirm' else 'rolled-back'
        else:
            raise ValueError('Unrelated or unverified completion')
        if result!=item['state']:
            finish(obj,item,result,before)
        fallback(state,obj,system,actual)
        state.write(obj)
        marker.unlink()
        sync(state.directory)
        return dict(state=result,sequence=item['sequence'],revision=item['revision'])
    changed=fallback(state,obj,system,actual)
    if (item['state']=='staged' and actual['high']==item['sequence'] and actual['matched'] and
            actual['count']==system['count'] and actual['pending']==NONE and system['mode'] in (0,3,4)):
        require(system['revision']!=item['revision'] or system['mode']==0,'Unexpected active version')
        verify_receipt(state,obj,item,system)
        item['state']='rolled-back'
        changed=True
    if changed:
        state.write(obj)
    return dict(state=item['state'],sequence=item['sequence'],revision=item['revision'])


def operate(client,action,selection=None,approval=None,*,age=None,identity=None):
    state=client.state
    system=device()
    with locked(state.directory):
        obj=state.read()
        key=binary(obj['pin']['key'],32)
        require(system['key']==fingerprint(key),'Running update key does not match enrollment')
        before=status()
        if action=='inspect':
            return dict(boot=system['revision'],mode=system['mode'],journal=before)
        # A temporary boot also reports the embedded bank. Only a separate
        # successful fixed-boot observation permits persistent changes.
        import activate
        transport=activate.require_bound(state,system)
        if action=='reconcile':
            return reconcile(state,obj,system,before)
        marker=state.directory/'transaction.json'
        require(not os.path.lexists(marker),'Reconcile the previous transaction first')
        item=receipt_for(obj,action,selection)
        require(item and type(selection) is int and item['sequence']==selection and
                approval==f'{action}-{selection}' and action in ACTIONS,'Approve the exact action and revision')
        cancelling=action=='rollback' and item['state']=='staged' and cancelled_from_running(before,system)
        require(cancelling or (before['count']==system['count'] and before['matched']==1),
                'The running state changed. Review the journal first.')
        cache=state.cache(selection)
        raw=private_read(cache/'release.json')
        saved=decode(raw)['release']
        # Expiry limits acquiring and staging new code. After a trial has
        # started, local evidence must remain usable offline for recovery.
        doc=authenticate(raw,key,now=None if action=='stage' else saved['issued'])
        require(doc['sequence']==selection and item['revision']==doc['revision'] and
                generation(doc)==item['generation'],'Receipt does not identify this release')
        expected_state=expected(before,action,selection)
        request=message(action,system) if action!='stage' else None
        if action=='stage':
            require(local_inputs(identity,age) and item['state']=='downloaded' and system['mode'] in (0,3,4)
                     and obj['high']>=selection and before['high']<selection and running_good(obj,system,before),
                    'Wrong update state. Reconcile a firmware fallback before staging.')
            kernel=doc['files'][KERNEL]
            require(system['revision']!=doc['revision'],'Release already running')
            selected=ota_package.candidate(cache/KERNEL,identity,age,key,item['revision'],
                                         kernel['image_sha256'],directory=state.directory,expected=kernel)
            ticket=binary(kernel['ticket'],256)
            require(selected.transport_sha256==transport,
                    'The candidate needs a different fixed shim, firmware or device tree')
            require(selected.floor==system['floor'] and
                    ota_package.channel.read_ticket(key,ticket)['floor']==system['floor'],
                    'Running bootstrap and new kernel have different release floors')
            request=message(action,system,ticket)+selected.packed
            receipt=cache/'verified-boot.json'
            if os.path.lexists(receipt):
                require(private_read(receipt)==selected.manifest,'Cached private receipt changed')
            else:
                save(receipt,selected.manifest)
            authenticate(raw,key)
        elif action=='confirm':
            require(item['state']=='staged' and healthy(before,system,item),'Not the pending trial')
            receipt=cache/'verified-boot.json'
            require(hashlib.sha256(private_read(receipt)).hexdigest()==doc['files'][KERNEL]['manifest_sha256'],
                    'Saved installed-file evidence changed')
            verify_installed(receipt)
        else:
            require(item['state'] in ('staged','confirmed') and before['high']>=selection and
                    (cancelling or (item['state']=='staged' and healthy(before,system,item)) or
                     (item['state']=='confirmed' and system['mode'] in (3,4) and
                      obj['active']==item and before['pending']==NONE and
                      system['revision']==item['revision'])),'Cannot roll back an unrelated version')
        require(device()==system and state.read()==obj and status()==before,'State changed during operator checks')
        require(activate.require_bound(state,system)==transport,'Bootstrap changed during verification')
        save(marker,encode(dict(action=action,sequence=selection,revision=system['revision'],
                                generation=item['generation'],before=before,entry=item)))
        try:
            privileged(action,request)
            actual=status()
            require(actual==expected_state,'Unexpected readback')
            result=finish(obj,item,{'stage':'staged','confirm':'confirmed','rollback':'rolled-back'}[action],before)
            state.write(obj)
            marker.unlink()
            sync(state.directory)
        except (Exception, KeyboardInterrupt) as error:
            raise Uncertain('Preserve the current session. Inspect the last committed record before any retry.') from error
        return dict(result,automatic_reboot=False)


def local_inputs(identity,age):
    return isinstance(identity,Path) and isinstance(age,Path) and identity.is_absolute() and age.is_absolute()


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('action',choices=('inspect','reconcile',*ACTIONS))
    parser.add_argument('--sequence',type=int)
    parser.add_argument('--approve',help='Explicit action and signed number, for example stage-42')
    parser.add_argument('--identity',type=Path,help='Owner-only local age identity for staging')
    parser.add_argument('--age',type=Path,help='Absolute path of the trusted age executable')
    args=parser.parse_args()
    os.umask(0o077)
    try:
        no_core()
        require((args.action=='stage') or not (args.age or args.identity),'Decryption only for stage')
        print(json.dumps(operate(Client(),args.action,args.sequence,args.approve,age=args.age,identity=args.identity),
                         sort_keys=True))
        return 0
    except Uncertain:
        print('Outcome uncertain. Do not retry, restart or cut power. Inspect the journal and recovery options.',file=sys.stderr)
        return 3
    except (Exception,KeyboardInterrupt):
        print('Stopped. Check the enrolled owner, boot tag, state, storage, power and explicit authorization.',file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
