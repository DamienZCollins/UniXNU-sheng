#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline end-to-end control transactions. No binary is compiled or executed."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import os
import runpy
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/sheng-ota'))
import channel as ch
import journal as j
import kernel_update as ku
import ota_package as pkg
import ota_state
import updater
import publisher
import apps

J=runpy.run_path(str(ROOT/'scripts/check-sheng-ota-journal.py'))
FIX=runpy.run_path(str(ROOT/'scripts/check-sheng-ota-client.py'))
KEY,OWNER=J['KEY'],J['OWNER']
REV='cd'*20
BASE=J['BASE']
FILE=b'age-encryption.org/v1\n'+b'Y'*9000
MANIFEST=b'{"synthesized":true}'
BUNDLE=pkg.Candidate(J['payload'](5),bytes(range(32)),8192,'f1'*32,REV,MANIFEST,0,'ac'*32)


def shell(state):
    return ('version=1 sequence={count} ceiling={high} bank={good} pending={pending} '
            'previous={previous} attempts={attempts} matched={matched}').format(**state)


class Publish(unittest.TestCase):
    def desktop(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        contents=FIX['fixtures']['contents'](REV)
        for name,data in FIX['fixtures']['packages'](contents).items():
            (root/name).write_bytes(data)
        return SimpleNamespace(apps=root,sequence=23,kernel=None,out=root/'release',
                               days=7,fingerprint=ch.fingerprint(KEY),revision=REV),contents

    def test_generation(self):
        args,contents=self.desktop()
        checks=[]
        def verify(*cmd):
            self.assertEqual(cmd[:4],('/usr/bin/codesign','--verify','--strict','--all-architectures'))
            target=Path(cmd[-1])
            self.assertTrue(target.exists())
            checks.append(target)
            if '--deep' in cmd:
                stage=target.parent
                actual={p.relative_to(stage).as_posix():p.read_bytes() for p in stage.rglob('*') if p.is_file()}
                self.assertEqual(actual,{n:contents[n] for n in apps.APP_FILES})
                if os.name=='posix':
                    self.assertEqual(stage.stat().st_mode&0o777,0o700)
                    for name in actual:
                        self.assertEqual((stage/name).stat().st_mode&0o777,apps._mode(name))
        with patch.object(publisher,'sys',SimpleNamespace(platform='darwin')),\
                patch.object(apps,'_command',side_effect=verify):
            doc=publisher.assemble(args,OWNER)
            stage=checks[-1].parent
            self.assertEqual(checks,[stage/n for n in (apps.DISPLAY,apps.EMBEDDED,apps.POWER,apps.DESK,apps.DESK)])
            self.assertFalse(stage.exists())
            self.assertEqual(set(p.name for p in args.out.iterdir()),set(ch.DESKTOP)|{'release.json'})
            self.assertEqual(doc,ch.authenticate((args.out/'release.json').read_bytes(),KEY))
            with self.assertRaises(ValueError):publisher.assemble(args,OWNER)
            args.out=args.apps/'other'
            args.revision='ab'*20
            with self.assertRaises(ValueError):publisher.assemble(args,OWNER)
            self.assertFalse(args.out.exists())

    def test_desktop_host_required_before_decryption_or_signing(self):
        args,_=self.desktop()
        sources={name:args.apps/name for name in ch.DESKTOP}
        args.kernel=args.apps/'unread'
        with patch.object(publisher,'sys',SimpleNamespace(platform='linux')),\
                patch.object(pkg,'candidate',side_effect=AssertionError('unexpected decryption')),\
                patch.object(apps,'_command',side_effect=AssertionError('unexpected command')),\
                patch.object(ch,'envelope',side_effect=AssertionError('unexpected signing')):
            with self.assertRaisesRegex(ValueError,'macOS codesign'):
                publisher.assemble(args,OWNER)
            with self.assertRaisesRegex(ValueError,'macOS codesign'):
                publisher.sign(OWNER,args.fingerprint,args.sequence,REV,sources,int(time.time())+3600)
        self.assertFalse(args.out.exists())

    def test_desktop_signature_failure_prevents_release_and_cleans_scratch(self):
        args,_=self.desktop()
        with patch.object(publisher,'sys',SimpleNamespace(platform='darwin')),\
                patch.object(apps,'_command',side_effect=ValueError('bad signature')) as verify,\
                patch.object(ch,'envelope',side_effect=AssertionError('unexpected signing')),\
                self.assertRaisesRegex(ValueError,'bad signature'):
            publisher.assemble(args,OWNER)
        display=Path(verify.call_args.args[-1])
        self.assertEqual(display.name,'sheng-rotated')
        stage=next(p for p in display.parents if p.name.startswith('.sheng-codesign-'))
        self.assertFalse(stage.exists())
        self.assertFalse(args.out.exists())

    def test_unverified_kernel_rejected(self):
        stamp=b'sheng/26C5035r/8gb/16k/'+REV.encode()+b'\0'
        tag=b'sheng-ota-boot/v1/'+ch.fingerprint(KEY).encode()+b'\0'
        normal=b'sheng-features/v1/encoder=0\0sheng-ota-floor/v1/0\0'
        pkg.verify_kernel(tag+stamp+normal,KEY,REV)
        for bad in (tag+stamp,stamp+normal,tag+tag+stamp+normal,
                    stamp+tag+b'sheng-features/v1/encoder=1\0',
                    stamp+tag+normal+b'sheng-features/v1/encoder=1\0'):
            with self.assertRaises(ValueError):pkg.verify_kernel(bad,KEY,REV)
        with self.assertRaises(ValueError):pkg.verify_kernel(tag+stamp+normal,bytes(range(32)),REV)

    def test_identity_binding_and_argument_size(self):
        valid=shell(J['Medium']().status())
        self.assertEqual(ku.parse_ledger(valid)['count'],2)
        for bad in ('',valid+' PRIVATE', valid+' attempts=0',valid.replace('ceiling=2','ceiling=-1'),
                    valid.replace('bank=3','bank=2'),valid.replace('attempts=0','attempts=4'),
                    valid.replace('version=1','version=2'),valid.replace('pending=3','pending=0 previous=1')):
            with self.assertRaises(ValueError):ku.parse_ledger(bad)


@unittest.skipUnless(os.name=='posix','Real POSIX permission and lock semantics')
class Transactions(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(updater,'real_home',return_value=self.home))
        self.enterContext(patch.object(updater,'tablet'))
        self.enterContext(patch.object(apps,'_owner',return_value=os.geteuid()))
        self.enterContext(patch.object(updater.transport,'_get',side_effect=AssertionError('Network not allowed')))
        self.enterContext(patch.object(ku.subprocess,'run',side_effect=AssertionError('No real shell or transport')))
        self.media=J['Medium']()
        self.bound=self.enterContext(patch.dict(sys.modules,{'activate':SimpleNamespace(require_bound=lambda *a:'ac'*32)}))
        self.enterContext(patch.object(ku,'device',side_effect=self.media.system))
        self.enterContext(patch.object(ku,'privileged',side_effect=self.transfer))
        self.verifier=self.enterContext(patch.object(ku,'verify_installed'))
        self.decoder=self.enterContext(patch.object(pkg,'candidate',return_value=BUNDLE))
        self.changes=[]
        self.failure=None
        self.inbox=self.home/'feed'
        self.inbox.mkdir()
        source=self.inbox/ch.KERNEL
        source.write_bytes(FILE)
        release=publisher.sign(OWNER,ch.fingerprint(KEY),5,REV,{ch.KERNEL:source},
                               int(time.time())+5000,image=BUNDLE)
        (self.inbox/'release.json').write_bytes(release)
        self.client=updater.Client(self.inbox)
        self.client.state.enroll(KEY,ch.fingerprint(KEY),None,(),3)
        self.client.check()
        self.client.download_kernel(5)

    def transfer(self,action,request=None):
        m=self.media
        if action=='status':
            return shell(m.status())
        self.changes.append(action)
        if self.failure=='before':
            raise OSError
        self.assertEqual(request[:8],b'SHOTACT1')
        self.assertEqual(struct.unpack_from('<IIQ',request,8),(ku.ACTIONS[action],m.mode,m.generation))
        self.assertEqual(request[24:44].hex(),m.tag)
        self.assertFalse(any(request[44:64]))
        r=m.latest()
        if action=='stage':
            ticket,bank=request[64:320],request[320:]
            self.assertEqual(j.verify_payload(bank,KEY,ticket)['revision'],self.decoder.return_value.revision)
            next_record=j.offer(r,KEY,ticket)
            m.banks[next_record.pending]=bank
            m.store(next_record)
        elif action=='confirm':
            self.assertEqual(request[64:],bytes(256))
            m.confirm()
        elif action=='rollback':
            self.assertEqual(request[64:],bytes(256))
            m.store(j.rollback(r))
        else:
            self.fail('unexpected operation')
        if self.failure=='after':raise OSError
        return ''

    def operation(self,action='stage'):
        extra={'identity':self.home/'owner','age':self.home/'age'} if action=='stage' else {}
        return ku.operate(self.client,action,5,f'{action}-5',**extra)

    def second_downloaded(self):
        self.operation()
        self.media.boot()
        self.operation('confirm')
        self.media.boot()
        second=pkg.Candidate(J['payload'](6),bytes(range(32)),8192,'e2'*32,'e2'*20,MANIFEST,0,'ac'*32)
        self.decoder.return_value=second
        raw=publisher.sign(OWNER,ch.fingerprint(KEY),6,second.revision,{ch.KERNEL:self.inbox/ch.KERNEL},
                           int(time.time())+5000,image=second)
        (self.inbox/'release.json').write_bytes(raw)
        self.client.check()
        self.client.download_kernel(6)

    def second_confirmed(self):
        self.second_downloaded()
        ku.operate(self.client,'stage',6,'stage-6',age=self.home/'age',identity=self.home/'owner')
        self.assertEqual(self.media.boot(),1)
        ku.operate(self.client,'confirm',6,'confirm-6')
        self.assertEqual(self.media.boot(),1)

    def test_confirmed_damage_promotes_signed_previous_and_allows_another_rollback(self):
        self.second_confirmed()
        self.media.banks[1]=b'damaged'
        self.assertEqual(self.media.boot(),0)
        self.assertEqual(self.operation('reconcile')['state'],'rolled-back')
        self.assertEqual(self.client.status()['confirmed_kernel']['sequence'],5)
        self.assertIsNone(self.client.state.read()['prior'])
        self.assertEqual(self.operation('rollback')['state'],'rolled-back')
        self.assertEqual(self.media.boot(),j.NONE)
        self.assertEqual(self.media.latest().high,6)
        self.assertIsNone(self.client.status()['confirmed_kernel'])

    def test_confirmed_damage_of_both_banks_returns_to_embedded(self):
        self.second_confirmed()
        self.media.banks.clear()
        self.assertEqual(self.media.boot(),j.NONE)
        self.assertEqual(self.operation('reconcile')['state'],'rolled-back')
        self.assertIsNone(self.client.status()['confirmed_kernel'])
        self.assertIsNone(self.client.state.read()['prior'])
        self.assertEqual(self.client.state.read()['high'],6)
        self.assertEqual(self.changes,['stage','confirm']*2)

    def test_interrupted_stage_and_both_banks_lost(self):
        self.second_downloaded()
        self.failure='after'
        with self.assertRaises(ku.Uncertain):
            ku.operate(self.client,'stage',6,'stage-6',age=self.home/'age',identity=self.home/'owner')
        self.media.banks.clear()
        self.assertEqual(self.media.boot(),j.NONE)
        marker=self.client.state.directory/'transaction.json'
        self.assertTrue(marker.is_file())
        with patch.object(ku,'status',return_value=dict(self.media.status(),high=7)),self.assertRaises(ValueError):
            self.operation('reconcile')
        self.assertTrue(marker.is_file())
        self.assertEqual(self.operation('reconcile')['state'],'rolled-back')
        self.assertFalse(marker.exists())
        self.assertIsNone(self.client.status()['confirmed_kernel'])
        self.assertEqual(self.media.latest().high,6)
        self.assertEqual(self.changes,['stage','confirm','stage'])

    def test_malformed_marker_blocks_reconcile_without_extra_writes(self):
        self.failure='after'
        with self.assertRaises(ku.Uncertain):self.operation()
        marker=self.client.state.directory/'transaction.json'
        value=ch.decode(marker.read_bytes())
        for bad in ({**value,'extra':1},{**value,'before':{**value['before'],'count':True}},
                    {**value,'entry':{**value['entry'],'state':'confirmed'}}):
            marker.write_bytes(ch.encode(bad))
            with self.assertRaises(ValueError):self.operation('reconcile')
            self.assertTrue(marker.is_file())
        self.assertEqual(self.changes,['stage'])

    def test_reconcile_does_not_adopt_unknown_prior_or_damaged_catalogue(self):
        self.second_confirmed()
        self.media.banks[1]=b'damaged'
        self.assertEqual(self.media.boot(),0)
        current=self.media.system()
        saved=self.client.state.read()
        with patch.object(ku,'device',return_value=dict(current,revision='af'*20)),self.assertRaises(ValueError):
            self.operation('reconcile')
        (self.client.state.cache(5)/'release.json').write_bytes(b'{}')
        with self.assertRaises(ValueError):
            self.operation('reconcile')
        self.assertEqual(self.client.state.read(),saved)

    def test_missing_binding_after_decryption_aborts_before_control(self):
        def lose_binding(*args,**kw):
            sys.modules['activate'].require_bound=lambda *a:ch.require(False,'Missing activation')
            return BUNDLE
        self.decoder.side_effect=lose_binding
        with self.assertRaises(ValueError):self.operation()
        self.assertEqual(self.changes,[])
        self.assertFalse((self.client.state.directory/'transaction.json').exists())

    def test_happy_path(self):
        self.assertEqual(self.operation()['state'],'staged')
        with self.assertRaises(ValueError):self.operation('confirm')
        self.assertEqual(self.media.boot(),0)
        self.assertEqual(self.operation('confirm')['state'],'confirmed')
        self.verifier.assert_called_once()
        self.assertEqual(self.media.boot(),0)
        self.assertEqual(self.media.mode,3)
        self.assertEqual(self.operation('rollback')['state'],'rolled-back')
        self.assertEqual(self.media.boot(),j.NONE)
        self.assertEqual(self.changes,['stage','confirm','rollback'])
        self.assertEqual(self.media.latest().high,5)
        self.assertFalse(self.client.check()['kernel'])

    def test_explicit_approval_and_owner(self):
        for requested,approval in [(5,None),(4,'stage-5'),(5,'confirm-5')]:
            with self.assertRaises(ValueError):ku.operate(self.client,'stage',requested,approval)
        current=self.media.system()
        with patch.object(ku,'device',return_value=dict(current,key='f'*64)),self.assertRaises(ValueError):
            self.operation()
        self.assertFalse(self.changes)

    def test_cancel_before_reboot(self):
        self.operation()
        self.operation('rollback')
        self.assertEqual(self.media.boot(),j.NONE)
        self.assertEqual(self.media.latest().high,5)
        self.assertEqual(self.changes,['stage','rollback'])

    def test_temporary_boot_cannot_modify_storage(self):
        def unavailable(*args):
            raise ValueError('No matching fixed boot')
        with patch.dict(sys.modules,{'activate':SimpleNamespace(require_bound=unavailable)}):
            self.assertEqual(ku.operate(self.client,'inspect')['mode'],0)
            with self.assertRaises(ValueError):self.operation()
        self.assertEqual(self.changes,[])

    def test_reject_incompatible_firmware_floor(self):
        with patch.object(ku,'device',return_value=dict(self.media.system(),floor=1)),self.assertRaises(ValueError):
            self.operation()
        self.assertEqual(self.changes,[])

    def test_pending_cancel_interruption_before_control(self):
        self.operation()
        self.failure='before'
        with self.assertRaises(ku.Uncertain):self.operation('rollback')
        self.assertEqual(self.operation('reconcile')['state'],'staged')
        self.failure=None
        self.assertEqual(self.operation('rollback')['state'],'rolled-back')

    def test_pending_cancel_interruption_with_new_boot(self):
        self.operation()
        self.failure='before'
        with self.assertRaises(ku.Uncertain):self.operation('rollback')
        self.media.boot()
        self.failure=None
        self.assertEqual(self.operation('reconcile')['state'],'staged')
        self.assertEqual(self.operation('confirm')['state'],'confirmed')

    def test_next_download_preserves_confirmed_kernel_rollback(self):
        self.operation()
        self.media.boot()
        self.operation('confirm')
        self.media.boot()
        doc,files=FIX['releases'](OWNER,6,'ef'*20,now=int(time.time()),with_apps=False)
        (self.inbox/'release.json').write_bytes(ch.envelope(doc,OWNER))
        (self.inbox/ch.KERNEL).write_bytes(files[ch.KERNEL])
        self.client.check()
        self.client.download_kernel(6)
        self.assertEqual(self.client.status()['confirmed_kernel']['sequence'],5)
        self.assertEqual(self.operation('rollback')['state'],'rolled-back')
        self.assertIsNone(self.client.status()['confirmed_kernel'])
        self.assertEqual(self.client.status()['kernel']['sequence'],6)

    def test_independent_apps_release_does_not_revoke_pending_download(self):
        doc,files=FIX['releases'](OWNER,10,'ef'*20,now=int(time.time()),with_kernel=False)
        (self.inbox/'release.json').write_bytes(ch.envelope(doc,OWNER))
        for name,content in files.items(): (self.inbox/name).write_bytes(content)
        self.client.check()
        with patch.object(apps,'_command'):
            self.client.install_apps(10)
        self.assertEqual(self.operation()['state'],'staged')

    def test_trial_refused_after_tamper(self):
        self.operation()
        self.media.boot()
        (self.client.state.cache(5)/'verified-boot.json').write_bytes(b'wrong')
        with self.assertRaises(ValueError):self.operation('confirm')
        self.verifier.assert_not_called()
        self.assertEqual(self.changes,['stage'])

    def test_login_verification_is_required(self):
        self.operation()
        self.media.boot()
        self.verifier.side_effect=ValueError('unexpected installed file')
        with self.assertRaises(ValueError):self.operation('confirm')
        self.assertEqual(self.changes,['stage'])
        self.assertEqual(self.operation('rollback')['state'],'rolled-back')

    def test_unconfirmed_boot_rolls_back(self):
        self.operation()
        self.assertEqual([self.media.boot() for _ in range(3)],[0,0,j.NONE])
        self.assertEqual(self.operation('reconcile')['state'],'rolled-back')
        self.assertEqual(self.changes,['stage'])

    def test_crash_after_stage_and_before_receipt(self):
        self.failure='after'
        with self.assertRaises(ku.Uncertain):self.operation()
        with self.assertRaises(ValueError):self.operation()
        self.assertEqual(self.operation('reconcile')['state'],'staged')
        self.assertEqual(self.changes,['stage'])
        self.failure=None
        self.media.boot()
        self.assertEqual(self.operation('confirm')['state'],'confirmed')

    def test_crash_after_stage_and_restart(self):
        self.failure='after'
        with self.assertRaises(ku.Uncertain):self.operation()
        self.media.boot()
        self.assertEqual(self.operation('reconcile')['state'],'staged')
        self.assertEqual(self.changes,['stage'])

    def test_crash_before_stage(self):
        self.failure='before'
        with self.assertRaises(ku.Uncertain):self.operation()
        self.assertEqual(self.operation('reconcile')['state'],'downloaded')
        self.assertEqual(self.media.latest().high,2)

    def test_crash_after_confirmation(self):
        self.operation()
        self.media.boot()
        self.failure='after'
        with self.assertRaises(ku.Uncertain):self.operation('confirm')
        self.media.boot()
        self.assertEqual(self.operation('reconcile')['state'],'confirmed')
        self.assertEqual(self.changes,['stage','confirm'])

    def test_ledger_change_during_verification(self):
        self.operation()
        self.media.boot()
        self.verifier.side_effect=lambda p:self.media.boot()
        with self.assertRaises(ValueError):self.operation('confirm')
        self.assertEqual(self.changes,['stage'])


if __name__=='__main__':
    unittest.main(verbosity=2)
