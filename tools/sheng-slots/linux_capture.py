"""Read-only evidence collection on sheng Linux. No user-selected disk paths."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from sheng_gpt import BOOT_BYTES, FRONT, SECTOR, TAIL, inspect, need

SYS = Path('/sys')
PROC = Path('/proc')
DEV = Path('/dev')
QBOOTCTL = Path('/usr/bin/qbootctl')
TARGETS = {'boot_a', 'boot_b', 'userdata'}


def device_tag(serial):
    need(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', serial) and
         serial.lower() not in ('unknown', 'none', '0123456789abcdef') and serial.strip('0'),
         'Missing or unusable board serial')
    return hashlib.sha256(b'sheng\0' + serial.lower().encode('ascii')).hexdigest()


@dataclass(frozen=True)
class Node:
    disk: Path
    dev: str
    lun: int
    blocks: int
    number: int
    first: int
    size: int


def boot_serials(proc):
    # Only a missing field permits fallback. Never take identity from a
    # command-line argument of this tool or copy it out of the backup.
    found = []
    for source in ('cmdline', 'bootconfig'):
        try:
            data = (proc/source).read_text(encoding='ascii')
        except FileNotFoundError:
            continue
        fields = data.split() if source == 'cmdline' else data.splitlines()
        values = []
        for raw in fields:
            row = raw.strip()
            if not re.match(r'^androidboot\.serialno\b',row):
                continue
            match = re.fullmatch(r'androidboot\.serialno\s*=\s*(?:"([^"]+)"|([^"\s]+))',row)
            need(match, 'Malformed firmware device identity')
            values.append(device_tag(match[1] or match[2]))
        need(len(values)<=1, 'Ambiguous firmware device identity')
        found.extend(values)
    return found


def identify():
    root = SYS / 'firmware/devicetree/base'
    compat = (root / 'compatible').read_bytes().split(b'\0')
    need(compat[:2] == [b'xiaomi,sheng', b'qcom,sm8550'], 'Expected sheng SM8550 device tree')
    candidates = boot_serials(PROC)
    try:
        serial = (root / 'serial-number').read_bytes().rstrip(b'\0').decode('ascii')
    except FileNotFoundError:
        pass
    else:
        candidates.append(device_tag(serial))
    need(len(set(candidates))==1, 'Missing or conflicting firmware device identity')
    return candidates[0]


def check_node(info, expected):
    need(stat.S_ISBLK(info.st_mode) and f'{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}' == expected,
         'Block node and sysfs device numbers disagree')


def host_lun(host):
    match = re.fullmatch(r'\d+:\d+:\d+:([0-5])', host.name)
    need('1d84000.ufshc' in host.parts and match, 'Unverified UFS controller or LUN')
    return int(match[1])


def discover():
    """Find labels globally before following udev links. Linux counts start and size in 512-byte units."""
    found = {}
    for marker in (SYS / 'class/block').glob('*/partition'):
        part = marker.parent.resolve(strict=True)
        fields = dict(row.partition('=')[::2] for row in (part / 'uevent').read_text().splitlines())
        label = fields.get('PARTNAME')
        if label not in TARGETS:
            continue
        need(label not in found, 'Multiple devices advertise a required partition name')
        disk = part.parent
        lun = host_lun(disk.parent.parent)
        need(disk.parent.name == 'block' and int((disk / 'queue/logical_block_size').read_text()) == SECTOR,
             'Unverified block path or sector size')
        link = DEV / 'disk/by-partlabel' / label
        need(link.resolve(strict=True) == DEV / part.name, 'Incorrect by-partlabel mapping')
        check_node(link.stat(), (part / 'dev').read_text().strip())
        size, start, total = (int(p.read_text()) * 512 for p in (part / 'size', part / 'start', disk / 'size'))
        need(all(x > 0 and x % SECTOR == 0 for x in (size, start, total)) and start + size <= total,
             'Invalid Linux partition geometry')
        found[label] = Node(DEV / disk.name, (disk / 'dev').read_text().strip(), lun, total // SECTOR,
                            int((part / 'partition').read_text()), start // SECTOR, size)
    need(found.keys() == TARGETS, 'Missing sheng by-partlabel nodes')
    check_layout(found)
    return found


def check_layout(nodes):
    a, b, data = (nodes[key] for key in ('boot_a', 'boot_b', 'userdata'))
    need(data.lun == 0 and (data.first, data.first + data.size // SECTOR - 1) == (3094592, 64007162),
         'Expected the unmodified 256 GB sheng userdata layout')
    need((a.disk, a.dev, a.lun, a.blocks) == (b.disk, b.dev, b.lun, b.blocks)
         and a.disk != data.disk and a.dev != data.dev and 1 <= a.lun <= 5
         and a.size == b.size == BOOT_BYTES and a.number != b.number, 'Unverified boot LUN or slot pair')


def read_windows(read, blocks):
    """Read only fixed, bounded metadata windows, including the protective MBR."""
    need(type(blocks) is int and FRONT + TAIL < blocks <= 0xffffffff, 'Invalid UFS capacity')
    return read(0, FRONT * SECTOR) + read((blocks - TAIL) * SECTOR, TAIL * SECTOR)


def fingerprint(read, part, image_bytes):
    """Digest the entire partition and, separately, the packaged image prefix."""
    need(0 < image_bytes <= part.size, 'Image length exceeds the boot partition')
    full, prefix = hashlib.sha256(), hashlib.sha256()
    for pos in range(0, part.size, 1024**2):
        size = min(1024**2, part.size - pos)
        data = read(part.first * SECTOR + pos, size)
        need(len(data) == size, 'Short boot partition read')
        full.update(data)
        if pos < image_bytes:
            prefix.update(data[:image_bytes - pos])
    return full.hexdigest(), prefix.hexdigest()


def qbootctl(pair, active):
    # qbootctl -m may update many partitions on several LUNs. Only query the implementation.
    binary = QBOOTCTL.resolve(strict=True)
    info = binary.stat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022, 'Untrusted qbootctl')
    queries = [(['-c'], f'Current slot: _{active}')]
    for slot, part in pair.items():
        success, unusable, _ = part.fields()
        queries.extend([(['-n', slot], f'SLOT _{slot}: is {"" if success else "not "}marked successful'),
                        (['-b', slot], f'SLOT _{slot}: is {"not " if unusable else ""}marked bootable')])
    for args, answer in queries:
        result = subprocess.run([str(binary), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                                env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'})
        # Some versions report false even after an I/O failure. Only allow the
        # known fallback from a missing Android kernel argument to the active GPT.
        fallback = [b"Couldn't find cmdline arg: 'slot_suffix'",
                    b'get_current_or_active_slot: Unable to read boot slot property']
        need(result.returncode == 0 and result.stdout.strip() == answer.encode()
             and result.stderr.splitlines() in ([], fallback), 'qbootctl and GPT disagree or a query failed')


def capture(image_bytes):
    need(sys.platform == 'linux', 'Capture requires sheng Linux')
    identity = identify()
    nodes = discover()
    disk = nodes['boot_a']
    with os.fdopen(os.open(disk.disk, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), 'rb', buffering=0) as source:
        check_node(os.fstat(source.fileno()), disk.dev)

        def read(offset, length):
            return os.pread(source.fileno(), length, offset)

        window = read_windows(read, disk.blocks)
        pair = inspect(window, disk.blocks)
        active = [slot for slot, part in pair.items() if part.flags & 4]
        need(len(active) == 1, 'Ambiguous active slot')
        active = active[0]
        for slot, part in pair.items():
            node = nodes['boot_' + slot]
            need((node.number, node.first, node.size) == (part.number, part.first, part.size),
                 'Linux kernel and GPT disagree on a boot partition')
        qbootctl(pair, active)
        hashes = {s: fingerprint(read, part, image_bytes) for s, part in pair.items()}
        need(identify() == identity and discover() == nodes and read_windows(read, disk.blocks) == window,
             'Disk, partitions or slot flags changed during collection')
    metadata = dict(device_tag=identity, blocks=disk.blocks, lun=disk.lun, slot=active, image_bytes=image_bytes,
                    image_sha256=hashes[active][1], boot_a_sha256=hashes['a'][0], boot_b_sha256=hashes['b'][0])
    return metadata, window
