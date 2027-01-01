# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Reference implementation of the sheng dual-record boot decision.

This module does not open a disk or invoke a platform utility. Both callers
and the matching C implementation must verify payload bytes on every boot.
"""
from dataclasses import dataclass, replace
import hashlib
import struct
import zlib
import channel
from channel import require

NONE=3                         # Built-in recovery payload when used as good.
MAGIC=b'SHOTA1\r\n'
MAX_COUNT=2**63-1
MAX_ATTEMPTS=2
SIZE=4096
SENTINEL=bytes(256)
OFFSETS=(256,512)


@dataclass(frozen=True)
class Record:
    count:int
    high:int
    good:int=NONE
    pending:int=NONE
    previous:int=NONE
    attempts:int=0
    tickets:tuple=(SENTINEL,SENTINEL)


def check(record,key):
    r=record
    require(1<=r.count<=MAX_COUNT and 0<=r.high<=channel.MAX_SEQ and
            r.good in (0,1,NONE) and r.pending in (0,1,NONE) and r.previous in (0,1,NONE) and
            0<=r.attempts<=MAX_ATTEMPTS and len(r.tickets)==2,'Invalid OTA state')
    require((r.pending==NONE or (r.pending!=r.good and r.previous==NONE)) and
            (r.previous==NONE or (r.good!=NONE and r.previous!=r.good)) and
            (not r.attempts or r.pending!=NONE),'Conflicting OTA selectors')
    seq=[0,0]
    for bank,ticket in enumerate(r.tickets):
        if bank in (r.good,r.pending,r.previous):
            meta=channel.read_ticket(key,ticket)
            seq[bank]=meta['sequence']
            require(seq[bank]<=r.high,'Ticket sequence exceeds release floor')
        else:
            require(ticket==SENTINEL,'Unreferenced boot ticket')
    if r.pending!=NONE:
        require(seq[r.pending]==r.high and (r.good==NONE or seq[r.good]<r.high),'Pending downgrade')
    if r.previous!=NONE:
        require(seq[r.previous]<seq[r.good],'Invalid rollback direction')
    return r


def pack(record,identity,key):
    r=check(record,key)
    require(type(identity) is bytes and len(identity)==48 and any(identity[:16]) and any(identity[16:]),
            'Missing board binding')
    data=bytearray(SIZE)
    struct.pack_into('<8sIIQQ',data,0,MAGIC,1,SIZE,r.count,r.high)
    data[32:80]=identity
    data[80:112]=bytes.fromhex(channel.fingerprint(key))
    data[112:144]=channel.CONTEXT
    data[144:148]=bytes((r.good,r.pending,r.previous,r.attempts))
    for i,ticket in enumerate(r.tickets):
        data[OFFSETS[i]:OFFSETS[i]+256]=ticket
    struct.pack_into('<I',data,SIZE-4,zlib.crc32(data[:SIZE-4]))
    return bytes(data)


def unpack(raw,identity,key):
    require(len(raw)==SIZE and zlib.crc32(raw[:-4])==int.from_bytes(raw[-4:],'little'),'Record CRC')
    count,high=struct.unpack_from('<QQ',raw,16)
    r=Record(count,high,*raw[144:148],tuple(bytes(raw[i:i+256]) for i in OFFSETS))
    require(pack(r,identity,key)==raw,'Unknown or noncanonical OTA record')
    return r


def initial(identity,public_key,floor):
    require(type(floor) is int and 0<=floor<channel.MAX_SEQ,'Invalid initial floor')
    return tuple(pack(Record(c,floor),identity,public_key) for c in (1,2))


def select(pair,identity,key):
    require(len(pair)==2 and all(len(p)==SIZE for p in pair),'Expected two complete record sectors')
    valid=[]
    for slot,raw in enumerate(pair):
        try:
            current=unpack(raw,identity,key)
        except ValueError:
            # A torn or absent record can coexist with a known valid one.
            # An intact, conflicting version or identity invalidates the pair.
            require(zlib.crc32(raw[:-4])!=int.from_bytes(raw[-4:],'little'),
                    'Foreign or invalid intact record')
            continue
        require((current.count-1)%2==slot,'Wrong journal position')
        valid.append((slot,current))
    require(valid,'No valid journal')
    if len(valid)==2:
        valid.sort(key=lambda item:item[1].count)
        old,new=valid[0][1],valid[1][1]
        require(new.count==old.count+1 and new.high>=old.high,'Discontinuous history')
    return valid[-1]


def next_record(r,**kw):
    require(r.count<MAX_COUNT,'End of supported journal')
    return replace(r,count=r.count+1,**kw)


def offer(r,key,ticket):
    check(r,key)
    require(r.pending==NONE,'Previous update pending')
    meta=channel.read_ticket(key,ticket)
    require(meta['sequence']>r.high,'Release already processed')
    target=1 if r.good==0 else 0
    saved=list(r.tickets)
    saved[target]=ticket
    return check(next_record(r,high=meta['sequence'],previous=NONE,pending=target,
                             attempts=0,tickets=tuple(saved)),key)


def cancel(r):
    require(r.pending!=NONE,'No candidate')
    saved=list(r.tickets)
    saved[r.pending]=SENTINEL
    return next_record(r,pending=NONE,attempts=0,tickets=tuple(saved))


def choose(r,available):
    """Return the boot bank and a record that MUST persist before using it.

    Failure to save a changed record forbids the candidate. The embedded
    fallback has no external dependencies. Bad candidates never become good.
    """
    original=r
    if r.pending!=NONE:
        if r.attempts<MAX_ATTEMPTS and available(r.pending):
            return r.pending,next_record(r,attempts=r.attempts+1)
        r=cancel(r)
    if r.good!=NONE and not available(r.good):
        other=r.previous if r.previous!=NONE and available(r.previous) else NONE
        tickets=tuple(t if i==other else SENTINEL for i,t in enumerate(r.tickets))
        # One write per boot, even after cancelling a bad pending bank.
        r=next_record(original,good=other,pending=NONE,attempts=0,
                  previous=NONE,tickets=tickets)
    return r.good,r


def confirm(r,key,*,bank,count,revision,desktop,persistent,verified):
    require(desktop is True and persistent is True and verified is True,'Healthy desktop required')
    require(count==r.count and bank==r.pending and bank!=NONE and r.attempts>0 and
            channel.read_ticket(key,r.tickets[bank])['revision']==revision,'Stale or foreign confirmation')
    return check(next_record(r,good=bank,previous=r.good,pending=NONE,attempts=0),key)


def rollback(r):
    if r.pending!=NONE:
        return cancel(r)
    require(r.good!=NONE,'Already using embedded recovery')
    saved=list(r.tickets)
    saved[r.good]=SENTINEL
    return next_record(r,good=r.previous,previous=NONE,tickets=tuple(saved))


def verify_payload(payload,key,ticket):
    info=channel.read_ticket(key,ticket)
    require(len(payload)==info['size'] and hashlib.sha512(payload).hexdigest()==info['sha512'],
            'Signed bank digest mismatch')
    require(struct.unpack_from('<8sQII',payload)==(b'UNXNFAT1',256<<20,1<<20,256),
            'Wrong packed FAT layout')
    end=24+256*8
    for i in range(256):
        start,length=struct.unpack_from('<II',payload,24+8*i)
        require(start==end and 8<=length<=2<<20 and start+length<=len(payload) and
                struct.unpack_from('<II',payload,start)==(length-8,1<<20),'Invalid EFI chunk')
        end=start+length+(-length%8)
        require(not any(payload[start+length:end]),'Unexpected alignment padding')
    require(len(payload)==end+(-end%4096) and not any(payload[end:]),'Noncanonical FAT tail')
    return info
