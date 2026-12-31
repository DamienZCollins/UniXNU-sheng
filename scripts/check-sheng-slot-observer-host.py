#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Test the sheng sysctl and C GPT observer against synthetic UFS devices."""
from pathlib import Path
import os
import runpy
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'package'
FIXTURE = runpy.run_path(str(Path(__file__).with_name('check-sheng-slots.py')))
image, flip, gpt = (FIXTURE[k] for k in ('image', 'flip', 'gpt'))
BLOCKS, B = FIXTURE['BLOCKS'], FIXTURE['B']


def other_disk(header, entries, backup):
    """A valid large regular LUN that contains no Android boot pair."""
    entries[:] = bytes(len(entries))
    struct.pack_into('<16s16sQQQ72s', entries, 0, b'kind', b'other', 6, 64, 0, 'other'.encode('utf-16-le'))


def record(window, blocks=BLOCKS, *, unrelated=False):
    """The Python decoder and fastboot consistency rules form the oracle."""
    assert len(window) == 11 * B
    try:
        pair = gpt.inspect(window, blocks)
    except ValueError:
        pair = None
    status, expected = 0, bytes(128)
    if unrelated:
        assert pair is None
        status = 2
    elif pair:
        active = [s for s, p in pair.items() if p.flags & 4]
        conflict = any(p.fields()[:2] == (True, True) for p in pair.values())
        if len(active) == 1 and pair[active[0]].flags & 3 and not conflict:
            text = 'slots-v1 active=' + active[0]
            for s in 'ab':
                ok, bad, retries = pair[s].fields()
                text += (f' {s}_priority={pair[s].flags & 3} {s}_retries={retries}'
                         f' {s}_successful={int(ok)} {s}_unbootable={int(bad)}')
            expected = text.encode('ascii') + b'\0'
            assert len(expected) == 128
            status = 1
    return struct.pack('>BI', status, blocks) + expected + window


def cases():
    sample = image()
    yield record(sample)
    for a in range(8):
        for b in range(8):
            yield record(image((0x07 | a << 3, 0x42 | b << 3)))
            yield record(image((0x81 | a << 3, 0x06 | b << 3)))
    for flags in [(0x47, 1), (0x87, 0x80), (7, 0), (0xc7, 0), (7, 0xc3),
                  (0x17, 7), (0x14, 1), (2, 3), (1, 4)]:
        yield record(image(flags))
    for count in (32, 64, 96, 128):
        for length in (BLOCKS - 1, 0xffffffff):
            window = bytearray(image(count=count))
            struct.pack_into('<I', window, 458, length)
            # Unused sectors can differ and may contain stale names.
            for start, byte in ((2, 0x34), (6, 0xab)):
                window[start * B + count * 128:(start + 4) * B] = bytes([byte]) * ((128 - count) * 128)
            yield record(window)
            for start in (2, 6):
                yield record(flip(window, start * B + count * 128 - 1))
    yield record(image(count=32)[:6 * B] + image(count=64)[6 * B:])
    for offset in (450, 454, 458, 462, 509, 510, 511, B, B + 16, B + 88, 2 * B + 80,
                   6 * B + 100, 10 * B, 10 * B + 16, 10 * B + 88):
        yield record(flip(sample, offset))
    yield record(sample, BLOCKS + 1)
    maximum = 0xffffffff

    def maximal(h, _, backup):
        struct.pack_into('<QQ', h, 24, *((maximum - 1, 1) if backup else (1, maximum - 1)))
        struct.pack_into('<Q', h, 48, maximum - 6)
        if backup:
            struct.pack_into('<Q', h, 72, maximum - 5)

    window = bytearray(image(alter=maximal))
    struct.pack_into('<I', window, 458, maximum - 1)
    yield record(window, maximum)
    for offset, value in ((8, 0), (12, 93), (20, 1), (24, 3), (28, 1), (32, 3),
                          (36, 1), (40, 5), (40, BLOCKS), (48, BLOCKS - 5), (52, 1),
                          (56, 0), (72, 0), (76, 1), (80, 0), (80, 31), (80, 33),
                          (80, 127), (80, 160), (80, 0xffffffff), (84, 256)):
        for copy in (True, False):
            def field(h, _, backup):
                if copy == backup:
                    struct.pack_into('<I', h, offset, value)

            yield record(image(alter=field))
    yield record(image(alter=lambda h, e, b: h.__setitem__(slice(56, 72), bytes(16))))
    yield record(image(alter=lambda h, e, b: struct.pack_into('<I', e, 48, int(b))))
    for offset, value in ((32, 5), (32, BLOCKS), (40, 257), (128 * 2 + 32, 256),
                          (128 * 2 + 40, BLOCKS), (128 * 2 + 40, 0xffffffffffffffff)):
        yield record(image(alter=lambda h, e, b: struct.pack_into('<Q', e, offset, value)))
    for guid in (bytes(16), b'\x02' * 16):
        yield record(image(alter=lambda h, e, b: struct.pack_into('<16s', e, 16, guid)))
    for index, name in ((0, 'BOOT_A'), (65, 'boot_B'), (2, 'boot_b'), (3, 'init_BOOT_A'),
                        (2, 'userdata'), (4, 'DTBO_A'), (2, 'else'), (2, ''), (2, ' init_boot_a'),
                        (2, 'init_boot_a '), (2, 'init_boot_a\0x'), (2, 'init_boot_\u0161')):
        yield record(image(alter=lambda h, e, b: struct.pack_into(
            '<72s', e, index * 128 + 56, name.encode('utf-16-le'))))

    for last in ('aux_' + '0' * 32, 'AUX_' + str(126).zfill(32), 'UsErDaTa', 'boot_b', 'boot_a '):
        def populate(h, entries, backup):
            # Exercise the 36-code-unit limit and the final GPT entry.
            for i in range(8, 128):
                if i == 65:
                    continue
                name = last if i == 127 else f'aux_{i:032d}'
                struct.pack_into('<16s16sQQQ72s', entries, i * 128, b'kind', bytes([i + 1]) * 16,
                                 110000 + i, 110000 + i, 0, name.encode('utf-16-le'))

        yield record(image(alter=populate))
    yield record(image(alter=other_disk), unrelated=True)
    for change in gpt.stages(sample, BLOCKS, 'a'):
        yield record(change)


def mocks(tmp):
    export = (PACKAGE / 'BootDiagExport.c').read_text()
    start = export.index('#include "ShengSlotObserver.h"')
    end = export.index('\n#endif', start)
    handler = export[start:end]
    assert 'unixnu_boot_slots, "A", d_boot_slots' in handler and 'CTLFLAG_ANYBODY' not in handler
    (tmp / 'slot_sysctl.inc').write_text(handler)
    headers = {
        'sys/systm.h': '#include <stdio.h>\n',
        'sys/reboot.h': 'int get_system_inshutdown(void); int get_system_inuserspacereboot(void);\n',
        'IOKit/IOLib.h': 'void *IOMallocData(size_t); void IOFreeData(void *, size_t);\n',
        'mach/mach_time.h': 'uint64_t mach_absolute_time(void);\n',
        'kern/clock.h': 'void absolutetime_to_nanoseconds(uint64_t, uint64_t *);\n',
        'machine/machine_routines.h': ('int ml_get_interrupts_enabled(void); int ml_at_interrupt_context(void);\n'
                                       'int ml_is_quiescing(void);\n'),
    }
    for name, body in headers.items():
        path = tmp / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(body)


def darwin_optional_provider(tmp, cc, mode):
    """Give ld a provider for weak imports while keeping it absent at runtime."""
    # Mach-O needs a link-time dylib even when the optional provider is
    # deliberately absent. The install name points to a missing sibling.
    # A mistakenly loaded fixture must fail the test, never return ENOTSUP.
    if mode == 'ABSENT_OBSERVER':
        functions = 'int sheng_slot_status(char *s, size_t n) { abort(); }'
    elif mode == 'ABSENT_UFS':
        functions = '''
int native_ufs_query_desc(uint8_t a, uint8_t b, void *p, uint32_t n, uint32_t *out) { abort(); }
int native_ufs_part_read(uint32_t u, uint64_t lba, uint32_t n, void *p) { abort(); }
'''
    else:
        return []
    missing = tmp / (mode + '-absent.dylib')
    library = tmp / (mode + '-link-only.dylib')
    source = '#include <stdint.h>\n#include <stdlib.h>\n' + functions
    subprocess.run([cc, '-dynamiclib', '-x', 'c', '-', '-o', library,
                    '-install_name', '@loader_path/' + missing.name],
                   input=source.encode('ascii'), check=True)
    assert not missing.exists()
    return ['-Xlinker', '-weak_library', '-Xlinker', library]


def main():
    source = PACKAGE / 'ShengSlotObserver.c'
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        mocks(tmp)
        common = [os.environ.get('CC', 'clang'), '-std=c11', '-Oz', '-Wall', '-Wextra', '-Werror',
                  '-pthread', '-I', tmp, '-I', PACKAGE]
        if sys.platform != 'darwin':
            common.append('-Dweak_import=weak')
        subprocess.run([*common, '-Wframe-larger-than=1024', '-c', source, '-o', tmp / 'observer.o'], check=True)
        for mode in ('ABSENT_OBSERVER', 'ABSENT_UFS', 'SHENG_SLOT_DISABLED', 'PRESENT'):
            exe = tmp / mode
            cmd = [*common, '-g', '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-D' + mode,
                   PACKAGE / 'tests/sheng_slot_observer_host.c', '-o', exe]
            if mode != 'ABSENT_OBSERVER':
                cmd.append(source)
            if mode == 'SHENG_SLOT_DISABLED':
                cmd.append('-DABSENT_OBSERVER')
            if sys.platform == 'darwin':
                cmd += darwin_optional_provider(tmp, common[0], mode)
            subprocess.run(cmd, check=True)
            vectors = image(alter=other_disk) + b''.join(cases()) if mode == 'PRESENT' else b''
            subprocess.run([exe], check=True, input=vectors, timeout=30)
    print('PASS observer and transport absence, 1 KiB host stack frame limit, ASan and UBSan')


if __name__ == '__main__':
    main()
