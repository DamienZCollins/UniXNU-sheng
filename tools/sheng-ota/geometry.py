# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read-only checks for in-memory sheng LUN 0 metadata and a packed Data seed."""
import hashlib
import struct
import zlib


BLOCK = 4096
USER_FIRST, USER_LAST = 3094592, 64007162
BLOCKS = USER_LAST + 6
ROOT_BYTES = 17603493888
ROOT_END = USER_FIRST + ROOT_BYTES // BLOCK
ROOT_DIGEST = bytes.fromhex('7fe4878a7bf251fc9cb6a739fab08e22db712133a24ca61d8f95b07fd205f276')
DATA_FIRST, DATA_PAGES = 8693098, 55050240
DATA_END = DATA_FIRST + 1 + (DATA_PAGES + 32767) // 32768 + DATA_PAGES
FIRST, BANK0, BANK1, BANK_BLOCKS, END = 63746048, 63746304, 63795456, 49152, 63844608
EXPORT_FIRST = USER_LAST + 1 - 8192 - 65536
_HEADER = struct.Struct('<8sIIIIQQQQ16sQIII')
_ENTRY = struct.Struct('<16s16sQQQ72s')


def _check(valid, field):
    if not valid:
        raise ValueError(f'Unsupported sheng OTA layout ({field}).')


def _snapshot(buffer, blocks):
    _check(type(buffer) in (bytes, bytearray, memoryview) and memoryview(buffer).nbytes == BLOCK * blocks,
           'incomplete metadata')
    return bytes(buffer)


def _identity(value):
    return value not in (bytes(len(value)), b'\xff' * len(value))


def _gpt(header, reserved, blocks, backup):
    magic, rev, size, crc, zero, here, other, first, last, disk, table, count, width, checksum = (
        _HEADER.unpack_from(header))
    _check((magic, rev, size, zero) == (b'EFI PART', 0x10000, _HEADER.size, 0) and _identity(disk),
           'GPT header')
    _check(zlib.crc32(header[:16] + bytes(4) + header[20:size]) == crc, 'GPT header CRC')
    locations = (blocks - 1, 1, blocks - 5) if backup else (1, blocks - 1, 2)
    _check((here, other, table) == locations and 6 <= first <= USER_FIRST and last == USER_LAST
           and width == _ENTRY.size and count in (32, 64, 96, 128), 'GPT geometry')
    entries = reserved[:count * width]
    _check(zlib.crc32(entries) == checksum, 'GPT array CRC')
    return first, disk, entries


def _partitions(first, disk, entries):
    identifiers, labels, spans = {disk}, set(), []
    found = False
    for kind, guid, start, end, _, raw in _ENTRY.iter_unpack(entries):
        if kind == bytes(16):
            continue
        _check(_identity(guid) and guid not in identifiers, 'partition identifier')
        identifiers.add(guid)
        _check(first <= start <= end <= USER_LAST, 'partition bounds')
        spans.append((start, end))
        name = raw[::2].rstrip(b'\0')
        _check(not any(raw[1::2]) and name and name == name.strip(b' ') and
               all(32 <= c <= 126 for c in name) and name.lower() not in labels and
               name.lower() not in (b'boot_a', b'boot_b'), 'partition label or LUN')
        labels.add(name.lower())
        if name == b'userdata':
            _check((start, end) == (USER_FIRST, USER_LAST), 'userdata boundaries')
            found = True
    spans.sort()
    _check(found and all(left[1] < right[0] for left, right in zip(spans, spans[1:])),
           'missing userdata or overlapping partitions')


def inspect(front, tail, blocks, root, data) -> bytes:
    """Validate fixed metadata windows. Keep the 48-byte result local and out of logs."""
    _check(type(blocks) is int and blocks == BLOCKS, 'LUN 0 capacity')
    front, tail = _snapshot(front, 6), _snapshot(tail, 5)
    root, data = _snapshot(root, 1), _snapshot(data, 1)
    start, count = struct.unpack_from('<II', front, 454)
    _check(front[510:512] == b'\x55\xaa' and front[450] == 0xee and start == 1
           and count in (blocks - 1, 0xffffffff) and not any(front[462:510]), 'protective MBR')
    primary = _gpt(front[BLOCK:2*BLOCK], front[2*BLOCK:], blocks, False)
    _check(primary == _gpt(tail[-BLOCK:], tail[:-BLOCK], blocks, True), 'inconsistent GPT copies')
    _partitions(*primary)

    # The pin covers the six generated 26C5035r entries, including offsets,
    # lengths, names, content digests and zero padding. Follow no disk pointers.
    _check(struct.unpack_from('<8sIIQ', root) == (b'SHNGROOT', 2, 6, ROOT_BYTES) and
           root[4064:] == ROOT_DIGEST == hashlib.sha256(root[:4064]).digest(), '26C5035r root manifest')
    _check(struct.unpack_from('<8sIIQ', data) == (b'SHNGDATA', 1, 64, DATA_PAGES)
           and _identity(data[24:56]) and zlib.crc32(data[:60]) == struct.unpack_from('<I', data, 60)[0]
           and not any(data[64:]), 'persistent Data header')
    _check(ROOT_END + 1024 <= DATA_FIRST and DATA_END == USER_LAST + 1 - 262144
           and DATA_END <= FIRST and FIRST + 2 <= BANK0 and BANK0 + BANK_BLOCKS == BANK1
           and BANK1 + BANK_BLOCKS == END <= EXPORT_FIRST, 'shared reservation')
    return primary[1] + data[24:56]


def seed_identity(packed: bytes) -> bytes:
    """Compute RamBlock's large-disk identity from a bounded 210 GiB DBRDISK1 seed."""
    _check(type(packed) is bytes and 32 <= len(packed) <= 0x10000000, 'packed seed length')
    magic, version, block, size, count = struct.unpack_from('<8sIIQQ', packed)
    _check((magic, version, block, size) == (b'DBRDISK1', 1, BLOCK, DATA_PAGES * BLOCK)
           and count <= min(65536, (len(packed) - 32) // 16), 'packed seed geometry')
    digest = hashlib.sha256(b'SHNGSEED2' + struct.pack('<Q', size))
    cursor, end = 32 + 16 * count, 0
    source, zero = memoryview(packed), bytes(BLOCK)
    for i in range(count):
        start, length = struct.unpack_from('<QQ', packed, 32 + 16 * i)
        _check(length and not (start | length) % BLOCK and end <= start <= size
               and length <= size - start and length <= len(packed) - cursor, 'packed seed extent')
        for offset in range(0, length, BLOCK):
            page = source[cursor + offset:cursor + offset + BLOCK]
            if page != zero:
                digest.update(struct.pack('<Q', (start + offset) // BLOCK))
                digest.update(page)
        end, cursor = start + length, cursor + length
    _check(cursor == len(packed), 'packed seed trailing data')
    return digest.digest()
