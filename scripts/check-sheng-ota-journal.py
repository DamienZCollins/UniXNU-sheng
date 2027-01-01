#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Fault injection for OTA publication, boot selection, confirmation and rollback."""
import hashlib
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/sheng-ota'))
import channel as ch
import journal as j
import kernel_update as kernel
import ota_state

OWNER=Ed25519PrivateKey.generate()
KEY=OWNER.public_key().public_bytes_raw()
ID=bytes(range(48))
BASE='0f'*20


def payload(tag):
    # Framing only. Not an EFI image. No decompressor, driver or product run.
    out=bytearray(struct.pack('<8sQII',b'UNXNFAT1',256<<20,1<<20,256)+bytes(256*8))
    for index in range(256):
        struct.pack_into('<II',out,24+8*index,len(out),16)
        out.extend(struct.pack('<IIQ',8,1<<20,tag+index))
    out.extend(bytes(-len(out)%4096))
    return bytes(out)


def ticket(sequence,packed=None,revision=None,key=OWNER):
    pub=key.public_key().public_bytes_raw()
    packed=packed or payload(sequence)
    body=ch.ticket_message(pub,sequence,revision or f'{sequence:040x}',len(packed),
                           hashlib.sha512(packed).digest())
    return body+key.sign(body)


def bit(data,i):
    return data[:i]+bytes([data[i]^1])+data[i+1:]


def checked(raw):
    return raw[:-4]+struct.pack('<I',zlib.crc32(raw[:-4]))


class Medium:
    """Sparse two-bank reference device. All mutation is to Python memory."""
    def __init__(self):
        self.raw=list(j.initial(ID,KEY,2))
        self.banks={}
        self.tag=BASE
        self.mode=0
        self.generation=2

    def latest(self):
        return j.select(self.raw,ID,KEY)[1]

    def store(self,record):
        pos=(record.count-1)%2
        self.raw[pos]=j.pack(record,ID,KEY)
        assert self.latest()==record

    def stage(self,seq):
        record=j.offer(self.latest(),KEY,ticket(seq))
        self.banks[record.pending]=payload(seq)
        self.store(record)

    def system(self):
        return dict(key=ch.fingerprint(KEY),mode=self.mode,count=self.generation,revision=self.tag,floor=0)

    def status(self):
        r=self.latest()
        return dict(count=r.count,high=r.high,good=r.good,pending=r.pending,previous=r.previous,
                    attempts=r.attempts,matched=int(self.generation==r.count))

    def boot(self):
        r=self.latest()
        def verified(bank):
            try:
                j.verify_payload(self.banks[bank],KEY,r.tickets[bank])
                return True
            except (ValueError,KeyError):
                return False
        selection,result=j.choose(r,verified)
        if result!=r: self.store(result)
        self.generation=result.count
        self.mode=(0 if selection==j.NONE else (1 if result.pending==selection else 3)+selection)
        self.tag=BASE if selection==j.NONE else ch.read_ticket(KEY,result.tickets[selection])['revision']
        return selection

    def confirm(self):
        r=self.latest()
        self.store(j.confirm(r,KEY,bank=self.mode-1,count=self.generation,revision=self.tag,
                             desktop=True,persistent=True,verified=True))

    def accepted(self,seq):
        self.stage(seq)
        assert self.boot()!=j.NONE
        self.confirm()
        self.boot()


class Journal(unittest.TestCase):
    def test_prefix_tear_after_each_action(self):
        media=Medium()
        changes=[]
        for i in range(8):
            for action in (lambda:media.stage(3+i),media.boot,media.confirm,media.boot):
                before=list(media.raw)
                action()
                if media.raw!=before: changes.append((before,list(media.raw)))
        examined=0
        for earlier,later in changes:
            index=next(i for i in (0,1) if earlier[i]!=later[i])
            left,right=earlier[index],later[index]
            cuts={0,j.SIZE}|{k+1 for k,(a,b) in enumerate(zip(left,right)) if a!=b}
            for k in cuts:
                torn=right[:k]+left[k:]
                observed=earlier.copy()
                observed[index]=torn
                result=j.select(observed,ID,KEY)[1]
                expected=j.select(later if torn==right else earlier,ID,KEY)[1]
                self.assertEqual(result,expected)
                examined+=1
        self.assertGreater(examined,1200)
        print('Checked distinct torn-record boundaries:',examined)

    def test_fallback_after_two_unconfirmed_boots(self):
        for baseline in (True,False):
            m=Medium()
            if not baseline:m.accepted(8)
            old=m.latest().good
            m.stage(9)
            pending=m.latest().pending
            self.assertNotEqual(pending,old)
            for n in (1,2):
                self.assertEqual(m.boot(),pending)
                self.assertEqual(m.latest().attempts,n)
            self.assertEqual(m.boot(),old)
            self.assertEqual(m.latest().pending,j.NONE)
            self.assertEqual(m.latest().high,9)
            frozen=list(m.raw)
            for _ in range(12):
                self.assertEqual(m.boot(),old)
            self.assertEqual(m.raw,frozen)
            with self.assertRaises(ValueError):m.stage(9)

    def test_health_and_rolling_upgrades(self):
        m=Medium()
        for seq in range(3,32):
            prev=m.latest().good
            m.stage(seq)
            with self.assertRaises(ValueError):m.stage(seq+1)
            bank=m.boot()
            r=m.latest()
            params=dict(bank=bank,count=m.generation,revision=m.tag,desktop=True,persistent=True,verified=True)
            for key,bad in [('bank',1-bank),('count',r.count-1),('revision',BASE),('desktop',False),
                            ('verified',False),('persistent',False),('desktop',1)]:
                with self.assertRaises(ValueError):
                    j.confirm(r,KEY,**{**params,key:bad})
            m.confirm()
            self.assertEqual(m.latest().previous,prev)
            self.assertEqual(m.boot(),bank)
            self.assertEqual(m.latest().high,seq)
        previous=m.latest().previous
        m.store(j.rollback(m.latest()))
        self.assertEqual(m.boot(),previous)
        self.assertEqual(m.latest().high,31)
        m.store(j.rollback(m.latest()))
        self.assertEqual(m.boot(),j.NONE)
        with self.assertRaises(ValueError):m.store(j.rollback(m.latest()))

    def test_invalid_candidate_and_corrupted_confirmed_copy(self):
        m=Medium()
        m.accepted(3)
        first=m.latest().good
        m.accepted(4)
        second=m.latest().good
        m.banks[second]=bit(m.banks[second],399)
        self.assertEqual(m.boot(),first)
        m.stage(5)
        m.banks[m.latest().pending]=b'x'*8192
        self.assertEqual(m.boot(),first)
        m.banks[first]=bytes(4096)
        self.assertEqual(m.boot(),j.NONE)
        self.assertEqual(m.latest().count,m.generation)

    def test_invalid_sectors_and_unrelated_install(self):
        m=Medium()
        m.stage(7)
        valid=list(m.raw)
        self.assertEqual(j.select([bytes(4096),valid[1]],ID,KEY)[1].count,2)
        foreign=Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        for identity,key in ((ID,foreign),(bit(ID,0),KEY),(bit(ID,47),KEY)):
            with self.assertRaises(ValueError):j.select(valid,identity,key)
        for i in (0,8,12,16,32,80,112,146,148,256,511,512,767,808,4080):
            bad=checked(bit(valid[0],i))
            with self.assertRaises(ValueError):j.select([bad,valid[1]],ID,KEY)
        for bad in ([bytes(4096)]*2,valid[::-1],[valid[0],valid[0]],valid[:1]):
            with self.assertRaises(ValueError):j.select(bad,ID,KEY)
        # A perfectly signed ticket is not a valid selection without monotonic records.
        with self.assertRaises(ValueError):
            j.select([j.pack(j.Record(5,7),ID,KEY),valid[1]],ID,KEY)

    def test_image_framing_and_delivery(self):
        packed=payload(42)
        t=ticket(42)
        self.assertEqual(j.verify_payload(packed,KEY,t)['sequence'],42)
        for i in (0,8,16,20,24,28,2040,2064,2072,2076,len(packed)-1):
            altered=bit(packed,i)
            with self.assertRaises(ValueError):j.verify_payload(altered,KEY,t)
            with self.assertRaises(ValueError):j.verify_payload(altered,KEY,ticket(42,altered))
        with self.assertRaises(ValueError):j.verify_payload(packed[:-4096],KEY,t)
        for i in range(len(t)):
            with self.assertRaises(ValueError):j.offer(j.Record(2,3),KEY,bit(t,i))

    def test_wire_and_identifier_consistency(self):
        import re
        hdr=(ROOT/'ota/common/ShengOtaJournal.h').read_text()
        vals=hdr.split('target[32]={',1)[1].split('}',1)[0]
        self.assertEqual(bytes(int(i,16) for i in vals.split(',')),ch.CONTEXT)
        r=j.initial(ID,KEY,123)[0]
        self.assertEqual(r[:8],b'SHOTA1\r\n')
        self.assertEqual(r[32:80],ID)
        self.assertEqual(r[80:112],hashlib.sha256(KEY).digest())
        self.assertEqual(r[112:144],ch.CONTEXT)
        self.assertEqual(r[144:148],bytes((3,3,3,0)))
        self.assertEqual(len(r),4096)
        for m in (0,1,2,3,4):
            for count in (1,2**32-1,2**32,2**63-1):
                s=dict(mode=m,count=count,revision=REV)
                req=kernel.message('stage',s,ticket(9))
                self.assertEqual((len(req),req[:8],req[24:44]),(320,b'SHOTACT1',bytes.fromhex(REV)))
                self.assertEqual(struct.unpack_from('<IIQ',req,8),(1,m,count))
                self.assertEqual(req[64:],ticket(9))

    def test_source_integrity(self):
        # Any driver-to-bridge wire change needs a matching fixture update.
        control=(ROOT/'ota/kernel/ShengOtaControl.c').read_text()
        code=(ROOT/'tools/sheng-ota/control.c').read_text()
        for unit in [control,code]:
            self.assertIn('SHOTACT1',unit)
            self.assertIn('320u',unit)
            self.assertIn('192u',unit)
        body=control.split('static int transact(',1)[1]
        self.assertLess(body.index('shota_trusted(ticket)'),body.index('shota_store_open'))
        self.assertLess(body.index('stage_payload(req'),body.index('shota_store_write(target,1,record)'))
        self.assertIn('kauth_cred_getuid(kauth_cred_get())!=0',control)
        self.assertIn('CTLFLAG_MASKED',control)
        self.assertIn('error==EAGAIN ? EBUSY : error',control)


REV='a1'*20
if __name__=='__main__':
    unittest.main(verbosity=2)
