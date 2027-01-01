#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Update user files only. Never requests root or writes a raw device."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

HERE=Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0,str(HERE))

import apps
import channel
from channel import require
from ota_state import State, NotEnrolledError, folder, hash_file, locked, private_read, real_home, save, sync
import transport


def tablet():
    require(sys.platform=='darwin' and platform.machine()=='arm64' and os.getuid()==os.geteuid()!=0,
            'Use the regular arm64 macOS desktop session')
    def output(*args):
        return subprocess.check_output(args,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                       timeout=6,env={'PATH':'/usr/bin:/bin','LC_ALL':'C'}).decode('ascii').strip()
    require(output('/usr/bin/sw_vers','-buildVersion')=='26C5035r' and
            output('/usr/sbin/sysctl','-n','hw.pagesize')=='16384' and
            6*1024**3<=int(output('/usr/sbin/sysctl','-n','hw.memsize'))<=8*1024**3,
            'Requires the 8 GiB 26C5035r maintenance installation')
    # Both read-only probes predate the build tag. Keep 2a3fb9c eligible
    # for desktop updates and downloads, even when unprovisioned for OTA.
    domains=output('/usr/sbin/sysctl','-n','kern.unixnu_cpufreq').splitlines()
    charger=output('/usr/sbin/sysctl','-n','kern.unixnu_charger_diag').splitlines()
    expected=('version=1 available=', 'd0 cpus=0-2 cores=A510/E ',
              'd1 cpus=3-6 cores=A715+A710/M ', 'd2 cpus=7 cores=X3/P ')
    require(len(domains)>=4 and all(row.startswith(prefix) for row,prefix in zip(domains,expected))
            and all(sum(row.startswith(prefix) for row in charger)==1
                    for prefix in ('battery: st=', 'battery-raw: cap=', 'charger: on=')),
            'Requires the sheng board diagnostics')


def valid_blob(path,entry):
    expected={k:entry[k] for k in ('bytes','sha256')}
    info=path.lstat()
    require(info.st_uid==os.geteuid() and not info.st_mode & 0o077 and hash_file(path,entry['bytes'])==expected,
            'Artifact not found or changed')


class Client:
    def __init__(self,offline=None):
        self.state=State(real_home())
        self.offline=None if offline is None else Path(offline)
        self.preview=None
        self.desktop_token=None

    def status(self):
        state=self.state.read()
        desktop=apps.status(self.state.desktop)
        kernel=state['kernel']
        if kernel:
            folder_=self.state.cache(kernel['sequence'])
            record=private_read(folder_/'release.json')
            # Status does not authorize installation. An older receipt can be displayed
            # offline, including after a catalogue expiry. Only a current check can act.
            payload=channel.decode(record)
            signed=payload.get('release')
            require(type(signed) is dict and type(signed.get('issued')) is int,'Missing saved release')
            saved=channel.authenticate(record,channel.binary(state['pin']['key'],32),now=signed['issued'])
            require(channel.generation(saved)==kernel['generation'] and
                    (saved['sequence'],saved['revision'])==(kernel['sequence'],kernel['revision']) and
                    channel.KERNEL in saved['files'],'Saved release mismatch')
            valid_blob(folder_/channel.KERNEL,saved['files'][channel.KERNEL])
            kernel={k:kernel[k] for k in ('sequence','revision','state')}
        current=state['active']
        return {'apps':desktop,'kernel':kernel,'high':state['high'],
                'confirmed_kernel':{k:current[k] for k in ('sequence','revision')} if current else None,
                'transaction_pending':os.path.lexists(self.state.directory/'transaction.json')}

    def _source(self,pin,name):
        require(name in (*channel.LIMITS,'release.json'),'Unexpected file')
        if self.offline is not None:
            directory=self.offline.resolve(strict=True)
            require(directory.is_dir() and not self.offline.is_symlink(),'Use a local release directory')
            return directory/name
        require(pin['url'] is not None,'Offline enrollment needs a local release folder')
        return pin['url'].rsplit('/',1)[0]+'/'+name

    def _check(self,state):
        pin=state['pin']
        envelope=transport.read_small(self._source(pin,'release.json'),allowed_hosts=tuple(pin['hosts']))
        doc=channel.authenticate(envelope,channel.binary(pin['key'],32))
        self.state.check_version(state,doc)
        return doc,envelope

    def check(self):
        # No persistent changes until the user explicitly chooses an action.
        self.preview=None
        state=self.state.read()
        doc,_=self._check(state)
        sequence,files=doc['sequence'],doc['files']
        self.preview=(sequence,channel.generation(doc),channel.generation(state['pin']))
        app_floor=max(state['apps'],apps.active_sequence(self.state.desktop))
        current=state['kernel']
        blocked=bool((current and current['state']=='staged') or
                     os.path.lexists(self.state.directory/'transaction.json'))
        return dict(sequence=sequence,revision=doc['revision'],expires=doc['expires'],
                    apps=channel.DESKTOP[0] in files and sequence>app_floor,
                    kernel_blocked=blocked,
                    kernel=channel.KERNEL in files and not blocked and (not current or current['sequence']<sequence),
                    apps_size=sum(files[k]['bytes'] for k in channel.DESKTOP if k in files),
                    kernel_size=files.get(channel.KERNEL,{}).get('bytes',0))

    def _acquire(self,sequence,names):
        tablet()
        require(type(sequence) is int and self.preview and sequence==self.preview[0],
                'Check and approve a specific release first')
        state=self.state.read()
        document,raw=self._check(state)
        digest=channel.generation(document)
        require((document['sequence'],digest,channel.generation(state['pin']))==self.preview,
                'Release or trust settings changed since confirmation')
        require(all(k in document['files'] for k in names),'Requested component absent')
        if channel.KERNEL in names:
            old=state['kernel']
            require(not os.path.lexists(self.state.directory/'transaction.json'),'Reconcile pending kernel action')
            require(not old or (old['sequence']<sequence and old['state']!='staged'),
                    'Finish or cancel the previous pending update')
        else:
            require(sequence>state['apps'],'Desktop version already processed')
        cache=self.state.cache(sequence,create=True)
        required=sum(document['files'][n]['bytes'] for n in names)
        require(shutil.disk_usage(cache).free > required + 128*1024**2,'Insufficient staging space')
        # Commit the signed generation before the first transfer. A re-run
        # accepts identical bytes and can continue an interrupted transfer.
        state.update(high=sequence,digest=digest)
        self.state.write(state)
        index=cache/'release.json'
        if os.path.lexists(index):
            require(private_read(index)==raw,'Cached catalogue differs')
        else:
            save(index,raw)
        for name in names:
            target=cache/name
            entry=document['files'][name]
            if not os.path.lexists(target):
                transport.fetch(self._source(state['pin'],name),target,sha256=entry['sha256'],
                                size=entry['bytes'],allowed_hosts=tuple(state['pin']['hosts']),
                                max_bytes=channel.LIMITS[name])
                sync(cache)
            valid_blob(target,entry)
        channel.authenticate(raw,channel.binary(state['pin']['key'],32))
        require(self.state.read()==state,'Local history changed during transfer')
        return state,document,cache

    def install_apps(self,sequence):
        with locked(self.state.directory):
            state,doc,cache=self._acquire(sequence,channel.DESKTOP)
            data={}
            for name in channel.DESKTOP:
                entry=doc['files'][name]
                payload=private_read(cache/name,entry['bytes'])
                require(len(payload)==entry['bytes'] and hashlib.sha256(payload).hexdigest()==entry['sha256'],
                        'Desktop input changed before installation')
                data[name]=payload
            result=apps.install(self.state.desktop,sequence,doc['revision'],data)
            require(result['sequence']==sequence and result['revision']==doc['revision'],'Incomplete activation')
            state['apps']=sequence
            self.state.write(state)
            return result

    def download_kernel(self,sequence):
        with locked(self.state.directory):
            state,doc,_=self._acquire(sequence,(channel.KERNEL,))
            state['kernel']=dict(sequence=sequence,revision=doc['revision'],state='downloaded',
                                 generation=channel.generation(doc))
            self.state.write(state)
            return dict(state['kernel'])

    def rollback_info(self):
        self.state.read()
        token=apps.rollback_token(self.state.desktop)
        info=apps.rollback_info(self.state.desktop)
        require(token==apps.rollback_token(self.state.desktop),'Desktop changed during rollback preview')
        self.desktop_token=token
        return info

    def rollback_apps(self,sequence):
        tablet()
        with locked(self.state.directory):
            state=self.state.read()
            token=apps.rollback_token(self.state.desktop)
            require(token and (self.desktop_token is None or self.desktop_token==token),
                    'The approved desktop version changed')
            current=apps.rollback_info(self.state.desktop)
            require(type(sequence) is int and current['sequence']==sequence and current['previous'],
                    'Current desktop or rollback target changed')
            # Persist the floor even if a crash followed an earlier link switch.
            state['apps']=max(state['apps'],sequence)
            self.state.write(state)
            result=apps.rollback(self.state.desktop,expected=token)
            self.desktop_token=None
            require(result['sequence']==current['previous'],'Desktop rollback verification failed')
            return result


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument('--offline',type=Path,help='Import release.json and named artifacts from a local folder')
    actions=p.add_subparsers(dest='action',required=True)
    init=actions.add_parser('enroll',allow_abbrev=False)
    init.add_argument('--public-key',type=Path,required=True,help='32-byte raw Ed25519 public key')
    init.add_argument('--fingerprint',required=True,help='Independent SHA-256 of the public key')
    init.add_argument('--min-sequence',type=int,required=True)
    init.add_argument('--url',help='Pinned HTTPS catalogue ending in /release.json')
    init.add_argument('--allow-host',action='append',default=[])
    for name in ('status','check','install-apps','download-kernel','rollback-apps'):
        sub=actions.add_parser(name,allow_abbrev=False)
        if name not in ('status','check'):
            sub.add_argument('--sequence',required=True,type=int)
        if name in ('install-apps','download-kernel'):
            sub.add_argument('--revision',required=True,help='Full commit from check')
    args=p.parse_args(argv)
    try:
        tablet()
        client=Client(args.offline)
        if args.action=='enroll':
            require(not args.offline,'Choose online or offline enrollment at setup')
            client.state.enroll(transport.read_small(args.public_key,max_bytes=32),args.fingerprint,
                                args.url,args.allow_host,args.min_sequence)
            out={'enrolled':True}
        elif args.action=='status':
            out=client.status()
        elif args.action=='check':
            out=client.check()
        elif args.action=='rollback-apps':
            out=client.rollback_apps(args.sequence)
        else:
            preview=client.check()
            require((preview['sequence'],preview['revision'])==(args.sequence,args.revision),
                    'The release selection changed')
            if args.action=='install-apps':
                require(preview['apps'],'No new desktop release')
                out=client.install_apps(args.sequence)
            else:
                require(preview['kernel'],'No new kernel release')
                out=client.download_kernel(args.sequence)
        # Do not print a home path, URL or any identity field.
        print(json.dumps(out,sort_keys=True,default=str) if args.action!='status' and 'current' not in out
              else json.dumps({k:v for k,v in out.items() if k!='current' and k!='apps'} |
                              ({'apps':{k:v for k,v in out['apps'].items() if k!='current'}}
                                if isinstance(out.get('apps'),dict) else {}),sort_keys=True))
        return 0
    except NotEnrolledError:
        print('Publisher not enrolled. Check the independent public key and trusted minimum version.',file=sys.stderr)
    except transport.TransportError as exc:
        print(str(exc),file=sys.stderr)
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,subprocess.SubprocessError,KeyboardInterrupt):
        print('Update stopped. Check device, signed release, free space and saved version state.',file=sys.stderr)
    return 2


if __name__=='__main__':
    sys.exit(main())
