#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the early sheng key chord using public sources and a Python observer model.

Optional --uefi PATH checks the pinned, unmodified firmware sources. Never
execute a compiler, scan a device, open a payload or issue an MMIO request.
"""
import argparse
import hashlib
from itertools import product
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / 'ota/firmware'
PKG = 'Platforms/Xiaomi/shengPkg'
BUTTONS = PKG + '/Drivers/ShengKeyInputDxe'
PIN = '5d5dce1b7352407a8b565ca73c3d848257a380d967354708353bd4c05e835128'
SAMPLES = 6
INTERVAL_US = 20_000
PON, GPIO = 0x013, 0x18d
POWER, DOWN, UP = 1, 2, 4


def require(test, message):
    if not test:
        raise ValueError(message)


def compact(source):
    return re.sub(r'\s+', '', re.sub(r'//[^\n]*', '', source))


def ordered(source, *steps):
    code = compact(source)
    for step in steps:
        _, found, code = code.partition(compact(step))
        require(found, f'Missing or out of order: {step}')


def check_sources():
    rescue = (FIRMWARE / 'ShengOtaRescue.h').read_text('utf-8')
    select = (FIRMWARE / 'ShengOtaSelect.c').read_text('utf-8')
    overlay = (ROOT / 'scripts/sheng_ota_overlay.py').read_text('utf-8')
    pins = json.loads((ROOT / 'ota/upstream.json').read_text('utf-8'))
    source = f'uefi/{BUTTONS}/ShengSpmiKeys.h'
    require(pins.get(source) == PIN, 'Unexpected SPMI source pin')
    expected = (f"firmware['ShengSpmiKeys.h']=once(inputs['{source}'],"
                """b'#include <stdint.h>',b'#include "ShengOtaTypes.h"')""")
    require("'ShengOtaRescue.h'" in overlay and compact(expected) in compact(overlay),
            'Only adapt the integer type include of the hash-checked firmware reader')
    require('#include "ShengOtaRescue.h"' in select, 'Selector does not import rescue')
    body = select.split('ShengOtaSelect(UINT64 *Start, UINT64 *End)', 1)[1]
    guard = 'if(ShotaRescueRequested())return;'
    before, present, after = compact(body).partition(guard)
    require(present and guard not in after, 'Require one immediate rescue return')
    require(not re.search(r'[A-Za-z_]\w*\(|\*(Start|End)=|Info\.|gBS->|gRT->', before),
            'Rescue must precede storage, protocol publication and payload changes')
    ordered(after, 'AllocateZeroPool(', 'ShengOtaUfsOpen()', 'ReadMetadata(', 'ShengOtaUfsClose()',
            'InstallProtocolInterface(', '*Start=', '*End=')
    require('if(status==EFI_NOT_FOUND)returnEFI_SUCCESS;' in
            compact((FIRMWARE / 'ShengOtaArgs.inc').read_text('utf-8')),
            'An absent boot protocol must preserve the original arguments')
    code = compact(rescue)
    ordered(rescue, '#include "ShengSpmiKeys.h"', f'#define SHOTA_RESCUE_SAMPLES {SAMPLES}u',
            f'#define SHOTA_RESCUE_INTERVAL_US {INTERVAL_US}u', 'static inline int ShotaRescueRequested(void)',
            '0x0C400000UL,', '0x0C440000UL,0', 'sk_open(&arbiter, &keys) != 0',
            'keys.pon < 0', 'keys.pon >= 1024', 'keys.gpio < 0', 'keys.gpio >= 1024',
            'keys.pon == keys.gpio) return 0', 'for (unsigned i = 0; i < SHOTA_RESCUE_SAMPLES; ++i)',
            'if (i && EFI_ERROR(gBS->Stall(SHOTA_RESCUE_INTERVAL_US))) return 0',
            'EFI_TPL saved = gBS->RaiseTPL(TPL_NOTIFY)', 'MemoryFence()',
            'int error = sk_sample(&arbiter, &keys, &pressed)', 'MemoryFence()', 'gBS->RestoreTPL(saved)',
            'if (error || pressed != (SK_KEY_VOLDOWN | SK_KEY_VOLUP)) return 0', 'return 1')
    require(re.findall(r'gBS->(\w+)\(', code) == ['Stall', 'RaiseTPL', 'RestoreTPL'] and
            re.findall(r'sk_(\w+)\(', code) == ['open', 'sample'] and
            'return' not in code.split('RaiseTPL(TPL_NOTIFY)', 1)[1].split('RestoreTPL(saved)', 1)[0],
            'Unexpected service call or early exit while key polling is excluded')
    for token in ('ConIn', 'gRT->', 'gST->', 'WriteBlocks', 'Ufs', 'SetVariable', 'SK_CMD',
                  'MmioWrite', 'DisableInterrupts', 'EnableInterrupts', '->obs', '->core'):
        require(token not in code, f'Unexpected early rescue operation {token}')


def check_uefi(tree):
    reader = (tree / BUTTONS / 'ShengSpmiKeys.h').read_text('utf-8')
    driver = (tree / BUTTONS / 'ShengKeyInputDxe.c').read_text('utf-8')
    memory = (tree / PKG / 'Library/MemoryMapLib/MemoryMapLib.c').read_text('utf-8')
    require(hashlib.sha256(reader.encode()).hexdigest() == PIN, 'The key reader differs from the pinned source')
    ordered(driver, '#define POLL_MS 20', '#define SPMI_CORE_BASE 0x0C400000UL',
            '#define SPMI_OBSRVR_BASE 0x0C440000UL', 'mArbiter.ee = 0;',
            'TPL_CALLBACK, Poll, NULL, &mTimer')
    ordered(reader, 'SK_OBS_EE_STRIDE = 0x8000', 'SK_OBS_APID_STRIDE = 0x20',
            'SK_OP_EXT_READL = 1', 'SK_STATUS_DONE = 1u << 0', 'SK_STATUS_ERRORS = 0xeu',
            'SK_POLLS = 100000', 'SK_PPID_PON = 0x013', 'SK_PPID_GPIO6 = 0x18d', 'SK_REG_RT_STS = 0x10',
            'SK_PON_RESIN = 1u << 6', 'SK_PON_KPDPWR = 1u << 7', 'sk_read8 (',
            'SK_OP_EXT_READL << 27', 'n < SK_POLLS', 'sk_sample (', 'if (!(v & 1)) *pressed |= SK_KEY_VOLUP')
    require('{"AOSS",0x0B000000,0x04000000,AddDev,MMAP_IO,UNCACHEABLE,MmIO,NS_DEVICE}' in compact(memory),
            'The observer and APID map must be in the existing device mapping')
    for address, length in ((0x0c400000, 0x2000 + 1024*4), (0x0c440000, 0x20*1024)):
        require(0x0b000000 <= address and address + length <= 0x0f000000, 'SPMI address outside AOSS')


def mapping(version, count, entries):
    """Model sk_open and the extra requirement that both APIDs exist."""
    count &= 0x7ff
    if not 0x70000000 <= version < 0x80000000 or not 0 < count <= 1024:
        return None
    channels = {}
    for index in range(count):
        word = entries.get(index, 0)
        if word:
            channels.setdefault((word >> 8) & 0xfff, index)
    if PON not in channels or GPIO not in channels:
        return None
    return channels[PON], channels[GPIO]


def sample(pon, gpio, pon_status=1, gpio_status=1):
    # The observer returns one byte at RT_STS, including active-low GPIO6.
    if any((s & 15) != 1 for s in (pon_status, gpio_status)):
        return None
    return ((POWER if pon & 0x80 else 0) | (DOWN if pon & 0x40 else 0) |
            (0 if gpio & 1 else UP))


def decide(sequence, *, failed_stall=None):
    elapsed = 0
    for i in range(SAMPLES):
        if i:
            if failed_stall == i:
                return False, elapsed
            elapsed += INTERVAL_US
        if i >= len(sequence) or sequence[i] != DOWN | UP:
            return False, elapsed
    return True, elapsed


def check_model():
    version = 0x70000000
    entries = {3: 0x7001, 9: (PON << 8) | 1, 21: (GPIO << 8) | 1}
    require(mapping(version, 40, entries) == (9, 21), 'Wrong arbiter channels')
    require(mapping(0x7fffffff, 1024, {0: PON << 8, 1023: GPIO << 8}) == (0, 1023),
            'APID boundary mismatch')
    for ver, n, table in ((version-1, 40, entries), (0x80000000, 40, entries), (version, 0, entries),
                          (version, 1025, entries), (version, 21, entries), (version, 40, {21: GPIO << 8})):
        require(mapping(ver, n, table) is None, 'Unknown or incomplete map accepted')
    for pon, gpio in product(range(256), repeat=2):
        require((sample(pon, gpio) == (DOWN | UP)) == ((pon & 0xc0) == 0x40 and not gpio & 1),
                'Unexpected polarity or power key state')
    chord = [sample(0x40, 0)] * SAMPLES
    require(decide(chord) == (True, 100000) and decide([0]) == (False, 0), 'Unexpected startup timing')
    for i in range(SAMPLES):
        require(not decide(chord[:i])[0], 'Truncated sample sequence accepted')
        for status in range(16):
            if status == 1:
                continue
            for pair in ((status, 1), (1, status)):
                fault = chord.copy()
                fault[i] = sample(0x40, 0, *pair)
                require(decide(fault) == (False, i*INTERVAL_US), 'Read error or timeout accepted')
        if i:
            require(not decide(chord, failed_stall=i)[0], 'Failed delay accepted')
    accepted = 0
    for sequence in product(range(8), repeat=SAMPLES):
        selected, elapsed = decide(sequence)
        expected = sequence == tuple(chord)
        require(selected == expected and 0 <= elapsed <= 100000, 'Unstable chord accepted')
        accepted += selected
    require(accepted == 1, 'Only one uninterrupted two-button sequence may request recovery')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uefi', type=Path, help='Also compare the original pinned uefi-sheng source checkout')
    args = parser.parse_args()
    check_sources()
    if args.uefi:
        check_uefi(args.uefi)
        print('PASS pinned SPMI reader, EE 0, callback priority and existing AOSS mapping')
    check_model()
    print('PASS early rescue order, 65536 register pairs, 262144 chord traces, read failures and delay errors')
    print('Static and in-memory checks only. ABL key capture, physical timing and boot remain unverified.')


if __name__ == '__main__':
    main()
