#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check synthetic LUN metadata and sparse pages without opening a disk or seed."""
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import tomllib
import unittest
from unittest.mock import patch
import zlib

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools/sheng-ota'))
import geometry

BUILD = 'macos-27.3-26C5035r'
B = 4096
BLOCKS = 64007168
USER = (3094592, 64007162)
DISK = b'fixture disk id!'
SEED = hashlib.sha256(b'synthetic overlay').digest()


def manifest():
    """Reproduce the profile's public metadata in memory, with no payload bytes."""
    windows, tables = [], []
    for label in ('OS', 'SystemOS', 'App'):
        path = REPO / 'scripts/policies' / BUILD / label
        record = json.loads((path / 'verification.json').read_text(encoding='utf-8'))
        size = record['image_bytes']
        windows.append((label, size, 512, 1, bytes.fromhex(record['image_sha256'])))
        # Only the public hash-table digest at offset 88. No key is needed.
        with (path / 'manifest.header.bin').open('rb') as header:
            header.seek(88)
            tables.append((label + '.vroot', ((size + B - 1) // B) * 32, B, 3, header.read(32)))
    root = bytearray(B)
    mib = 1024 * 1024
    cursor = mib
    for i, (name, size, block, flags, digest) in enumerate(windows + tables):
        struct.pack_into('<32sQQII32s', root, 24 + i * 128, name.encode(), cursor, size, block, flags, digest)
        cursor += (size + mib - 1) // mib * mib
    struct.pack_into('<8sIIQ', root, 0, b'SHNGROOT', 2, 6, cursor)
    root[4064:] = hashlib.sha256(root[:4064]).digest()
    return root


def data_header(seed=SEED):
    data = bytearray(B)
    struct.pack_into('<8sIIQ32sI', data, 0, b'SHNGDATA', 1, 64, 210 * 2**18, seed, 1)
    struct.pack_into('<I', data, 60, zlib.crc32(data[:60]))
    return data


def entry(name, start, end, uid):
    return struct.pack('<16s16sQQQ72s', b'T' * 16, bytes([uid]) * 16, start, end, 0, name.encode('utf-16-le'))


PARTS = (entry('metadata', 16, 99, 1), entry('other', 100, 199, 2), entry('userdata', *USER, 3))


def fix_header(window, pos):
    struct.pack_into('<I', window, pos + 16, 0)
    struct.pack_into('<I', window, pos + 16, zlib.crc32(window[pos:pos+92]))


def gpt(parts=PARTS, count=128, disk=DISK):
    front, tail = bytearray(6 * B), bytearray(5 * B)
    front[510:512] = b'\x55\xaa'
    front[450] = 0xee
    struct.pack_into('<II', front, 454, 1, BLOCKS - 1)
    entries = b''.join(parts).ljust(count * 128, b'\0')
    for window, pos, here, peer, table, offset in (
            (front, B, 1, BLOCKS - 1, 2, 2 * B), (tail, 4 * B, BLOCKS - 1, 1, BLOCKS - 5, 0)):
        window[offset:offset + len(entries)] = entries
        struct.pack_into('<8sIIIIQQQQ16sQIII', window, pos, b'EFI PART', 0x10000, 92, 0, 0,
                         here, peer, 6, USER[1], disk, table, count, 128, zlib.crc32(entries))
        fix_header(window, pos)
    return front, tail


def packed(*extents):
    return (struct.pack('<8sIIQQ', b'DBRDISK1', 1, B, 210 << 30, len(extents))
            + b''.join(struct.pack('<QQ', at * B, len(blob)) for at, blob in extents)
            + b''.join(blob for _, blob in extents))


class Geometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = bytes(manifest())
        cls.data = bytes(data_header())

    def inspect(self, pair=None, blocks=BLOCKS, root=None, data=None):
        front, tail = gpt() if pair is None else pair
        return geometry.inspect(front, tail, blocks, self.root if root is None else root,
                                self.data if data is None else data)

    def reject(self, *args, **kwargs):
        with self.assertRaisesRegex(ValueError, 'Unsupported sheng OTA layout') as caught:
            self.inspect(*args, **kwargs)
        for secret in (DISK.decode(), DISK.hex(), SEED.hex(), self.root[4064:].hex()):
            self.assertNotIn(secret, str(caught.exception))

    def test_source_contract(self):
        board = tomllib.loads((REPO / 'board.toml').read_text(encoding='utf-8'))
        self.assertEqual(board['userdata'], dict(first_lba=USER[0], last_lba=USER[1], lba_bytes=B))
        profile = board['os_overrides'][BUILD]['payload']
        self.assertEqual(profile['runtime']['data_gib'], 210)
        self.assertIn('data-persist=2', profile['kernel_args'])
        self.assertFalse(any(arg.startswith('log-reserve=') for arg in profile['kernel_args']))
        self.assertIn('CONFIG_XNU_SOURCE_STORAGE_TABLES="userdata"',
                      (REPO / 'configs/sheng_macos_defconfig').read_text(encoding='utf-8'))
        self.assertEqual((geometry.ROOT_END, geometry.DATA_END, geometry.EXPORT_FIRST),
                         (7392320, 63745019, 63933435))
        self.assertEqual(self.root[4064:], geometry.ROOT_DIGEST)

    def test_shared_c_layout_and_digest_static(self):
        common = REPO / 'ota/common'
        layout = (common / 'ShengOtaLayout.h').read_text(encoding='utf-8')
        header = (common / 'ShengOtaGeometry.h').read_text(encoding='utf-8')
        constants = dict(re.findall(r'#define SHOTA_(\w+)\s+(\d+)u\b', layout))
        for name in ('BLOCK', 'USER_FIRST', 'USER_LAST', 'DATA_FIRST', 'DATA_PAGES',
                     'FIRST', 'BANK0', 'BANK1', 'BANK_BLOCKS', 'END'):
            self.assertEqual(int(constants[name]), getattr(geometry, name))
            self.assertIn('SHOTA_' + name + ' != ' + constants[name] + 'u', header)
        pin = re.search(r'expected\[32\]\s*=\s*\{([^}]+)\}', header)[1]
        self.assertEqual(bytes.fromhex(''.join(re.findall(r'0x([0-9a-f]{2})', pin))), self.root[4064:])
        for guard in ('shota_sha256(root, 4064, digest) == 1', 'shota_crc32(data, 60)',
                      'shota_crc32(copy, 92)', 'shota_crc32(entries, count * 128u)',
                      'i >= 16 && i < 20', 'blocks != SHOTA_USER_LAST + 6ULL',
                      f'size == {geometry.ROOT_BYTES}ULL', 'identity[16 + i] = data[24 + i]'):
            self.assertIn(guard, header)
        self.assertEqual(re.findall(r'^#include (.+)$', header, re.MULTILINE), ['"ShengOtaLayout.h"'])
        self.assertNotRegex(header, r'\b(?:printf|printk|fopen|read|write|malloc)\s*\(')

    def test_valid_copies_and_undeclared_padding(self):
        for count in (32, 64, 96, 128):
            front, tail = gpt(count=count)
            struct.pack_into('<I', front, 458, 0xffffffff)
            if count < 128:
                tail[count*128] = 0xaa
            original = bytes(front), bytes(tail)
            self.assertEqual(self.inspect((front, memoryview(tail))), DISK + SEED)
            self.assertEqual((front, tail), original)

    def test_metadata_extents_and_capacity(self):
        for size in (True, None, BLOCKS - 1, BLOCKS + 1, 2**64, float(BLOCKS)):
            self.reject(blocks=size)
        front, tail = gpt()
        for pair in ((front[:-1], tail), (front, tail + b'x'), (tail, front), (None, tail)):
            self.reject(pair)
        self.reject(root=self.root[:-1])
        self.reject(data=self.data + b'\0')

    def test_protective_mbr(self):
        for pos in (450, 454, 458, 462, 509, 510, 511):
            front, tail = gpt()
            front[pos] ^= 1
            self.reject((front, tail))

    def test_each_gpt_header_and_array(self):
        for index, at, entries in ((0, B, 2*B), (1, 4*B, 0)):
            for where in (at+16, entries+48):
                pair = gpt()
                pair[index][where] ^= 1
                self.reject(pair)
            for offset, value in ((0, 0), (8, 2), (12, 91), (20, 1), (24, 2), (32, 7),
                                  (40, 5), (48, USER[1] + 1), (72, 3), (80, 0), (80, 129),
                                  (80, 31), (84, 256), (88, 1)):
                pair = gpt()
                struct.pack_into('<I', pair[index], at + offset, value)
                fix_header(pair[index], at)
                self.reject(pair)
        for other in (gpt(count=64), gpt(disk=b'X'*16), gpt((entry('different',16,99,1), *PARTS[1:]))):
            self.reject((gpt()[0], other[1]))
        for bad in (bytes(16), b'\xff'*16, bytes([1])*16):
            self.reject(gpt(disk=bad))

    def test_valid_crcs_do_not_authorize_other_layouts(self):
        for parts in (PARTS[:2], (*PARTS[:2], entry('userdata', USER[0]+1, USER[1], 3)),
                      (*PARTS[:2], entry('userdata', USER[0], USER[1]-1, 3)),
                      (*PARTS[:2], entry('USERDATA', *USER, 3)),
                      (entry('a', 6, 100, 5), *PARTS[1:]), (entry('a', 4, 8, 5), *PARTS[1:]),
                      (*PARTS, entry('invalid', 401, 400, 6)), (*PARTS, entry('x', 499, 2**64-1, 6)),
                      (*PARTS, entry('hidden', geometry.FIRST, geometry.END-1, 6))):
            self.reject(gpt(parts))
        for label in ('boot_a', 'BOOt_b', 'Metadata', '', 'userdata', 'a\0b', ' start', 'end ', '坏'):
            self.reject(gpt((*PARTS, entry(label, 201, 220, 4))))
        for uid in (0, 1, 255):
            self.reject(gpt((*PARTS, entry('extra', 201, 220, uid))))

    def test_root_rejects_recomputed_bad_manifests(self):
        for offset in (0, 8, 12, 16, 24, 24+32, 24+40, 24+48, 24+52, 24+56,
                       24+128*3+32, 24+128*5+56, 4063, 4064, 4095):
            root = bytearray(self.root)
            root[offset] ^= 1
            self.reject(root=root)
            if offset < 4064:
                root[4064:] = hashlib.sha256(root[:4064]).digest()
                self.reject(root=root)
        root = bytearray(self.root)
        root[24+128+32:24+128+40] = root[24+32:24+40]
        root[4064:] = hashlib.sha256(root[:4064]).digest()
        self.reject(root=root)

    def test_data_header_and_local_identity(self):
        for offset in (0, 8, 12, 16, 24, 56, 60, 64, B-1):
            data = bytearray(self.data)
            data[offset] ^= 1
            self.reject(data=data)
            if offset in (0, 8, 12, 16):
                struct.pack_into('<I', data, 60, zlib.crc32(data[:60]))
                self.reject(data=data)
        for bad in (bytes(32), b'\xff'*32):
            self.reject(data=data_header(bad))
        self.assertEqual(self.inspect(gpt(disk=b'X'*16), data=data_header(b'Y'*32)), b'X'*16 + b'Y'*32)

    def test_reservation_conflicts(self):
        for field, value in (('DATA_FIRST', geometry.ROOT_END + 10), ('DATA_END', geometry.FIRST),
                             ('FIRST', geometry.DATA_END - 1), ('BANK0', geometry.FIRST + 1),
                             ('BANK1', geometry.BANK1 - 1), ('EXPORT_FIRST', geometry.END - 1)):
            with patch.object(geometry, field, value):
                self.reject()

    def test_seed_identity_uses_nonzero_page_indices(self):
        a, b = b'A' * B, b'B' * B
        last = 210 * 2**18 - 1
        expected = hashlib.sha256(b'SHNGSEED2' + (210 << 30).to_bytes(8, 'little') +
                                  (7).to_bytes(8, 'little') + a + last.to_bytes(8, 'little') + b).digest()
        for seed in (packed((7, a), (last, b)), packed((6, bytes(B) + a + bytes(B)), (last, b))):
            self.assertEqual(geometry.seed_identity(seed), expected)
            self.assertNotEqual(hashlib.sha256(seed).digest(), expected)
            self.assertEqual(self.inspect(data=data_header(expected))[16:], geometry.seed_identity(seed))
        self.assertNotEqual(geometry.seed_identity(packed((8, a), (last, b))), expected)

    def test_seed_rejects_malformed_ranges(self):
        page = b'X' * B
        seed = packed((5, page))
        bad = [b'', seed[:31], seed[:-1], seed + b'\0', packed((1, b'')), packed((2, page[:-1])),
               packed((1, page), (1, page)), packed((3, page), (1, page)), packed((210 * 2**18, page))]
        for offset, value in ((0, 0), (8, 2), (16, 2**31), (24, 65537), (32, 1), (40, 2**64-1)):
            changed = bytearray(seed)
            struct.pack_into('<Q', changed, offset, value)
            bad.append(bytes(changed))
        for source in bad:
            with self.assertRaises(ValueError):
                geometry.seed_identity(source)


if __name__ == '__main__':
    unittest.main()
