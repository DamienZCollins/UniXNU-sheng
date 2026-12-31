# SPDX-License-Identifier: BSD-2-Clause-Patent
"""One constrained A/B metadata transaction on a positively identified sheng boot LUN.

There is no user-selected disk, offset, payload, new flag byte or slot switch.
Tests provide an in-memory disk to the same transaction function.
"""
from contextlib import contextmanager
import mmap
import os
import platform
from pathlib import Path
import signal
import struct
import subprocess
import sys

import linux_capture as linux
from sheng_gpt import (FRONT, SECTOR, TAIL, WINDOW_BYTES, SUCCESS, copy_at,
                       inspect, need, recover, stages)


class Interrupted(RuntimeError):
    """A confirmed result is unavailable. Preserve the current recovery session."""


def require_linux():
    need(sys.platform == 'linux' and platform.machine() == 'aarch64' and os.geteuid() == 0,
         'Requires root on a trusted arm64 sheng Linux recovery system')
    check_markers()


def check_markers():
    # Some sheng distributions acknowledge their own Linux boot on startup.
    # Never compete with a known writer or disable the distribution's policy.
    if not Path('/run/systemd/system').is_dir():
        return
    for job in ('qbootctl.service','sheng-boot-slot.service','mark-boot-successful.service'):
        result = subprocess.run(['/usr/bin/systemctl','show','--no-pager',
                                 '--property=LoadState,ActiveState,UnitFileState',job],
                                stdin=subprocess.DEVNULL, capture_output=True,timeout=5,
                                env={'LC_ALL':'C','PATH':'/usr/bin:/bin'})
        rows = result.stdout.decode('ascii').splitlines()
        status = dict(row.partition('=')[::2] for row in rows)
        need(result.returncode==0 and len(status)==len(rows) and
             status.get('ActiveState')=='inactive' and
             (status.get('LoadState') in ('not-found','masked') or
              (status.get('LoadState')=='loaded' and status.get('UnitFileState')=='disabled')),
             'Automatic boot acknowledgement is active or its state is unknown')


def binding(meta, original):
    need(linux.identify() == meta['device_tag'], 'Different Linux device')
    nodes = linux.discover()
    linux.check_layout(nodes)
    disk = nodes['boot_a']
    need((disk.lun, disk.blocks) == (meta['lun'], meta['blocks']), 'Boot LUN changed')
    pair = inspect(original, disk.blocks)
    for slot, part in pair.items():
        node = nodes['boot_' + slot]
        need((node.number, node.first, node.size) == (part.number, part.first, part.size),
             'Partition map and Linux disagree')
    return nodes


def validate_contents(read, meta, original):
    """Recompute both whole partition hashes on the open descriptor."""
    for slot, part in inspect(original, meta['blocks']).items():
        full, prefix = linux.fingerprint(read, part, meta['image_bytes'])
        need(full == meta['boot_' + slot + '_sha256'], 'Boot partition changed')
        if slot == meta['slot']:
            need(prefix == meta['image_sha256'], 'Active boot prefix changed')


def address(index, blocks):
    # The PMBR, usable blocks and all other LUNs are outside the writer.
    need(type(index) is int and 1 <= index < FRONT + TAIL, 'Not a permitted metadata sector')
    return (index if index < FRONT else blocks - TAIL + index - FRONT) * SECTOR


def one_change(before, after):
    need(len(before) == len(after) == WINDOW_BYTES, 'Incorrect table window')
    changed = [i for i in range(FRONT + TAIL)
               if before[i*SECTOR:(i+1)*SECTOR] != after[i*SECTOR:(i+1)*SECTOR]]
    need(len(changed) == 1, 'Not a single-sector change')
    return changed[0]


def sector(window, index):
    return window[index * SECTOR:(index + 1) * SECTOR]


def transaction_plan(original, blocks, active):
    """Independently constrain the model output before any writable open."""
    changes = stages(original, blocks, active)
    if not changes:
        return []
    part = inspect(original, blocks)[active]
    index, byte = divmod(part.offset, SECTOR)
    allowed = (FRONT + index, FRONT + TAIL - 1, 2 + index, 1)
    need(len(changes) == 4, 'Invalid number of metadata updates')
    previous = original
    for step, window in enumerate(changes):
        i = one_change(previous, window)
        need(i == allowed[step], 'Unexpected sector in success transaction')
        left, right = sector(previous, i), sector(window, i)
        if step % 2 == 0:
            need(left[byte] == part.flags and right[byte] == (part.flags | SUCCESS) and
                 left[:byte] == right[:byte] and left[byte+1:] == right[byte+1:],
                 'Only the matched boot success bit may change')
        else:
            need((left[:16],left[20:88],left[92:]) == (right[:16],right[20:88],right[92:]),
                 'Only the header and entry CRC fields may change')
            copy_at(window, blocks, step == 1)
        # The opposite copy is never modified until the first has been verified.
        copy_at(window, blocks, step >= 2)
        previous = window
    inspect(changes[-1],blocks)
    return changes


def reversal(original, changes, observed, blocks, active):
    """Reverse only a recognized incomplete attempt. Never revoke confirmed success."""
    need(changes and observed != changes[-1], 'Cannot revoke an existing success mark')
    recover(original, observed, blocks, active)
    previous = original
    if observed == previous:
        return []
    for i, following in enumerate(changes):
        index = one_change(previous, following)
        if (observed[:index*SECTOR] == previous[:index*SECTOR] and
                observed[(index+1)*SECTOR:] == previous[(index+1)*SECTOR:]):
            # Only the one sector in progress can differ. The other copy
            # must be fully readable. Reverse the prior committed steps.
            copy_at(observed, blocks, i >= 2)
            return list(reversed([original] + changes[:i]))
        previous = following
    raise ValueError('No matching interruption')


def execute(disk, original, blocks, active, *, undo=False):
    """Perform bounded changes. Every write is guarded and read back directly."""
    changes = transaction_plan(original, blocks, active)
    observed = disk.windows()
    if undo:
        plan = reversal(original, changes, observed, blocks, active)
    else:
        if not changes:
            need(observed == original, 'Already-marked table changed')
            return original
        if observed == changes[-1]:
            return observed
        need(observed == original, 'Live GPT changed. Refuse stale evidence.')
        plan = changes
    touched = False
    try:
        for following in plan:
            i = one_change(observed, following)
            # The only valid copy might be the one we are about to touch.
            # In that case never proceed, even if metadata looks familiar.
            copy_at(observed, blocks, i < FRONT)
            disk.check()
            need(disk.windows() == observed, 'Metadata changed during the transaction')
            touched = True
            disk.write_sector(i, sector(following, i))
            disk.sync()
            need(disk.windows() == following, 'Direct metadata readback differs')
            observed = following
        inspect(observed, blocks)
        need(observed == (original if undo else changes[-1]), 'Unexpected final metadata')
        return observed
    except (OSError, ValueError, KeyboardInterrupt) as error:
        if touched:
            raise Interrupted('Stop. Keep the recovery session and original backup. Check the tables before restarting.') from error
        raise


class Device:
    """Opened only by exclusive(). Linux direct I/O uses a page-aligned buffer."""
    def __init__(self, fd, disk):
        self.fd = fd
        self.disk = disk

    def check(self):
        import fcntl
        linux.check_node(os.fstat(self.fd), self.disk.dev)
        def ioctl(code, fmt):
            return struct.unpack(fmt, fcntl.ioctl(self.fd, code, bytes(struct.calcsize(fmt))))[0]
        # Linux arm64 BLKSSZGET, BLKGETSIZE64 and BLKROGET.
        need(ioctl(0x1268, '=I') == SECTOR and ioctl(0x80081272, '=Q') == self.disk.blocks * SECTOR
             and ioctl(0x125e, '=I') == 0, 'Unexpected sector size, capacity or read-only state')

    def read(self, offset, length):
        need(0 <= offset and offset % SECTOR == 0 and 0 < length <= 1024**2 and
             length % SECTOR == 0 and offset + length <= self.disk.blocks * SECTOR, 'Unaligned read')
        with mmap.mmap(-1,length) as buf:
            need(os.preadv(self.fd,[buf],offset) == length, 'Short direct read')
            return buf[:]

    def windows(self):
        return linux.read_windows(self.read, self.disk.blocks)

    def write_sector(self, index, data):
        need(len(data) == SECTOR, 'Expected one logical sector')
        offset = address(index, self.disk.blocks)
        with mmap.mmap(-1,SECTOR) as buf:
            buf[:] = data
            need(os.pwrite(self.fd,buf,offset) == SECTOR, 'Short metadata write')

    def sync(self):
        os.fsync(self.fd)


@contextmanager
def exclusive(meta, original):
    import fcntl
    require_linux()
    nodes = binding(meta,original)
    node = nodes['boot_a']
    # O_EXCL rejects a mounted or claimed block device. flock excludes a
    # competing instance. The recovery system must have no automatic marker.
    flags = os.O_RDWR | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_DIRECT | os.O_SYNC
    fd = os.open(node.disk,flags)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        disk = Device(fd,node)
        disk.check()
        validate_contents(disk.read,meta,original)
        need(binding(meta,original) == nodes, 'Device changed while checking boot files')
        check_markers()
        old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT,signal.SIGTERM,signal.SIGHUP})
        try:
            yield disk
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK,old)
    finally:
        os.close(fd)
