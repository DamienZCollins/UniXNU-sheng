#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the read-only RM metadata inspector with synthetic trees and a fake ioreg."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import plistlib
import struct
import sys
import tempfile
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/sheng-linux'))
import sheng_rm as rm

BOARD = b'xiaomi,sheng\0qcom,sm8550\0'
MAC = b'K114cAP\0' + BOARD
REG = struct.pack('>QQ', 0x0112233445566778, 0x2132435465768798)
KEY = 'gunyah-resource-manager'


def cells(*numbers):
    return struct.pack(f'>{len(numbers)}I', *numbers)


IRQS = cells(0, 47, 1, 0, 125, 1)
WIDE = cells(0, 47, 1, 0, 0, 125, 1, 0)


def fdt(board=BOARD, reg=REG, interrupts=IRQS, width=3, legacy=False,
        parent=23, bus_name='hypervisor', bus_ok=True, duplex=True, copies=1,
        bus_size=0, disabled=False, gic=b'arm,gic-v3\0', compat=None):
    strings = bytearray()

    def aligned(data):
        return data + bytes(-len(data) % 4)

    def node(name, props, children=()):
        result = cells(1) + aligned(name.encode() + b'\0')
        for key, value in props.items():
            result += cells(3, len(value), len(strings)) + aligned(value)
            strings.extend(key.encode() + b'\0')
        return result + b''.join(children) + cells(2)

    binding = (b'qcom,resource-manager-1-0\0qcom,resource-manager\0qcom,gunyah-message-queue\0'
               if legacy else b'gunyah-resource-manager\0qcom,resource-manager\0')
    props = {'compatible': compat or binding, 'reg': reg, 'interrupts': interrupts}
    if duplex:
        props['qcom,is-full-duplex'] = b''
    if disabled:
        props['status'] = b'disabled\0'
    bus = node(bus_name, {'compatible': b'qcom,gunyah-hypervisor\0simple-bus\0',
                          '#address-cells': cells(2), '#size-cells': cells(bus_size),
                          'status': b'okay\0' if bus_ok else b'disabled\0'},
               [node(f'rm@{i}', props) for i in range(copies)])
    controller = node('interrupt-controller', {'phandle': cells(23), 'compatible': gic,
                                                '#interrupt-cells': cells(width), 'interrupt-controller': b''})
    tree = node('', {'compatible': board, 'interrupt-parent': cells(parent)}, [controller, bus]) + cells(9)
    return (cells(0xd00dfeed, 56 + len(tree) + len(strings), 56, 56 + len(tree),
                  40, 17, 16, 0, len(strings), len(tree)) + bytes(16) + tree + strings)


def run(core, tmp):
    sys.path.insert(0, str(core / 'scripts'))
    from unixnu.devicetree import node

    dtb = tmp / 'simulation.dtb'
    adt = tmp / 'simulation.adt'
    cases = 0

    def verify(expected, *, firmware=None, apple=None, live=False):
        nonlocal cases
        args = []
        if firmware is not None:
            dtb.write_bytes(firmware)
            args += ['--core', str(core), '--fdt', str(dtb)]
        if apple is not None:
            adt.write_bytes(apple)
            args += ['--adt', str(adt)]
        if live:
            args += ['--live']
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = rm.main(args)
        assert result == expected, (cases + 1, result, expected, output.getvalue())
        for number in struct.unpack('>QQ', REG):
            assert str(number) not in output.getvalue() and format(number, 'x') not in output.getvalue()
        cases += 1
        return output.getvalue()

    def apple(data=REG+IRQS, board=MAC):
        props = [] if data is None else [(KEY, data)]
        return node('device-tree', [('compatible', board)], [node('chosen', props)])

    for options in ({}, dict(legacy=True), dict(width=4, interrupts=WIDE)):
        assert 'agree' in verify(0, firmware=fdt(**options), apple=apple())
    verify(0, apple=apple(board=BOARD))
    for options in (dict(bus_name='other'), dict(copies=0), dict(compat=b'qcom,gh-watchdog\0')):
        assert 'absent' in verify(1, firmware=fdt(**options))
    verify(1, apple=apple(None))
    verify(1, firmware=fdt(), apple=apple(None))
    for options in (
        dict(board=b'other,device\0qcom,sm8550\0'), dict(board=b'xiaomi,sheng\0qcom,sm8750\0'),
        dict(board=BOARD + b'other,device\0'), dict(copies=2), dict(bus_size=2), dict(parent=24),
        dict(disabled=True), dict(bus_ok=False), dict(legacy=True, duplex=False), dict(gic=b'arm,gic\0'),
        dict(width=4), dict(width=2), dict(interrupts=WIDE), dict(width=4, interrupts=WIDE[:-4]+cells(1)),
        dict(interrupts=cells(1, 47, 1, 0, 125, 1)), dict(interrupts=cells(0, 47, 1, 0, 47, 1)),
        dict(interrupts=cells(0, 47, 1, 0, 988, 1)), dict(interrupts=cells(0, 47, 1, 0, 125, 4)),
        dict(reg=REG[:8]), dict(reg=REG[:8]*2), dict(reg=bytes(8)+REG[8:]), dict(reg=b'\xff'*8+REG[8:])
    ):
        verify(2, firmware=fdt(**options))
    for malformed in (b'', fdt()[:-8], fdt()+b'extra', fdt()+fdt(), b'?'*64):
        verify(2, firmware=malformed)
    for malformed in (apple()[:-1], apple(board=b'K114cAP\0'), apple(board=b'oneplus,erhai\0qcom,sm8750\0'),
                      apple(REG+WIDE), apple(bytes(40)), apple(REG+IRQS[:-4])):
        verify(2, apple=malformed)
    verify(2, firmware=fdt(), apple=apple(REG[8:]+REG[:8]+IRQS))
    verify(2, firmware=fdt(), apple=apple(REG+IRQS[12:]+IRQS[:12]))

    with patch.object(rm.platform, 'system', return_value='Darwin'), \
            patch.object(rm.platform, 'machine', return_value='arm64'), \
            patch.object(rm.os, 'geteuid', return_value=501, create=True) as uid, \
            patch.object(rm.subprocess, 'run') as ioreg:
        chosen = {'IORegistryEntryName': 'chosen', KEY: REG+IRQS}
        root = {'compatible': MAC, 'IORegistryEntryChildren': [chosen]}
        ioreg.return_value.stdout = plistlib.dumps({'IORegistryEntryChildren': [root]})
        verify(0, live=True, firmware=fdt())
        ioreg.assert_called_once_with(['/usr/sbin/ioreg', '-a', '-l', '-p', 'IODeviceTree', '-d', '3'],
                                      check=True, timeout=10, capture_output=True)
        ioreg.return_value.stdout = plistlib.dumps(root)
        verify(0, live=True)
        del chosen[KEY]
        ioreg.return_value.stdout = plistlib.dumps(root)
        verify(1, live=True)
        root['IORegistryEntryChildren'].append(chosen)
        ioreg.return_value.stdout = plistlib.dumps(root)
        verify(2, live=True)
        ioreg.return_value.stdout = b'invalid'
        verify(2, live=True)
        ioreg.reset_mock()
        uid.return_value = 0
        verify(2, live=True)
        ioreg.assert_not_called()
    print(f'PASS {cases} synthetic sheng FDT, ADT, IORegistry and RM descriptor cases')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core', type=Path, default=ROOT.parent / 'UniXNU')
    with tempfile.TemporaryDirectory(prefix='sheng-rm-') as directory:
        run(parser.parse_args().core.resolve(), Path(directory))
