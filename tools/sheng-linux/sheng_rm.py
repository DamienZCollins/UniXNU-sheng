#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Inspect sheng Gunyah queue metadata. Never open a driver or select a VM backend."""
import argparse
import os
from pathlib import Path
import platform
import plistlib
import runpy
import struct
import subprocess
import sys


DEVICE = Path(__file__).resolve().parents[2]
BOARD = b'xiaomi,sheng\0qcom,sm8550\0'
CHOSEN_KEY = 'gunyah-resource-manager'
MAX_TREE = 8 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read_tree(path):
    require(path.is_file() and not path.is_symlink(), 'Use a regular, local tree file')
    with path.open('rb') as stream:
        data = stream.read(MAX_TREE + 1)
    require(0 < len(data) <= MAX_TREE, 'Expected one tree of at most 8 MiB')
    return data


def decode(reg, interrupts, width):
    """Return opaque capabilities and zero-based SPIs for same-boot equality only."""
    require(len(reg) == 16, 'Expected two 64-bit TX/RX capability IDs')
    tx, rx = struct.unpack('>QQ', reg)
    require(tx != rx and 0 < tx < 2**64 - 1 and 0 < rx < 2**64 - 1,
            'Duplicate, zero or placeholder capability ID')
    require(width in (3, 4) and len(interrupts) == width * 8, 'Expected two matching GICv3 specifiers')
    irqs = []
    for kind, number, flags, *affinity in struct.iter_unpack('>' + 'I' * width, interrupts):
        require(kind == 0 and number <= 987 and flags == 1 and not any(affinity),
                'Expected ordinary rising-edge SPIs without PPI affinity')
        irqs.append(number)
    require(irqs[0] != irqs[1], 'TX and RX share an interrupt')
    return tx, rx, *irqs


def gic_width(rm, root):
    parent = rm
    while parent and 'interrupt-parent' not in parent.properties:
        parent = parent.parent
    require(parent is not None, 'Missing interrupt-parent')
    handle = parent.scalar('interrupt-parent')
    require(0 < handle < 0xffffffff, 'Invalid interrupt-parent')
    targets = [node for node in root.walk()
               if [handle] in (node.cells('phandle'), node.cells('linux,phandle'))]
    require(len(targets) == 1, 'Missing or ambiguous GIC')
    gic = targets[0]
    require(gic.enabled() and 'arm,gic-v3' in gic.strings('compatible')
            and gic.properties.get('interrupt-controller') == b'', 'Expected an enabled GICv3')
    return gic.scalar('#interrupt-cells')


def fdt_queues(root):
    require(root.name == '' and root.enabled() and root.properties.get('compatible') == BOARD,
            'Expected a sheng SM8550 FDT root')
    buses = [bus for bus in root.children if bus.name == 'hypervisor']
    if not buses:
        return None
    require(len(buses) == 1, 'Ambiguous /hypervisor')
    bus = buses[0]
    require(bus.enabled() and {'gunyah-hypervisor', 'qcom,gunyah-hypervisor'} & set(bus.strings('compatible')),
            'Expected an enabled Gunyah /hypervisor')
    require(bus.scalar('#address-cells') == 2 and bus.scalar('#size-cells') == 0,
            'Expected two address cells and zero size cells for capability IDs')
    matches = [child for child in bus.children
               if {CHOSEN_KEY, 'qcom,resource-manager'} & set(child.strings('compatible'))]
    if not matches:
        return None
    require(len(matches) == 1 and matches[0].enabled(), 'Ambiguous or disabled RM')
    rm = matches[0]
    props = rm.properties
    if CHOSEN_KEY not in rm.strings('compatible'):
        require('qcom,gunyah-message-queue' in rm.strings('compatible')
                and props.get('qcom,is-full-duplex') == b'', 'Expected a duplex Qualcomm RM queue')
    require('interrupts-extended' not in props and 'interrupt-map' not in bus.properties,
            'Unsupported interrupt translation')
    return decode(props.get('reg', b''), props.get('interrupts', b''), gic_width(rm, root))


def inspect_fdt(path, core):
    scripts = core.resolve() / 'scripts'
    require((scripts / 'unixnu/devicetree.py').is_file(), 'Supply the trusted UniXNU checkout with --core')
    sys.path.insert(0, str(scripts))
    try:
        from unixnu.devicetree import read_fdt
        from unixnu.util import Error
    finally:
        sys.path.pop(0)
    data = read_tree(path)
    require(len(data) >= 40, 'Truncated FDT header')
    _, total, tree, strings, reserve, _, compatible, _, names, size = struct.unpack_from('>10I', data)
    require(total == len(data) and compatible <= 17 and reserve >= 40 and reserve % 8 == 0
            and reserve + 16 <= tree and tree % 4 == 0 and size % 4 == 0
            and tree + size <= strings and strings + names <= total, 'Invalid FDT layout')
    try:
        return fdt_queues(read_fdt(data))
    except (Error, UnicodeError, RecursionError, struct.error) as exc:
        raise ValueError('Malformed FDT or binding') from exc


def chosen_queues(root, chosen):
    # UniXNU prepends the macOS 26C5035r compatible. The Apple model alone is insufficient.
    require(isinstance(root, dict) and root.get('compatible') in (BOARD, b'K114cAP\0' + BOARD),
            'Expected sheng SM8550 compatibility in the ADT root')
    require(isinstance(chosen, dict), 'Missing /chosen')
    if CHOSEN_KEY not in chosen:
        return None
    raw = chosen[CHOSEN_KEY]
    require(isinstance(raw, bytes) and len(raw) == 40, 'Expected a 40-byte /chosen RM property')
    return decode(raw[:16], raw[16:], 3)


def inspect_adt(path):
    parse = runpy.run_path(str(DEVICE / 'scripts/sheng_adt.py'))['parse_adt']
    nodes = parse(read_tree(path))
    return chosen_queues(nodes.get('/device-tree'), nodes.get('/device-tree/chosen'))


def inspect_live():
    require(platform.system() == 'Darwin' and platform.machine() == 'arm64' and os.geteuid() != 0,
            'Use --live as the signed-in user on arm64 macOS')
    # Inspect the root and its direct children in one IODeviceTree snapshot.
    proc = subprocess.run(['/usr/sbin/ioreg', '-a', '-l', '-p', 'IODeviceTree', '-d', '3'],
                          check=True, timeout=10, capture_output=True)
    require(len(proc.stdout) <= MAX_TREE, 'Unexpectedly large registry snapshot')
    root = plistlib.loads(proc.stdout)
    require(isinstance(root, dict), 'Invalid registry root')
    if 'compatible' not in root:
        children = root.get('IORegistryEntryChildren')
        require(isinstance(children, list) and len(children) == 1 and isinstance(children[0], dict),
                'Ambiguous IODeviceTree root')
        root = children[0]
    children = root.get('IORegistryEntryChildren')
    require(isinstance(children, list), 'Missing IODeviceTree children')
    chosen = [node for node in children if isinstance(node, dict) and node.get('IORegistryEntryName') == 'chosen']
    require(len(chosen) == 1, 'Missing or ambiguous /chosen in IODeviceTree')
    return chosen_queues(root, chosen[0])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fdt', type=Path, help='One sheng FDT retained after ABL updated it')
    parser.add_argument('--core', type=Path, default=DEVICE.parent / 'UniXNU',
                        help='Trusted UniXNU checkout containing scripts/unixnu/devicetree.py')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--adt', type=Path, help='One sheng Apple device tree')
    group.add_argument('--live', action='store_true', help='Read the local macOS IODeviceTree')
    args = parser.parse_args(argv)
    if not (args.fdt or args.adt or args.live):
        parser.error('Supply --fdt, --adt or --live')
    try:
        results = {}
        if args.fdt:
            results['FDT'] = inspect_fdt(args.fdt, args.core)
        if args.adt:
            results['ADT'] = inspect_adt(args.adt)
        if args.live:
            results['IORegistry'] = inspect_live()
        for label, queues in results.items():
            shape = 'absent' if queues is None else 'two capability IDs and two edge SPIs'
            print(f'{label} sheng SM8550 RM metadata {shape}')
        if None in results.values():
            return 1
        if len(results) == 2:
            require(len(set(results.values())) == 1, 'Queue descriptors differ across inputs')
            print('TX and RX descriptors agree across inputs.')
        print('Format check only. VM creation rights and driver support remain unverified.')
        return 0
    except (ValueError, OSError, ImportError, plistlib.InvalidFileException,
            subprocess.SubprocessError, struct.error) as exc:
        print(f'sheng-rm: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.exit(main())
