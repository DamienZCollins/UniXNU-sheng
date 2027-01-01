#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the sheng OTA source contract and exercise a sparse, in-memory transaction model.

No compiler, disk device, firmware, private key or image is used. The model
starts after ticket verification. The separate journal tests check signatures.
"""
import hashlib
from pathlib import Path
import re
import struct
import sys
import unittest
import zlib

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import sheng_ota_store as overlay

KERNEL = ROOT / 'ota/kernel'
COMMON = ROOT / 'ota/common'
STORE = (KERNEL / 'ShengOtaStore.inc').read_text('utf-8')
CONTROL = (KERNEL / 'ShengOtaControl.c').read_text('utf-8')
HEADER = (KERNEL / 'ShengOtaStore.h').read_text('utf-8')
LAYOUT = (COMMON / 'ShengOtaLayout.h').read_text('utf-8')
B, LIMIT, FIRST, BANK, LENGTH, NONE = 4096, 16, 63746048, (256, 49408), 49152, 3
IDENTITY = bytes(range(1, 49))
BINDING = IDENTITY + bytes(range(64))
UINT_MAX = (1 << 32) - 1


def compact(text):
    return re.sub(r'\s+', '', re.sub(r'//[^\n]*', '', text))


class SourceContract(unittest.TestCase):
    def ordered(self, text, *steps):
        text = compact(text)
        for step in steps:
            _, found, text = text.partition(compact(step))
            self.assertTrue(found, f'Missing or out of order: {step}')

    def test_pinned_overlay_only_appends_the_store(self):
        driver = ROOT / 'drivers/ShengUfs'
        self.assertEqual(overlay.REVISION, 'd9cdb02ce0f9a601224612cbbc791dc71c101801')
        self.assertEqual(set(overlay.PINS), {'NativeUfs.cpp', 'RootCommands.h', 'RootTransportLayout.h', 'RootLayout.h'})
        originals = {name: overlay._source(driver / name) for name in overlay.PINS}
        for name, data in originals.items():
            self.assertEqual(hashlib.sha256(data).hexdigest(), overlay.PINS[name])
            with self.subTest(modified=name), self.assertRaises(ValueError):
                overlay._check({**originals, name: data + b' '})
        files = overlay.render(driver)
        self.assertEqual(set(files), {'NativeUfs.cpp', 'ShengOtaStore.inc', 'ShengOtaStore.h',
                                      'ShengOtaGeometry.h', 'ShengOtaLayout.h'})
        self.assertEqual(files['NativeUfs.cpp'], originals['NativeUfs.cpp'] + b'\n#include "ShengOtaStore.inc"\n')
        self.assertEqual(files['ShengOtaStore.inc'], STORE.encode())
        self.assertEqual(files['ShengOtaStore.h'], HEADER.encode())
        self.assertEqual(files['ShengOtaLayout.h'], LAYOUT.encode())
        self.assertEqual(files['ShengOtaGeometry.h'], (COMMON / 'ShengOtaGeometry.h').read_text('utf-8').encode())
        self.assertIn(b'lun != 0 || !hostInWindow (lba, blocks)', originals['RootCommands.h'])
        self.assertNotRegex(compact(STORE), r'host(?:Write4k|StoreOpen|LogOpen|InWindow)\(')

    def test_geometry_and_limits(self):
        values = {name: int(value) for name, value in
                  re.findall(r'^#define\s+SHOTA_(\w+)\s+(\d+)u\b', LAYOUT + HEADER, re.M)}
        for name, n in dict(BLOCK=B, FIRST=FIRST, BANK0=FIRST+BANK[0], BANK1=FIRST+BANK[1],
                            END=FIRST+BANK[1]+LENGTH, BANK_BLOCKS=LENGTH, STORE_MAX_BLOCKS=LIMIT,
                            USER_FIRST=3094592, USER_LAST=64007162, DATA_FIRST=8693098,
                            DATA_PAGES=55050240, NONE=NONE).items():
            self.assertEqual(values[name], n, name)
        pages = values['DATA_PAGES']
        self.assertEqual(values['DATA_FIRST'] + 1 + (pages+32767)//32768 + pages, 63745019)
        self.assertLess(63745019, FIRST)
        self.assertLess(values['END'], values['USER_LAST'] + 1 - 8192 - 65536)
        self.ordered(STORE, 'PAGE_SIZE == 16384', 'storeMode() == 2', 'reserveBlocks() == 262144',
                     'gStoreOpen', 'gStoreFirst == SHOTA_DATA_FIRST', 'gStoreBlocks == kWindow',
                     'gStoreRegionFirst == gStoreFirst', 'gStoreRegionBlocks == gStoreBlocks')
        self.ordered(STORE, 'transfer(Command::Capacity', 'loadBe32(front + 4) == kTotal - 1',
                     'loadBe32(front + 8) == SHOTA_BLOCK', 'transfer(Command::Front, 0, 6',
                     'transfer(Command::Tail, 0, 5', 'transfer(Command::Root, 0, 1',
                     'transfer(Command::Data, 0, 1', 'shota_geometry(', 'gStoreGeometry.headerCrc',
                     'gStoreGeometry.entriesCrc', 'memcmp(id + 16, native_ram_block_seed_sha256, 32)')

    def test_public_call_order_and_health(self):
        api = {'open', 'read', 'permit', 'write', 'sync', 'close', 'sleep_barrier'}
        self.assertEqual(set(re.findall(r'\bshota_store_(\w+)\(', HEADER)), api)
        self.assertEqual(set(re.findall(r'extern "C" (?:int|void) shota_store_(\w+)\(', STORE)), api)
        self.assertEqual(set(re.findall(r'\bshota_store_(\w+)\(', CONTROL)), api - {'sleep_barrier'})
        self.ordered(CONTROL, 'static int transact(', 'shota_trusted(ticket)', 'board_ready(op==ShotaStage)',
                     'shota_store_open(', 'shota_store_read(0,2,', 'shota_select(', 'target=1u-(unsigned)current',
                     'shota_owned(record)', 'shota_offer(', 'stage_payload(', 'verify_bank(w,fallback,',
                     'shota_rollback(record)', 'shota_store_permit(SHOTA_NONE,target)',
                     'shota_record_valid(', 'board_ready(op==ShotaStage)', 'shota_store_write(target,1,record)',
                     'transact(req,w)', 'shota_store_close()')
        self.ordered(CONTROL, 'static int verify_bank(', '!shota_trusted(ticket)', '(i%256u)==0 && !board_ready(0)',
                     'shota_store_read(base+i,n,w->buffer)', 'shota_same(w->digest,ticket+56,64)',
                     'static int stage_payload(', 'struct sysctl_req probe=*req', 'struct sysctl_req *scan=&probe',
                     'SYSCTL_IN(scan,w->buffer',
                     '!shota_same(w->digest,ticket+56,64)', 'shota_store_permit(target,slot)', '(i%256u)==0 && !board_ready(1)',
                     'SYSCTL_IN(req,w->buffer',
                     'shota_store_write(base+i,n,w->buffer)', 'shota_same(w->digest,ticket+56,64)',
                     'shota_store_sync()', 'return verify_bank(w,target,ticket)')
        for guard in ('temp>=4000', 'level<50', 's.over_any', 's.pressure_level', 's.period_ms>1000',
                      'now-s.sample_ns>1000000000ULL', 's.gpu_mc>=80000', 's.mem_mc>=80000', 's.cpu_mc[i]>=80000'):
            self.assertIn(guard, compact(CONTROL))

    def test_transport_guards(self):
        src = compact(STORE)
        self.ordered(STORE, 'shota_store_permit(unsigned target_bank', 'current[SHOTA_GOOD]',
                     'current[SHOTA_PENDING] != SHOTA_NONE', 'target_bank != (good == 0 ? 1u : 0u)',
                     'shota_u64(old+16) >= shota_u64(current+16)', 'session.allowed = true')
        for guard in ('!ours()', 'session.failed', '&unsafeDma', 'ml_is_quiescing()', 'get_system_inshutdown()',
                      'get_system_inuserspacereboot()', 'mach_absolute_time()>=session.deadline',
                      '&sheng_system_sleeping', '&gIOHibernateState', '&sheng_sleep_stats[6]', '&sheng_sleep_stats[1]',
                      '&sheng_sleep_stats[7]', '!gHostPanic', '!gHost.poisoned', 'native_data_persist_state',
                      'native_data_persist_errors', 'session.seen!=3', '!unchanged()'):
            self.assertIn(guard, src)
        self.assertEqual(src.count('hostScsiDir('), 1)
        self.ordered(STORE, 'count <= size - (index - start)', 'within(rel, count, 0, 2)',
                     'SHOTA_BANK0 - SHOTA_FIRST, SHOTA_BANK_BLOCKS', 'SHOTA_BANK1 - SHOTA_FIRST, SHOTA_BANK_BLOCKS')
        self.ordered(STORE, 'case Command::Stage:', 'session.target > 1', 'session.sealed',
                     'rel != bankStart() + session.written', '!within(rel, count, bankStart(), SHOTA_BANK_BLOCKS)',
                     'case Command::Publish:', 'rel != session.alternate', 'count != 1', '!successor(rel,src)',
                     'session.checked != session.written', 'case Command::Sync:', 'cdb[0] = 0x35',
                     'cdb[0] = write ? 0x2a : 0x28', 'cdb[1] = write ? 0x08 : 0',
                     'hostSlotTryTake(', 'memcpy(slot.data, src, bytes)', 'hostScsiDir(slot, 0,',
                     '&gOutstanding', '&unsafeDma, 1u', 'return false', 'hostSlotGive(')
        self.ordered(STORE, 'shota_u64(r+16)==shota_u64(old+16)+1u', 'shota_u64(r+24)>=shota_u64(old+24)',
                     '!memcmp(old+32,r+32,112)')
        self.ordered(STORE, 'shota_store_write(unsigned relative', 'session.committed', 'session.checked != session.written',
                     '!unchanged()', 'transfer(Command::Publish, relative, 1', 'session.committed = true',
                     'shota_store_sync()', '!unchanged()')


class Refused(Exception):
    pass


def crc(data):
    return struct.pack('<I', zlib.crc32(data))


def record(count, high=10, change=None, *, good=NONE, pending=NONE):
    """Only the transport envelope. Signed ticket semantics belong to the journal suite."""
    body = bytearray(B-4)
    struct.pack_into('<8sIIQQ', body, 0, b'SHOTA1\r\n', 1, B, count, high)
    body[32:144] = BINDING
    body[144:148] = bytes((good, pending, NONE, 0))
    if change is not None:
        body[change] ^= 1
    return bytes(body) + crc(body)


def intact(raw):
    return (len(raw) == B and raw[:16] == struct.pack('<8sII', b'SHOTA1\r\n', 1, B)
            and raw[32:80] == IDENTITY and any(raw[16:24]) and crc(raw[:-4]) == raw[-4:])


def within(index, count, start, size):
    return 0 < count <= LIMIT and index >= start and index-start < size and count <= size-(index-start)


def readable(index, count):
    return within(index, count, 0, 2) or any(within(index, count, base, LENGTH) for base in BANK)


class Store:
    """Two real-size synthetic sectors. A bank is a sparse map of chunk tokens."""
    def __init__(self, active=1):
        self.active, self.alt = active, 1-active
        self.previous = 2 if active else 3
        self.disk = [record(1), record(2)] if active else [record(3), record(2)]
        self.snapshot = None
        self.bank, self.slot = None, None
        self.tokens = {}
        self.written = self.checked = self.seen = 0
        self.sealed = self.committed = self.failed = self.unsafe = False
        self.owner, self.awake, self.media_ok = 1, True, True
        self.shutdown = self.hibernate = self.quiescing = False
        self.started_at = self.sleep_epoch = (1, 1, 1)
        self.elapsed_ms = 0
        self.calls = []

    def require(self, condition):
        if (not condition or self.failed or not self.awake or not self.owner or not self.media_ok or self.unsafe
                or self.shutdown or self.hibernate or self.quiescing or self.elapsed_ms >= 180000
                or self.sleep_epoch != self.started_at):
            self.failed = True
            raise Refused

    def observe(self, slot):
        self.require(slot in (0, 1))
        if self.snapshot is None:
            self.snapshot = [None, None]
        self.require(self.snapshot[slot] in (None, self.disk[slot]))
        self.snapshot[slot] = self.disk[slot]
        self.seen |= 1 << slot

    def permit(self, bank, slot):
        self.require(self.slot is None and self.seen == 3 and slot in (0, 1) and bank in (0, 1, NONE)
                     and self.snapshot == self.disk and intact(self.disk[1-slot]))
        current, old = self.disk[1-slot], self.disk[slot]
        good, pending = current[144:146]
        self.require(bank == NONE or (good in (0, 1, NONE) and pending == NONE and bank == int(good == 0)))
        self.require(not intact(old) or int.from_bytes(old[16:24], 'little') < int.from_bytes(current[16:24], 'little'))
        self.slot, self.bank = slot, bank
        self.sealed = bank == NONE

    def stage(self, index, count, token):
        self.require(self.bank in (0, 1) and not self.sealed and not self.committed
                     and index == BANK[self.bank]+self.written and within(index, count, BANK[self.bank], LENGTH))
        self.calls.append(('stage', FIRST+index, count))
        self.tokens[index] = token
        self.written += count

    def sync(self, ok=True):
        self.require(self.slot is not None)
        self.calls.append(('sync',))
        self.require(ok)
        if self.written:
            self.sealed = True

    def read(self, index, count):
        self.require(readable(index, count))
        if (self.sealed and self.bank in (0, 1) and index == BANK[self.bank]+self.checked
                and count <= self.written-self.checked):
            self.checked += count
        return self.tokens.get(index)

    def publish(self, slot, raw, fault=None):
        self.require(slot in (0, 1) and slot == self.slot and self.sealed and self.checked == self.written
                     and not self.committed and self.snapshot == self.disk and intact(raw))
        peer = self.disk[1-slot]
        count, high = struct.unpack_from('<QQ', raw, 16)
        previous, floor = struct.unpack_from('<QQ', peer, 16)
        self.require(intact(peer) and count == previous+1 and (count-1) % 2 == slot and
                     high >= floor and peer[32:144] == raw[32:144])
        self.calls.append(('record', FIRST+slot, 1))
        if type(fault) is int:
            self.disk[slot] = raw[:fault] + self.disk[slot][fault:]
            self.require(False)
        self.disk[slot] = raw
        self.committed = True
        self.sync(ok=fault != 'post-sync')
        observed = list(self.disk)
        if fault == 'peer-read':
            observed[1-slot] = bytes(B)
        elif fault == 'lost-read':
            observed[slot] = self.snapshot[slot]
        self.require(observed[slot] == raw and observed[1-slot] == peer)

    def sleep_allowed(self):
        return not self.owner and not self.unsafe

    def close(self, thread=1):
        if thread == self.owner:
            self.owner = None


def allowed(bank=0, active=1, torn=False):
    store = Store(active)
    if bank == 1:
        store.disk[active] = record(store.previous, good=0)
    if torn:
        store.disk[store.alt] = bytes(B)
    store.observe(0)
    store.observe(1)
    store.permit(bank, store.alt)
    return store


def chunks(blocks):
    for at in range(0, blocks, LIMIT):
        n = min(blocks-at, LIMIT)
        yield at, n, struct.pack('<II', at, n)


def ready(*, installing=True, external=True, level=80, battery=2700, age=0, period=250, sample_age=0,
          gpu=40000, mem=37000, cpu=(40000, 42000, 43000), hot=False, pressure=0):
    return (20 <= level <= 100 and (not installing or (external and level >= 50))
            and 0 < battery < 4000 and 0 <= age <= (25000 if external else 80000)
            and 0 < period <= 1000 and 0 <= sample_age <= 1000000000 and not hot and not pressure
            and all(0 <= t < 80000 for t in (gpu, mem, *cpu)))


def verify_bank(store, bank, blocks, expected, fault=None):
    store.require(bank in (0, 1) and 0 < blocks <= LENGTH)
    actual = hashlib.sha512()
    for offset, n, _ in chunks(blocks):
        if offset % 256 == 0:
            store.require(ready(installing=False, hot=fault == ('hot-read', offset)))
        index = BANK[bank] + offset
        if fault == ('changed-bank', offset):
            store.tokens[index] += b'x'
        token = store.read(index, n)
        store.require(token is not None)
        actual.update(token)
    store.require(actual.digest() == expected)


def stream(store, blocks, fault=None):
    """Mirror read-only preflight, write and readback using compact tokens."""
    store.require(0 < blocks <= LENGTH)
    digest = hashlib.sha512()
    probe = hashlib.sha512()
    for offset, n, token in chunks(blocks):
        digest.update(token)
        probe.update(token + (b'x' if fault == ('corrupt-source', offset) else b''))
    store.require(probe.digest() == digest.digest())
    actual = hashlib.sha512()
    base = BANK[store.bank]
    for offset, n, token in chunks(blocks):
        if offset % 256 == 0:
            store.require(ready(hot=fault == ('hot-write', offset)))
        if fault == ('sleep', offset):
            store.awake = False
        if fault == ('dma', offset):
            store.unsafe = True
            store.require(False)
        if fault == ('changed-input', offset):
            token += b'x'
        actual.update(token)
        store.stage(base+offset, n, token)
    store.require(digest.digest() == actual.digest())
    store.sync(ok=fault != 'bank-sync')
    verify_bank(store, store.bank, blocks, digest.digest(), fault)
    store.require(ready(hot=fault == 'hot-commit'))
    store.publish(store.alt, record(store.previous+1, 11))


class Faults(unittest.TestCase):
    def test_independent_data_destination_guard(self):
        for good in (0, 1, NONE, 2, 255):
            for pending in (0, 1, NONE, 2):
                for bank in (0, 1):
                    s = Store()
                    s.disk[1] = record(2, good=good, pending=pending)
                    s.observe(0)
                    s.observe(1)
                    if pending == NONE and (good, bank) in ((0, 1), (1, 0), (NONE, 0)):
                        s.permit(bank, 0)
                    else:
                        with self.assertRaises(Refused):
                            s.permit(bank, 0)
                    self.assertFalse(s.calls)
        s = Store()
        s.observe(0)
        s.observe(1)
        with self.assertRaises(Refused):
            s.permit(NONE, 1)

    def test_preflight_rejects_bad_input_without_a_write(self):
        for offset in (0, 16, 256):
            s = allowed(1)
            with self.assertRaises(Refused):
                stream(s, 257, ('corrupt-source', offset))
            self.assertFalse(s.calls)
            self.assertFalse(s.tokens)

    def test_half_open_windows_and_overflow(self):
        windows = [(0, 2), (256, 49408), (49408, 98560)]
        for index in (-1, 0, 1, 2, 255, 256, 257, 49392, 49407, 49408, 98544, 98559, 98560, FIRST, UINT_MAX):
            for count in (-1, 0, 1, 2, 15, 16, 17, LENGTH, UINT_MAX):
                expected = 1 <= count <= 16 and any(a <= index and index+count <= b for a, b in windows)
                self.assertEqual(readable(index, count), expected, (index, count))

    def test_single_partial_and_full_banks(self):
        for bank in (0, 1):
            for count in (1, 15, 16, 17, LENGTH-1, LENGTH):
                s = allowed(bank, active=bank)
                stream(s, count)
                self.assertEqual(s.written, count)
                self.assertEqual(s.checked, count)
                self.assertEqual(s.calls[-3:], [('sync',), ('record', FIRST+s.alt, 1), ('sync',)])
                self.assertEqual(s.disk[s.active], s.snapshot[s.active])
                self.assertTrue(all(FIRST+BANK[bank] <= a and a+n <= FIRST+BANK[bank]+count
                                    for _, a, n in s.calls[:-3]))
                with self.assertRaises(Refused):
                    s.publish(s.alt, record(s.previous+1, 11))

    def test_authority_and_metadata_races(self):
        for bank, slot in ((2, 0), (UINT_MAX, 0), (0, 2), (0, -1)):
            s = Store()
            s.observe(0)
            s.observe(1)
            with self.assertRaises(Refused):
                s.permit(bank, slot)
        for seen in ((), (0,), (1,)):
            s = Store()
            for i in seen:
                s.observe(i)
            with self.assertRaises(Refused):
                s.permit(0, 0)
        for slot in (0, 1):
            s = Store()
            s.observe(0)
            s.observe(1)
            s.disk[slot] = bytes(B)
            with self.assertRaises(Refused):
                s.permit(0, 0)
            s = allowed(NONE)
            s.disk[slot] = bytes(B)
            with self.assertRaises(Refused):
                s.publish(s.alt, record(3))
            self.assertFalse(s.calls)

    def test_no_cross_bank_or_gap_or_out_of_order_write(self):
        for target in (0, 1, NONE):
            for index, count in ((0, 1), (2, 1), (255, 2), (BANK[0]+1, 1), (BANK[1]+1, 1),
                                 (BANK[0], 0), (BANK[0], 17), (UINT_MAX, UINT_MAX),
                                 (BANK[1]-1, 2), (BANK[1]+LENGTH-1, 2), (BANK[int(target == 0)], 1)):
                s = allowed(target)
                with self.assertRaises(Refused):
                    s.stage(index, count, b'x')
                self.assertFalse(s.calls)
        s = allowed()
        s.stage(BANK[0], 1, b'a')
        s.sync()
        with self.assertRaises(Refused):
            s.stage(BANK[0]+1, 1, b'b')

    def test_missing_flush_or_incomplete_readback(self):
        for synced, read in ((False, 0), (False, 2), (True, 0), (True, 1)):
            s = allowed()
            s.stage(BANK[0], 2, b'x')
            if synced:
                s.sync()
            if read:
                s.read(BANK[0], read)
            with self.assertRaises(Refused):
                s.publish(0, record(3, 11))
            self.assertEqual(s.disk, s.snapshot)

    def test_corruption_power_loss_and_shutdown_before_commit(self):
        for fault in ('bank-sync', 'hot-commit', ('hot-write', 256), ('hot-read', 256),
                      ('sleep', 16), ('changed-bank', 16), ('changed-input', 0), ('dma', 16)):
            s = allowed()
            with self.subTest(fault=fault), self.assertRaises(Refused):
                stream(s, 257, fault)
            self.assertEqual(s.disk, s.snapshot)
            self.assertFalse(s.sleep_allowed())
            s.close(2)
            self.assertFalse(s.sleep_allowed())
            s.close()
            self.assertEqual(s.sleep_allowed(), fault != ('dma', 16))
        for field, value in (('awake', False), ('media_ok', False), ('owner', None),
                             ('shutdown', True), ('quiescing', True), ('hibernate', True),
                             ('elapsed_ms', 180000), ('sleep_epoch', (2, 1, 1)),
                             ('sleep_epoch', (1, 2, 1)), ('sleep_epoch', (1, 1, 2))):
            s = allowed(NONE)
            setattr(s, field, value)
            with self.subTest(field=field, value=value), self.assertRaises(Refused):
                s.publish(0, record(3))
            self.assertEqual(s.disk, s.snapshot)

    def test_power_and_temperature_boundaries(self):
        self.assertTrue(ready(installing=False, external=False, level=20, age=80000))
        self.assertFalse(ready(installing=False, external=False, level=19))
        self.assertFalse(ready(installing=False, external=False, age=80001))
        self.assertTrue(ready(level=50, battery=3999, age=25000, period=1000, sample_age=1000000000,
                              gpu=79999, mem=79999, cpu=(0, 0, 79999)))
        for args in (dict(external=False), dict(level=49), dict(level=101), dict(battery=4000),
                     dict(battery=0), dict(age=25001), dict(period=1001), dict(sample_age=1000000001),
                     dict(gpu=80000), dict(mem=80000), dict(cpu=(1, 80000, 1)), dict(gpu=-1),
                     dict(pressure=1), dict(hot=True)):
            self.assertFalse(ready(**args), args)

    def test_fallback_is_verified_before_record_only_permission(self):
        for fault in (None, ('changed-bank', 16), ('hot-read', 0)):
            s = Store()
            s.observe(0)
            s.observe(1)
            expected = hashlib.sha512()
            for at, _, token in chunks(17):
                s.tokens[BANK[1]+at] = token
                expected.update(token)
            if fault:
                with self.assertRaises(Refused):
                    verify_bank(s, 1, 17, expected.digest(), fault)
                self.assertEqual(s.disk, s.snapshot)
                self.assertFalse(s.calls)
            else:
                verify_bank(s, 1, 17, expected.digest())
                s.permit(NONE, s.alt)
                s.publish(s.alt, record(3))
                self.assertEqual(s.calls, [('record', FIRST, 1), ('sync',)])

    def test_no_reset_or_rebinding_even_with_recomputed_crc(self):
        for raw in (bytes(B), b'\xff'*B, record(0), record(1), record(4), record(5), record(3, 9),
                    record(3)[:-1]+bytes([record(3)[-1]^1]),
                    *(record(3, change=i) for i in (0, 8, 12, 32, 79, 80, 111, 112, 143))):
            s = allowed(NONE)
            with self.assertRaises(Refused):
                s.publish(0, raw)
            self.assertEqual(s.disk, s.snapshot)
            self.assertFalse(s.calls)
        s = allowed(NONE)
        with self.assertRaises(Refused):
            s.publish(1, record(3))
        self.assertEqual(s.disk, s.snapshot)

    def test_torn_destination_can_be_replaced_and_peer_is_preserved(self):
        for active in (0, 1):
            s = allowed(NONE, active, torn=True)
            s.publish(s.alt, record(s.previous+1))
            self.assertTrue(all(map(intact, s.disk)))
            self.assertEqual(s.disk[active], s.snapshot[active])
            s = Store(active)
            s.disk = [bytes(B), bytes(B)]
            s.observe(0)
            s.observe(1)
            with self.assertRaises(Refused):
                s.permit(NONE, s.alt)

    def test_every_record_prefix_can_lose_power(self):
        for active in (0, 1):
            for cut in range(B+1):
                s = allowed(NONE, active)
                new = record(s.previous+1, 11)
                with self.assertRaises(Refused):
                    s.publish(s.alt, new, cut)
                self.assertEqual(s.disk[active], s.snapshot[active])
                self.assertTrue(intact(s.disk[active]))
                page = s.disk[s.alt]
                self.assertTrue(page in (new, s.snapshot[s.alt]) or not intact(page))
                self.assertEqual(s.calls, [('record', FIRST+s.alt, 1)])

    def test_ambiguous_commit_is_never_retried(self):
        for fault in ('post-sync', 'lost-read', 'peer-read'):
            s = allowed(NONE)
            with self.assertRaises(Refused):
                s.publish(0, record(3), fault)
            self.assertEqual(s.disk, [record(3), record(2)])
            with self.assertRaises(Refused):
                s.publish(0, record(3))
            self.assertEqual(s.calls.count(('record', FIRST, 1)), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
