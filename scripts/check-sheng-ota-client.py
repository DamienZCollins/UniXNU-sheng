#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Install and revert inert ZIP fixtures with real catalogue signatures. No devices or network."""
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr
import copy
import hashlib
import io
import json
import os
import runpy
import shutil
import sys
import tempfile
import time
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/sheng-ota'))
import updater
import apps
import channel as ch
import transport
import ota_state

fixtures=runpy.run_path(str(ROOT/'scripts/check-sheng-ota-apps.py'))
REV='a1'*20
NOW=1800000000


def releases(signer,seq,revision,now=NOW,with_kernel=True,with_apps=True):
    files=fixtures['packages'](fixtures['contents'](revision)) if with_apps else {}
    if with_kernel:
        files[ch.KERNEL]=b'age-encryption.org/v1\n'+b'X'*9000
    metadata={name:dict(bytes=len(data),sha256=hashlib.sha256(data).hexdigest()) for name,data in files.items()}
    if with_kernel:
        payload=bytes(4096)
        ticket=ch.ticket_message(signer.public_key().public_bytes_raw(),seq,revision,len(payload),hashlib.sha512(payload).digest())
        metadata[ch.KERNEL].update(image_sha256='af'*32,manifest_sha256='bc'*32,image_bytes=8192,
                                   ticket=ch.text64(ticket+signer.sign(ticket)))
    doc=dict(schema=1,target=ch.PROFILE,sequence=seq,revision=revision,issued=now,expires=now+3600,files=metadata)
    return doc,files


class Catalogue(unittest.TestCase):
    def setUp(self):
        self.signer=Ed25519PrivateKey.generate()
        self.key=self.signer.public_key().public_bytes_raw()
        self.doc,self.files=releases(self.signer,11,REV)

    def verify(self,doc,now=NOW):
        return ch.authenticate(ch.envelope(doc,self.signer),self.key,now)

    def test_accepted_sets(self):
        self.assertEqual(ch.TICKET.size,192)
        for kernel,desktop in [(False,True),(True,False),(True,True)]:
            doc,_=releases(self.signer,11,REV,with_kernel=kernel,with_apps=desktop)
            self.assertEqual(self.verify(doc),doc)

    def test_wrong_authority_and_canonicalization(self):
        raw=ch.envelope(self.doc,self.signer)
        for bad in (b'',raw[:-20],raw.replace(b'"sequence":11',b'"sequence":11,"sequence":11'),
                    raw.replace(b'"sequence":11',b'"sequence":13'),raw.replace(b'"schema":1',b'"schema":1.0'),
                    raw.replace(b'"release":',b'"extra":true,"release":'),raw+b'{}'):
            with self.assertRaises(ValueError):
                ch.authenticate(bad,self.key,NOW)
        with self.assertRaises(ValueError):
            ch.authenticate(raw,Ed25519PrivateKey.generate().public_key().public_bytes_raw(),NOW)
        for key,value in [('sequence',False),('sequence',-1),('sequence',12),('sequence',2**54),
                          ('issued',NOW+301),('expires',NOW),('expires',NOW+32*86400),('revision','ff'),
                          ('revision','0'*40),('schema',True),('profile','shen'),('target','other')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.verify(dict(self.doc,**{key:value}))

    def test_malformed_targets(self):
        for k,v in [('bytes',True),('bytes',0),('bytes',10**13),('sha256','E'*64),
                    ('ticket','bad'),('image_bytes',5001),('image_bytes',81920),('url','https://example.invalid')]:
            bad=copy.deepcopy(self.doc)
            bad['files'][ch.KERNEL][k]=v
            with self.assertRaises(ValueError):
                self.verify(bad)
        for name in ('../bad','https://example.invalid','Sheng-Desk.zip?','/etc/hosts'):
            with self.assertRaises(ValueError):
                self.verify(dict(self.doc,files={name:{}}))
        self.doc['files'].pop(ch.DESKTOP[0])
        with self.assertRaises(ValueError):
            self.verify(self.doc)

    def test_ticket_authentication_and_target_binding(self):
        raw=ch.binary(self.doc['files'][ch.KERNEL]['ticket'],256)
        self.assertEqual(ch.read_ticket(self.key,raw)['revision'],REV)
        for i in range(len(raw)):
            forged=bytearray(raw)
            forged[i]^=1
            with self.assertRaises(ValueError):
                ch.read_ticket(self.key,bytes(forged))
        for offset in (0,8,12,52,120,152,191):
            foreign=bytearray(raw[:192])
            foreign[offset]^=1
            with self.assertRaises(ValueError):
                ch.read_ticket(self.key,bytes(foreign)+self.signer.sign(bytes(foreign)))


@unittest.skipUnless(os.name=='posix','Requires private POSIX permissions and atomic links')
class Install(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.inbox=self.home/'release'
        self.inbox.mkdir(mode=0o700)
        self.signer=Ed25519PrivateKey.generate()
        self.key=self.signer.public_key().public_bytes_raw()
        self.enterContext(patch.object(updater,'real_home',return_value=self.home))
        self.enterContext(patch.object(updater,'tablet'))
        self.enterContext(patch.object(apps,'_owner',return_value=os.geteuid()))
        self.commands=self.enterContext(patch.object(apps,'_command'))
        self.enterContext(patch.object(transport,'_get',side_effect=AssertionError('network in offline test')))
        self.client=updater.Client(self.inbox)
        self.storage=self.client.state
        self.feed()

    def feed(self,seq=11,rev=REV,**extra):
        self.doc,self.files=releases(self.signer,seq,rev,now=int(time.time()),**extra)
        for name,payload in self.files.items():
            (self.inbox/name).write_bytes(payload)
        (self.inbox/'release.json').write_bytes(ch.envelope(self.doc,self.signer))

    def enroll(self,minimum=10):
        self.storage.enroll(self.key,ch.fingerprint(self.key),None,(),minimum)

    def test_no_side_effects_before_confirmation(self):
        with self.assertRaises(updater.NotEnrolledError):
            self.client.check()
        self.assertFalse(self.storage.directory.exists())
        with self.assertRaises(ValueError):
            self.storage.enroll(self.key,'0'*64,None,(),10)
        self.assertFalse(self.storage.directory.exists())
        self.enroll()
        before=self.storage.index.read_bytes()
        self.assertIsNone(self.client.status()['kernel'])
        self.assertTrue(self.client.check()['apps'])
        self.commands.assert_not_called()
        self.assertFalse(self.storage.desktop.exists())
        self.assertEqual(before,self.storage.index.read_bytes())
        self.assertEqual(list(self.storage.directory.iterdir()),[self.storage.index])
        with self.assertRaises(ValueError):
            self.enroll()

    def test_full_install_rollback_and_kernel_retention(self):
        self.enroll()
        self.assertEqual(self.client.check()['sequence'],11)
        self.client.install_apps(11)
        self.assertEqual(self.client.status()['apps']['revision'],REV)
        self.assertFalse(self.client.check()['apps'])
        self.client.download_kernel(11)
        self.assertFalse(self.client.check()['kernel'])
        self.feed(13,'b3'*20,with_kernel=False)
        self.assertTrue(self.client.check()['apps'])
        self.client.install_apps(13)
        self.assertEqual(self.client.status()['apps']['previous'],11)
        self.client.rollback_apps(13)
        self.assertEqual(self.client.status()['kernel']['sequence'],11)
        self.assertEqual(self.client.status()['apps']['sequence'],11)
        self.assertFalse(self.client.check()['apps'])
        with self.assertRaises(ValueError):
            self.client.install_apps(13)
        self.feed(11)
        with self.assertRaises(ValueError):
            self.client.check()

    def test_different_digest_during_confirmation(self):
        self.enroll()
        self.client.check()
        self.feed(11,with_kernel=False)
        with self.assertRaises(ValueError):
            self.client.install_apps(11)
        self.assertEqual(self.storage.read()['high'],0)
        self.assertFalse(self.storage.desktop.exists())
        self.client.check()
        self.feed(12,'ff'*20)
        with self.assertRaises(ValueError):
            self.client.install_apps(11)

    def test_expiry_and_replay(self):
        self.enroll(11)
        self.feed(10)
        with self.assertRaises(ValueError):
            self.client.check()
        self.feed(11)
        self.client.check()
        with patch.object(ch.time,'time',return_value=self.doc['expires']), self.assertRaises(ValueError):
            self.client.install_apps(11)
        self.client.download_kernel(11)
        self.feed(11,rev='77'*20)
        with self.assertRaises(ValueError):
            self.client.check()

    def test_bad_zip_bytes_and_resume(self):
        self.enroll()
        self.client.check()
        (self.inbox/ch.DESKTOP[1]).write_bytes(b'bad')
        with self.assertRaises(ValueError):
            self.client.install_apps(11)
        self.assertEqual(self.storage.read()['apps'],0)
        self.assertFalse(self.storage.desktop.exists())
        (self.inbox/ch.DESKTOP[1]).write_bytes(self.files[ch.DESKTOP[1]])
        self.client.install_apps(11)
        self.assertEqual(self.storage.read()['apps'],11)

    def test_unapproved_and_missing_files(self):
        self.enroll()
        with self.assertRaises(ValueError):
            self.client.install_apps(11)
        self.client.check()
        with self.assertRaises(ValueError):
            self.client.download_kernel(12)
        with patch.object(shutil,'disk_usage',return_value=shutil._ntuple_diskusage(1,1,0)),self.assertRaises(ValueError):
            self.client.download_kernel(11)
        self.assertEqual(self.storage.read()['high'],0)

    def test_cache_tamper_detected(self):
        self.enroll()
        self.client.check()
        self.client.download_kernel(11)
        cached=self.storage.cache(11)/ch.KERNEL
        self.assertEqual(cached.read_bytes(),self.files[ch.KERNEL])
        cached.write_bytes(bytes(len(self.files[ch.KERNEL])))
        with self.assertRaises(ValueError):
            self.client.status()

    def test_invalid_private_files(self):
        self.enroll()
        original=self.storage.index
        original.chmod(0o644)
        with self.assertRaises(ValueError):
            self.client.check()
        original.chmod(0o600)
        moved=original.with_suffix('.backup')
        original.rename(moved)
        original.symlink_to(moved)
        with self.assertRaises(ValueError):
            self.client.status()

    def test_desktop_rollback_does_not_need_working_current_files(self):
        self.enroll()
        self.client.check()
        self.client.install_apps(11)
        self.feed(12,'df'*20)
        self.client.check()
        self.client.download_kernel(12)
        self.client.install_apps(12)
        (self.storage.cache(12)/ch.KERNEL).unlink()
        current=self.storage.desktop/'current'
        (current/'Sheng Desk.app/Contents/MacOS/ShengDesk').write_bytes(b'damaged')
        self.assertEqual(self.client.rollback_info()['previous'],11)
        self.assertEqual(self.client.rollback_apps(12)['sequence'],11)

    def test_directory_lock(self):
        self.enroll()
        self.client.check()
        with ota_state.locked(self.storage.directory),self.assertRaises(OSError):
            self.client.install_apps(11)

    def test_cli_redacts_paths(self):
        self.enroll()
        data=io.StringIO()
        with redirect_stdout(data),redirect_stderr(data):
            for args in (['check'],['install-apps','--sequence','11','--revision',REV],['status']):
                self.assertEqual(updater.main(['--offline',str(self.inbox),*args]),0)
        self.assertNotIn(str(self.home),data.getvalue())


if __name__=='__main__':
    unittest.main(verbosity=2)
