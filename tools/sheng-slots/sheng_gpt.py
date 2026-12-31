"""Strict sheng boot-LUN GPT decoder and reversible, memory-only success-bit model.

The byte string here is the concatenation of two metadata windows. It is
never a raw image and never contains boot payloads. No device I/O lives here.
"""
from dataclasses import dataclass
import struct
import zlib

SECTOR = 4096
BOOT_BYTES = 192 * 1024**2
HEADER = struct.Struct('<8sIIIIQQQQ16sQIII')
ENTRY = struct.Struct('<16s16sQQQ72s')
COUNT = 128
ARRAY_BYTES = COUNT * ENTRY.size
ARRAY_BLOCKS = ARRAY_BYTES // SECTOR
FRONT = 2 + ARRAY_BLOCKS  # PMBR, header, entries
TAIL = ARRAY_BLOCKS + 1   # alternate entries, header
WINDOW_BYTES = (FRONT + TAIL) * SECTOR
SUCCESS = 0x40  # bit 54 of the 64-bit GPT attributes, byte 6
SLOT_BYTE = 48 + 6


def need(ok, message):
    if not ok:
        raise ValueError(message)


def header_crc(header):
    return zlib.crc32(header[:16] + bytes(4) + header[20:HEADER.size])


@dataclass(frozen=True)
class Partition:
    number: int
    first: int
    last: int
    flags: int

    @property
    def size(self):
        return (self.last - self.first + 1) * SECTOR

    @property
    def offset(self):
        return (self.number - 1) * ENTRY.size + SLOT_BYTE

    def fields(self):
        return (bool(self.flags & SUCCESS), bool(self.flags & 0x80), (self.flags >> 3) & 7)


def partitions(entries, first, last):
    result, guids = {}, set()
    for index, (kind, guid, start, end, attrs, raw) in enumerate(ENTRY.iter_unpack(entries), 1):
        if kind == bytes(16):
            continue
        need(guid != bytes(16) and guid not in guids, 'Null or duplicate partition GUID')
        guids.add(guid)
        need(first <= start <= end <= last, 'Partition outside the usable LBA range')
        name, _, tail = raw.decode('utf-16-le').partition('\0')
        need(name and not tail.strip('\0') and name.isascii() and name.isprintable()
             and name == name.strip() and name.lower() not in result, 'Ambiguous GPT partition name')
        need(name.lower() not in ('boot_a', 'boot_b') or name == name.lower(), 'Noncanonical boot label')
        result[name.lower()] = Partition(index, start, end, (attrs >> 48) & 255)
    ordered = sorted(result.values(), key=lambda item: item.first)
    need(all(left.last < right.first for left, right in zip(ordered, ordered[1:])), 'Partitions overlap')
    return result


def copy_at(window, blocks, backup):
    """Validate the located copy independently. Never follow a header's unchecked pointers."""
    name = 'backup' if backup else 'primary'
    actual = blocks - 1 if backup else 1
    hdr = window[-SECTOR:] if backup else window[SECTOR:2 * SECTOR]
    fields = HEADER.unpack_from(hdr)
    sig, rev, size, crc, reserved, here, other, first, last, guid, table, count, width, checksum = fields
    need((sig, rev, size, reserved) == (b'EFI PART', 0x10000, HEADER.size, 0) and guid != bytes(16),
         f'Unsupported {name} GPT header')
    need(header_crc(hdr) == crc, f'Bad {name} header CRC')
    need(here == actual and other == (1 if backup else blocks - 1), f'Wrong {name} header locations')
    need(table == (blocks - TAIL if backup else 2) and width == ENTRY.size and
         count in (32,64,96,COUNT),
         f'Unsupported {name} entry geometry')
    need(FRONT <= first <= last < blocks - TAIL, f'Unsafe {name} usable LBAs')
    start = (FRONT if backup else 2) * SECTOR
    # Qualcomm ptool can round the declared array to whole logical sectors
    # while preserving a fixed four-sector reservation. Never checksum or
    # rewrite sector padding that lies outside the declared array.
    entries = window[start:start + count * ENTRY.size]
    need(zlib.crc32(entries) == checksum, f'Bad {name} entry CRC')
    return first, last, guid, entries


def inspect(window, blocks):
    """Check both copies and return exactly the two sheng boot partitions."""
    need(type(blocks) is int and FRONT + TAIL < blocks <= 0xffffffff and len(window) == WINDOW_BYTES,
         'Unsupported disk length or incomplete metadata')
    need(window[510:512] == b'\x55\xaa' and window[450] == 0xee
         and struct.unpack_from('<I', window, 454)[0] == 1
         and struct.unpack_from('<I', window, 458)[0] in (blocks - 1, 0xffffffff)
         and window[462:510] == bytes(48), 'Missing or inconsistent protective MBR')
    primary = copy_at(window, blocks, False)
    need(primary == copy_at(window, blocks, True), 'Primary and backup GPT disagree')
    first, last, _, entries = primary
    labels = partitions(entries, first, last)
    need('userdata' not in labels, 'Refusing the userdata LUN')
    need(all(f'{name}_{slot}' in labels for slot in 'ab' for name in ('boot', 'vendor_boot', 'init_boot', 'dtbo')),
         'Missing a member of the sheng boot partition set')
    pair = {slot: labels[f'boot_{slot}'] for slot in 'ab'}
    need(all(part.size == BOOT_BYTES for part in pair.values()), 'Unexpected sheng boot capacity')
    return pair


def match(window, blocks, values):
    pair = inspect(window, blocks)
    active = values['current-slot']
    for slot, part in pair.items():
        need(bool(part.flags & 4) == (slot == active), 'GPT active bits disagree with fastboot')
        expected = (values['slot-successful:' + slot] == 'yes', values['slot-unbootable:' + slot] == 'yes',
                    values['slot-retry-count:' + slot])
        need(part.fields() == expected, 'GPT flags disagree with fastboot on slot ' + slot)
    need(pair[active].flags & 3, 'Active slot has zero priority')
    return pair


def stages(window, blocks, active):
    """Return the four successive metadata states for the selected slot, or an empty list."""
    pair = inspect(window, blocks)
    need(active in pair and all(bool(p.flags & 4) == (s == active) for s, p in pair.items()),
         'Need exactly one matching active slot')
    part = pair[active]
    success, unusable, retries = part.fields()
    need(not unusable and (part.flags & 3), 'Active slot is unavailable or has zero priority')
    if success:
        return []
    need(retries > 0, 'Exhausted slot requires independent recovery')
    changes = []
    work = bytearray(window)
    for backup in (True, False):
        start = (FRONT if backup else 2) * SECTOR
        hdr = len(work) - SECTOR if backup else SECTOR
        work[start + part.offset] |= SUCCESS
        changes.append(bytes(work))
        declared = struct.unpack_from('<I',work,hdr+80)[0] * ENTRY.size
        crc = zlib.crc32(work[start:start + declared])
        struct.pack_into('<I', work, hdr + 88, crc)
        struct.pack_into('<I', work, hdr + 16, header_crc(work[hdr:hdr + SECTOR]))
        copy_at(work, blocks, backup)
        changes.append(bytes(work))
    after = inspect(work, blocks)
    need(after[active].flags == part.flags | SUCCESS, 'Unexpected model result')
    return changes


def recover(original, observed, blocks, active):
    """Admit exact checkpoints or a torn sector of this model only. Never repair arbitrary GPTs."""
    need(len(observed) == WINDOW_BYTES, 'Truncated interrupted image')
    previous = original
    for following in stages(original, blocks, active):
        if observed == previous or observed == following:
            return original
        # A forward tear leaves a prefix of the following sector. An
        # interrupted reversal replaces a prefix with the old bytes again.
        # Even after further interruptions exactly one contiguous interval
        # can still have the following sector's contents. All other bytes
        # (including both partitions' unmodified attributes) must agree.
        first = next((i for i in range(WINDOW_BYTES) if observed[i] != previous[i]), None)
        last = next((i for i in reversed(range(WINDOW_BYTES)) if observed[i] != previous[i]), None)
        if (first is not None and last is not None and first // SECTOR == last // SECTOR and
                observed[first:last + 1] == following[first:last + 1]):
            return original
        previous = following
    need(observed == original, 'Not a reachable transaction state for this backup')
    return original
