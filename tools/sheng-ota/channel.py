# SPDX-License-Identifier: BSD-2-Clause-Patent
"""A narrow owner-signed update channel for one fixed sheng maintenance profile.

Signatures are standard Ed25519. A catalogue is short lived. The detached
payload ticket remains bootable offline after the catalogue has expired.
"""
import base64
import hashlib
import json
import re
import struct
import time
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PROFILE = 'sheng/26C5035r/8gb/16k'
DOMAIN = b'UniXNU sheng OTA catalogue v1\0'
CONTEXT = hashlib.sha256(b'UniXNU:sheng:SM8550:8+256:26C5035r:16k:single:payload-1').digest()
TICKET = struct.Struct('<8sIIQQ20s4x64s32s32sQ')
TICKET_MAGIC = b'SHNGOTA1'
MAX_SEQ = (1 << 53) - 1
MAX_LIFETIME = 31 * 86400
DESKTOP = ('Sheng-Desk.zip', 'Sheng-Power.zip', 'Sheng-Tools.zip')
KERNEL = 'sheng-8gb.tar.age'
LIMITS = {**dict.fromkeys(DESKTOP, 32 * 1024**2), KERNEL: 194 * 1024**2}
BANK_LIMIT = 192 * 1024**2
SHA = re.compile('[0-9a-f]{64}')
REVISION = re.compile('[0-9a-f]{40}')


def require(test, reason):
    if not test:
        raise ValueError(reason)


def encode(obj):
    return json.dumps(obj, allow_nan=False, ensure_ascii=True, sort_keys=True, separators=(',',':')).encode('ascii')


def decode(data):
    def reject(_):
        raise ValueError('Only integer metadata is supported')

    def unique(pairs):
        out = dict(pairs)
        require(len(out)==len(pairs), 'Duplicate metadata field')
        return out
    try:
        require(type(data) is bytes and 0 < len(data) <= 65536, 'Invalid record length')
        result = json.loads(data.decode('ascii'), object_pairs_hook=unique, parse_float=reject, parse_constant=reject)
        require(type(result) is dict, 'Expected an object')
        return result
    except (UnicodeError, RecursionError, TypeError, ValueError):
        raise ValueError('Invalid update metadata') from None


def text64(value):
    return base64.b64encode(value).decode('ascii')


def binary(value, size):
    try:
        require(type(value) is str and len(value) == ((size+2)//3)*4, 'Invalid binary field')
        data = base64.b64decode(value, validate=True)
        require(len(data)==size and text64(data)==value, 'Noncanonical binary field')
        return data
    except (ValueError, TypeError, UnicodeError):
        raise ValueError('Invalid base64 data') from None


def key_bytes(key):
    require(type(key) is bytes and len(key)==32 and key!=bytes(32), 'Expected a pinned Ed25519 public key')
    return key


def fingerprint(key):
    return hashlib.sha256(key_bytes(key)).hexdigest()


def verify(key, signature, message):
    try:
        Ed25519PublicKey.from_public_bytes(key_bytes(key)).verify(signature, message)
    except (ValueError, TypeError, InvalidSignature):
        raise ValueError('Update signature rejected') from None


def check_head(sequence, revision):
    require(type(sequence) is int and 0 < sequence <= MAX_SEQ, 'Invalid release number')
    require(type(revision) is str and REVISION.fullmatch(revision) and revision != '0'*40, 'Invalid revision')


def ticket_message(key, sequence, revision, size, sha512, floor=0):
    check_head(sequence, revision)
    require(type(size) is int and 4096 <= size <= BANK_LIMIT and size%4096==0, 'Invalid payload size')
    require(type(sha512) is bytes and len(sha512)==64 and any(sha512), 'Invalid payload hash')
    require(type(floor) is int and 0<=floor<sequence,'Candidate must exceed its firmware baseline')
    return TICKET.pack(TICKET_MAGIC, 1, 0x8550, sequence, size, bytes.fromhex(revision),
                       sha512, bytes.fromhex(fingerprint(key)), CONTEXT, floor)


def read_ticket(key, raw):
    require(type(raw) is bytes and len(raw)==256, 'Bad payload ticket')
    message = raw[:TICKET.size]
    verify(key, raw[TICKET.size:], message)
    _,_,_,sequence,size,revision,digest,_,_,floor = TICKET.unpack(message)
    require(ticket_message(key,sequence,revision.hex(),size,digest,floor)==message,'Wrong OTA boot target')
    return dict(sequence=sequence,revision=revision.hex(),size=size,sha512=digest.hex(),floor=floor)


def validate(document, key, now=None):
    fields = {'schema','target','sequence','revision','issued','expires','files'}
    require(type(document) is dict and document.keys()==fields, 'Unexpected catalogue fields')
    require(type(document['schema']) is int and document['schema']==1 and document['target']==PROFILE,
            'Not a sheng maintenance release')
    seq, revision = document['sequence'],document['revision']
    check_head(seq, revision)
    start,end = document['issued'],document['expires']
    now = int(time.time()) if now is None else now
    require(type(start) is int and type(end) is int and 0 < start <= now+300 and
            start < end <= start+MAX_LIFETIME and now < end, 'Catalogue expired or clock inconsistent')
    files = document['files']
    require(type(files) is dict and files.keys() in (set(DESKTOP),{KERNEL},set(LIMITS)),
            'Missing release component or unsupported target')
    for name,item in files.items():
        fields = {'bytes','sha256'}
        if name==KERNEL:
            fields |= {'image_bytes','image_sha256','manifest_sha256','ticket'}
        require(type(item) is dict and item.keys()==fields and type(item['bytes']) is int and
                0<item['bytes']<=LIMITS[name] and type(item['sha256']) is str and
                SHA.fullmatch(item['sha256']), 'Invalid target digest or size')
        if name==KERNEL:
            require(type(item['image_bytes']) is int and 4096<item['image_bytes']<=BANK_LIMIT and
                    item['image_bytes']%4096==0 and type(item['image_sha256']) is str and
                    SHA.fullmatch(item['image_sha256']) and item['image_bytes']<item['bytes'] and
                    type(item['manifest_sha256']) is str and SHA.fullmatch(item['manifest_sha256']),
                    'Invalid protected boot metadata')
            ticket = read_ticket(key,binary(item['ticket'],256))
            require((ticket['sequence'],ticket['revision'])==(seq,revision),'Ticket and catalogue differ')
    return document


def envelope(document, signer):
    body = encode(document)
    return encode(dict(release=document,signature=text64(signer.sign(DOMAIN+body))))+b'\n'


def authenticate(raw, key, now=None):
    record = decode(raw)
    require(record.keys()=={'release','signature'},'Unexpected envelope')
    body = encode(record['release'])
    verify(key,binary(record['signature'],64),DOMAIN+body)
    return validate(record['release'],key,now)


def generation(document):
    return hashlib.sha256(encode(document)).hexdigest()
