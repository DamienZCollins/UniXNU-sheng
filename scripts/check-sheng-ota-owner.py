#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Disposable signing fixtures and a simulated age pipe. No real enrollments or binaries."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import runpy
import secrets
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/sheng-ota'))
import channel
import ota_package as pkg
import ota_state
import owner
import publisher
import updater

profile=runpy.run_path(str(ROOT/'scripts/maintenance-boot.py'))['verify_ota_profile']


class Identity(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target=self.root/'offline'
        self.private=self.target/'owner-signing.pem'
        self.public=self.target/'owner.pub'
        self.phrase=secrets.token_hex(20)
        self.prompt=self.enterContext(patch.object(owner.getpass,'getpass',return_value=self.phrase))
        self.enterContext(patch.object(sys,'stdin',SimpleNamespace(isatty=lambda:True)))
        self.enterContext(patch.object(pkg.subprocess,'Popen',side_effect=AssertionError('no external processes')))
        self.enterContext(patch.object(ota_state,'no_core',side_effect=AssertionError('no limit changes')))

    def test_encrypted_only_and_public_recovery(self):
        pin=owner.create(self.target)
        self.assertEqual(set(p.name for p in self.target.iterdir()),{'owner-signing.pem','owner.pub'})
        self.assertEqual(len(self.public.read_bytes()),32)
        self.assertEqual(pin,channel.fingerprint(self.public.read_bytes()))
        self.assertTrue(self.private.read_bytes().startswith(b'-----BEGIN ENCRYPTED PRIVATE KEY-----'))
        self.assertNotIn(self.phrase.encode(),self.private.read_bytes())
        if os.name=='posix':
            self.assertEqual(self.target.stat().st_mode&0o777,0o700)
            self.assertEqual(self.private.stat().st_mode&0o777,0o600)
        out=self.root/'recovered'
        self.assertEqual(owner.export(self.private,out),pin)
        self.assertEqual(out.read_bytes(),self.public.read_bytes())
        with self.assertRaises(ValueError):
            owner.export(self.private,out)
        with self.assertRaises(ValueError):
            owner.create(self.target)
        data=io.StringIO()
        self.prompt.reset_mock()
        with redirect_stdout(data),redirect_stderr(data):
            self.assertEqual(owner.main(['fingerprint','--public-key',str(self.public)]),0)
        self.prompt.assert_not_called()
        self.assertIn(pin,data.getvalue())
        self.assertNotIn(str(self.root),data.getvalue())

    def test_reject_mistyped_passphrase_and_noninteractive_signing(self):
        for reply in (['short'],[self.phrase,self.phrase+'x'],[' '*32]):
            self.prompt.side_effect=reply
            with self.assertRaises(ValueError):
                owner.create(self.target)
            self.assertFalse(self.target.exists())
        self.prompt.side_effect=None
        owner.create(self.target)
        with patch.object(sys.stdin,'isatty',return_value=False),self.assertRaises(ValueError):
            publisher.private_key(self.private)
        self.prompt.return_value=secrets.token_hex(20)
        with self.assertRaises(ValueError):
            owner.export(self.private,self.root/'unexpected')
        self.assertFalse((self.root/'unexpected').exists())

    def test_refuse_checkout_links_and_cleartext(self):
        (self.root/'.git').mkdir()
        with self.assertRaises(ValueError):owner.create(self.target)
        self.prompt.assert_not_called()
        (self.root/'.git').rmdir()
        self.private.parent.mkdir()
        self.private.write_bytes(b'-----BEGIN PRIVATE KEY-----\n')
        self.private.chmod(0o600)
        with self.assertRaises(ValueError):publisher.private_key(self.private)
        self.prompt.assert_not_called()
        if os.name=='posix':
            (self.root/'redirect').symlink_to(self.target,target_is_directory=True)
            with self.assertRaises(ValueError):owner.external(self.root/'redirect'/'new')

    def test_maintenance_ota_profile_markers(self):
        pin=hashlib.sha256(bytes(range(32))).hexdigest()
        tag=b'sheng-ota-boot/v1/'+pin.encode()+b'\0'
        floor=b'sheng-ota-floor/v1/7\0'
        with patch.dict(os.environ,SHENG_OTA_FLOOR='7',SHENG_OTA_OWNER=pin):
            profile(tag+floor,True,False)
            profile(b'ordinary',False,False)
            for image in (tag,floor,tag+floor+floor,tag+tag+floor,tag+floor.replace(b'7',b'8')):
                with self.assertRaises(ValueError):profile(image,True,False)
                with self.assertRaises(ValueError):profile(image,False,False)
            with self.assertRaises(ValueError):profile(tag+floor,True,True)
            with patch.dict(os.environ,SHENG_OTA_FLOOR='07'),self.assertRaises(ValueError):
                profile(tag+floor,True,False)

    def test_board_gates_allow_legacy_sheng_only_with_both_probes(self):
        rows={'-buildVersion':'26C5035r','hw.pagesize':'16384','hw.memsize':'6914097152',
              'kern.unixnu_cpufreq':('version=1 available=1 sequence=1\nd0 cpus=0-2 cores=A510/E mapped=1\n'
                                    'd1 cpus=3-6 cores=A715+A710/M mapped=1\nd2 cpus=7 cores=X3/P mapped=1'),
              'kern.unixnu_charger_diag':'battery: st=4\nbattery-raw: cap=99\ncharger: on=1'}
        self.enterContext(patch.object(updater.platform,'machine',return_value='arm64'))
        self.enterContext(patch.object(sys,'platform','darwin'))
        for name in ('getuid','geteuid'):
            self.enterContext(patch.object(os,name,create=True,return_value=501))
        self.enterContext(patch.object(updater.subprocess,'check_output',side_effect=lambda args,**opts:rows[args[-1]].encode()))
        updater.tablet()
        for field in rows:
            with self.subTest(field=field),patch.dict(rows,{field:'0'}),self.assertRaises(ValueError):
                updater.tablet()

    def test_low_space_stops_before_decoder(self):
        self.target.write_bytes(b'ciphertext')
        # Both tar files, their extracted members and the FAT scratch coexist.
        peak=2*pkg.TAR_LIMIT+channel.BANK_LIMIT+(256<<20)
        self.assertGreaterEqual(pkg.SPACE_REQUIRED,peak+(128<<20))
        for free in (800<<20,peak,pkg.SPACE_REQUIRED):
            with self.subTest(free=free),\
                    patch.object(pkg.shutil,'disk_usage',return_value=SimpleNamespace(free=free)),\
                    patch.object(pkg,'decrypt',side_effect=AssertionError('decryption attempted')),\
                    self.assertRaisesRegex(ValueError,'space'):
                pkg.candidate(self.target,None,None,b'x'*32,'a'*40,'b'*64,directory=self.root)


class AgePipe(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target=self.root/'test.age'
        self.target.write_bytes(pkg.AGE_HEADER+b'fixture')
        self.key=self.root/'identity'
        self.key.write_bytes(b'AGE-SECRET-KEY-'+b'1'+b'X'*64+b'\n')
        self.key.chmod(0o600)
        self.tool=self.root/'age'
        self.tool.write_bytes(b'non-executable-fixture')
        self.tool.chmod(0o700)
        self.work=self.root/'work'
        self.work.mkdir(mode=0o700)
        self.proc=Mock(stdout=io.BytesIO(b'not a tar'))
        self.proc.wait.return_value=0
        self.proc.poll.return_value=0
        self.spawn=self.enterContext(patch.object(pkg.subprocess,'Popen',return_value=self.proc))
        self.timer=self.enterContext(patch.object(pkg.threading,'Timer'))

    def extract(self):
        return pkg.decrypt(self.target,self.key,self.tool,self.work)

    def test_controlled_pipe_and_cleanup(self):
        with self.extract() as clear:
            self.assertEqual(clear.read_bytes(),b'not a tar')
        self.assertFalse(clear.exists())
        self.timer.assert_called_once_with(120,self.proc.kill)
        self.timer.return_value.start.assert_called_once()
        self.timer.return_value.cancel.assert_called()
        cmd=self.spawn.call_args.args[0]
        self.assertEqual(cmd,[str(self.tool),'-d','-i',str(self.key)])
        self.assertEqual(self.spawn.call_args.kwargs['env']['TMPDIR'],str(self.work))
        self.assertNotIn(self.key.read_bytes().strip().decode(),str(self.spawn.call_args))

    def test_reject_truncated_or_failed_plaintext(self):
        self.proc.wait.return_value=1
        with self.assertRaises(ValueError),self.extract():pass
        self.assertFalse(list(self.work.iterdir()))
        self.proc.stdout=io.BytesIO(b'x'*64)
        with patch.object(pkg,'TAR_LIMIT',63),self.assertRaises(ValueError),self.extract():pass
        self.assertFalse(list(self.work.iterdir()))

    def test_reject_multiple_identities_and_executable_replacement(self):
        if os.name=='posix':
            self.tool.chmod(0o777)
            with self.assertRaises(ValueError),self.extract():pass
            self.tool.chmod(0o700)
        self.key.write_bytes(self.key.read_bytes()*2)
        with self.assertRaises(ValueError),self.extract():pass
        self.spawn.assert_not_called()


if __name__=='__main__':
    unittest.main()
