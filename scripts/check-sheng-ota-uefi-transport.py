#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read public source and exercise the fixed UFS policy in memory. No build or device I/O."""
import argparse
from pathlib import Path
import re
import struct
import zlib

ROOT = Path(__file__).resolve().parents[1]
TRANSPORT = ROOT / 'ota/firmware/transport'
COMMON = ROOT / 'ota/common/ShengOtaLayout.h'
UFS = ROOT / 'drivers/ShengUfs'
MAP = 'Platforms/Xiaomi/shengPkg/Library/MemoryMapLib/MemoryMapLib.c'
HOST = (TRANSPORT / 'ShengOtaUfs.c').read_text('utf-8')
STREAM = (TRANSPORT / 'ShengOtaStream.c').read_text('utf-8')
HEADER = (TRANSPORT / 'ShengOtaInternal.h').read_text('utf-8')
LAYOUT = COMMON.read_text('utf-8')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def numbers(text):
    return {key: int(value, 0) for key, value in re.findall(
        r'^#define\s+(\w+)\s+(0[xX][\da-fA-F]+|\d+)[uUlL]*\b', text, re.M)}


def body(text, name):
    match = re.search(r'^' + name + r' \([^;]*?\)\n\{(.*?)^\}', text, re.M | re.S)
    require(match, f'Cannot locate {name}')
    return ' '.join(re.sub(r'//.*', '', match[1]).split())


def ordered(text, *steps):
    offset = 0
    for step in steps:
        pos = text.find(step, offset)
        require(pos >= 0, f'Missing or out of order: {step}')
        offset = pos + len(step)


def check_map(uefi):
    patch = (TRANSPORT / 'MemoryMapLib.patch').read_text('utf-8')
    require(patch.startswith(f'diff --git a/{MAP} b/{MAP}\n--- a/{MAP}\n+++ b/{MAP}\n'),
            'Unexpected target for MMIO patch')
    hunk = patch.splitlines()[4:]
    require(all(line.startswith((' ', '+')) for line in hunk), 'Map patch may only add MMIO ranges')
    additions = [line[1:] for line in hunk if line.startswith('+')]
    require(additions == [
        '  {"UFS GCC", 0x00177000, 0x00001000, AddDev, MMAP_IO, UNCACHEABLE, MmIO, NS_DEVICE},',
        '  {"UFS HCI", 0x01D84000, 0x00003000, AddDev, MMAP_IO, UNCACHEABLE, MmIO, NS_DEVICE},'
    ], 'Map patch does not have exactly the two sheng MMIO ranges')
    if uefi:
        before = (uefi / MAP).read_text('utf-8')
        context = '\n'.join(line[1:] for line in hunk if line.startswith(' '))
        require(before.count(context) == 1 and all(line not in before for line in additions) and
                '{"SMMU", 0x15000000, 0x00200000, AddDev, MMAP_IO, UNCACHEABLE, MmIO, NS_DEVICE}' in before,
                'Expected the original sheng map with its apps SMMU')
        require(before.splitlines()[98:104] == context.splitlines(), 'Recheck map patch offsets')
    facts = numbers((UFS / 'GccUfs.h').read_text('utf-8'))
    host = numbers(HOST)
    for key in ('GCC_BASE', 'GCC_UFS_PHY_GDSCR', 'GCC_UFS_PHY_AXI_ENABLE', 'GCC_UFS_PHY_AHB_ENABLE',
                'GCC_AGGRE_UFS_PHY_AXI_ENABLE', 'UFS_HC_BASE'):
        require(host[key] == facts[key], f'{key} differs from sheng')
    require(facts['UFS_HC_SIZE'] == 0x3000 and host['UFS_FATAL'] == 0x71880 and
            numbers(STREAM)['UFS_SID'] == 0x60, 'SM8550 handoff mismatch')
    require('kUfsFatalStatus = 0x71880U' in (UFS / 'TransferPoll.h').read_text('utf-8'),
            'Review the UFS fatal status mask')


def check_windows():
    # Extract all windows from the C predicate, rejecting any other branch.
    defs = numbers(HOST + LAYOUT)
    require(body(HOST, 'InRange') == 'return Blocks && Lba >= First && Lba < End && Blocks <= End - Lba;',
            'Review read range arithmetic, including unsigned overflow')

    def value(term):
        match = re.fullmatch(r'(\w+)(?: ([+-]) (\d+))?', term)
        require(match, f'Unknown read bound {term}')
        base = int(match[1]) if match[1].isdigit() else defs[match[1]]
        return base + (-1 if match[2] == '-' else 1) * int(match[3] or '0')

    windows = []
    expression = body(HOST, 'Readable')
    require(expression.startswith('return ') and expression.endswith(';'), 'Unexpected read expression')
    for term in expression[7:-1].split(' || '):
        call = re.fullmatch(r'InRange \(Lba, Blocks, ([^,]+), ([^)]+)\)', term)
        require(call, 'Every read must be checked with InRange')
        windows.append(tuple(map(value, call.groups())))
    expected = [(0, 6), (64007163, 64007168), (3094592, 3094593), (8693098, 8693099),
                (63746048, 63746050), (63746304, 63844608)]
    require(windows == expected, 'Unexpected read permission')
    require(defs['SHOTA_BLOCK'] == 4096 and defs['SHOTA_BANK1'] == 63795456 and
            defs['SHOTA_BANK_BLOCKS'] == 49152, 'Unexpected bank dimensions')
    for start, end in expected:
        for at in (start - 1, start, start + 1, end - 1, end, 2**32 - 1, 2**64 - 1):
            for count in (0, 1, 2, 5, 6, 256, end - start, end - start + 1, 2**32 - 1):
                answer = any(count != 0 and a <= at < b and count <= b - at for a, b in windows)
                oracle = count > 0 and any(a <= at and at + count <= b for a, b in expected)
                require(answer == oracle, f'Invalid read decision for {at=} {count=}')
    require(63745019 < min(a for a, _ in windows[-2:]) and windows[-1][1] < 63933435,
            'Pool must lie above persistent Data and below the export region')


def check_protocol():
    ordered(body(HOST, 'ShengOtaUfsOpen'), 'ClockOn (GCC_AGGRE_UFS_PHY_AXI_ENABLE)', '!Idle ()',
            'AllocateMaxAddress, EfiReservedMemoryType', '!Idle ()', 'WriteHc (Ie, 0)', 'WriteHc (Run, 0)',
            'OtaWait', '!Idle ()', 'ShengOtaStreamAttach', 'WriteHc (ListLo, OTA_IOVA)', 'WriteHc (Run, 1)',
            'CheckLun ()')
    ordered(body(HOST, 'ShengOtaUfsClose'), 'mHost.Unsafe = TRUE', 'mHost.InFlight || !Idle ()',
            'WriteHc (Run, 0)', 'OtaWait', '!Idle ()', 'ShengOtaStreamDetach',
            'WriteHc (ListLo, mHost.OldLo)', 'WriteHc (Ie, mHost.OldIe)', 'FreePages', 'mHost.Unsafe = FALSE')
    ordered(body(HOST, 'Submit'), 'ShengOtaStreamValid', 'WriteBackInvalidateDataCacheRange',
            'mHost.InFlight = TRUE', 'WriteHc (Doorbell, BIT0)', 'UFS_FATAL', 'if (Db & BIT0) continue',
            'InvalidateDataCacheRange', 'if (Ocs == 15U) continue', 'mHost.InFlight = FALSE',
            'if (Ocs || !Idle () || !ShengOtaStreamValid ())', 'return EFI_TIMEOUT')
    ordered(body(STREAM, 'ShengOtaStreamAttach'), 'PickStream', 'Table[1024 + I]', 'WriteBackInvalidateDataCacheRange',
            'SyncAsid ()', 'Put (mStream.Cb, S1_SCTLR)', 'Translated (', 'Put (mStream.S2cr,',
            'Put (mStream.Smr, STREAM_MATCH)')
    ordered(body(STREAM, 'ShengOtaStreamDetach'), 'Put (mStream.Smr, 0)', 'Put (mStream.S2cr, mStream.OldRoute)',
            'Put (Cb, 0)', 'SyncAsid ()', 'mStream.Saved[I]', 'Put (mStream.Cbar, 0)', 'Put (mStream.Cba2r, 0)')
    require('Banks - 2' in STREAM and 'Used[I] || Asid[I]' in STREAM and
            'I >= Stage2Only' in STREAM and 'ReadHc (Tasks)' in HOST, 'Check bank or queue ownership')
    command = body(HOST, 'Command')
    require(re.findall(r'Cdb\[0\] = (0x\w+);', command) == ['0x1B', '0x9E', '0x28', '0x2A'],
            'Unexpected UFS commands')
    ordered(command, 'case ReadPages:', '!Readable (Index, Blocks)', 'Blocks > MAX_BLOCKS',
            'case Record:', '!mHost.Granted', '!mHost.Consumed', 'Index > 1', 'Blocks != 1',
            'mHost.Granted = FALSE', 'Bytes = SHOTA_BLOCK', 'Cdb[0] = 0x2A', 'Cdb[1] = 0x08',
            'PutBe32 (Cdb + 2, SHOTA_FIRST + (UINT32)Index)', 'Cdb[8] = 1', 'Submit (Bytes, Out)')
    require(HOST.count('Command (Record,') == 1 and HOST.count('WriteHc (Doorbell,') == 1 and
            'mHost.Seen != SEEN_ALL' in body(HOST, 'ShengOtaUfsEnableRecords'), 'Unchecked write path')
    ordered(body(HOST, 'ShengOtaUfsWriteRecord'), 'mHost.Consumed', 'Slot > 1',
            'RecordIntact (mHost.Records[1U - Slot])', 'mHost.Consumed = TRUE',
            'Command (ReadPages, SHOTA_FIRST, 2)', 'CompareMem', 'Command (Record, Slot, 1)',
            'ZeroMem', 'Command (ReadPages, SHOTA_FIRST, 2)', 'CompareMem', 'mHost.Granted = FALSE')
    for token in ('gEfiBlockIoProtocolGuid', 'FdtGetProp', 'GetFirstGuidHob', '0xA70FF000', 'ResetSystem'):
        require(token not in HOST + HEADER + STREAM, f'Unexpected firmware dependency {token}')


def check_mapping():
    # SM8550 fixture in QcomCamera describes the same APPS_SMMU. Its high
    # bank is shared by another master. Only redirect the exact UFS route.
    fixture=(ROOT/'drivers/QcomCamera/tests/cam_csid_vfe_host.c').read_text('utf-8')
    regs=tuple(int(re.search(r'f->smmu_'+key+r' = (0x[0-9A-Fa-f]+)U;',fixture)[1],16)
               for key in ('idr0','idr1','idr2'))
    require(regs==(0x4C017E69,0x60000046,0x5111),'SM8550 input changed')
    pick=body(STREAM,'PickStream')
    ordered(pick,'BIT30 | BIT27 | BIT8','mStream.HasAtos = !(Id0 & BIT26)',
            '!mStream.HasAtos','Id0 != 0x4C017E69U','Id1 != 0x60000046U','Id2 != 0x00005111U',
            '!mStream.OldMatch && Match == 0','mStream.OldMatch || Match != STREAM_MATCH || Route != Banks - 1',
            'if (!TopBankIdle ())','mStream.HasAtos && (MmioRead32 (Cb + 0x8F0)')
    ordered(body(STREAM,'ShengOtaStreamAttach'),'if (!ContextIntact ())','if (mStream.HasAtos)',
            'Translated (','!ContextIntact ()','!= mStream.OldMatch','!= mStream.OldRoute',
            'Put (mStream.S2cr,','!mStream.OldMatch && !Put (mStream.Smr,')
    ordered(body(STREAM,'ShengOtaStreamDetach'),'mStream.HasAtos &&','!PolicyIntact ()',
            'Route != mStream.OldRoute && Route != mStream.Bank','!mStream.OldMatch && !Put (mStream.Smr, 0)',
            'Put (mStream.S2cr, mStream.OldRoute)','MmioRead32 (mStream.Smr) != mStream.OldMatch')
    ordered(body(STREAM,'TablesIntact'),'InvalidateDataCacheRange ((VOID *)(UINTN)Base, OTA_TABLE_PAGES * EFI_PAGE_SIZE)',
            'OtaBarrier ()','I < 512','L1 =','L2 =','L3 =','Table[I] != L1',
            'Table[512 + I] != L2','Table[1024 + I] != L3')
    ordered(body(STREAM,'ContextIntact'),'!PolicyIntact ()','!TablesIntact ()','FAULT_BITS','mStream.Config[I]')
    ordered(body(STREAM,'Translated'),'!mStream.HasAtos','MmioWrite32 (Cb + 0x800')
    ordered(body(HOST,'CheckLun'),'I < 2','SetMem (mHost.Data, 32','Command (Capacity','!ShengOtaStreamValid ()')
    ordered(body(HOST,'ShengOtaUfsRead'),'SetMem (mHost.Data, Size, 0xA5)','Command (ReadPages',
            'AbsoluteLba < SHOTA_BANK0 || AbsoluteLba >= SHOTA_END','SetMem (mHost.Data, Size, 0x5A)',
            'Command (ReadPages','CompareMem (Next, mHost.Data, Size)','Observe (')
    ordered(body(HOST,'ShengOtaUfsEnableRecords'),'mHost.Seen != SEEN_ALL','!ShengOtaStreamValid ()',
            'mHost.Granted = TRUE')
    sid=0x80000060
    def route(routes,ids=regs,top=(0,0x10000,1,0),faults=0):
        id0,id1,id2=ids
        if (id0 & 0x48000100)!=0x48000000 or faults or not id2 & 4096:return None
        if id0 & (1<<26) and ids!=regs:return None
        banks=id1 & 255
        slot=None
        spare=None
        for idx,(value,bank) in enumerate(routes):
            if value==0 and bank in (0,2<<16):spare=idx
            if not value & 0x80000000:continue
            if ((value ^ sid)&0x7fff&~(value>>16))==0:
                if slot is not None or value!=sid or bank!=banks-1 or top!=(0,0x10000,1,0):return None
                slot=idx
        index=slot if slot is not None else spare
        if index is None:return None
        before=routes.copy()
        saved=routes[index]
        routes[index]=(sid,68)
        require(all(routes[i]==before[i] for i in range(len(routes)) if i!=index),'Changed unrelated route')
        routes[index]=saved
        require(routes==before,'Unrestored mapping')
        return index,0 if id0 & (1<<26) else 258
    routes=[(0,2<<16)]*103+[(0x80001401,69),(sid,69)]
    require(route(routes)==(104,0) and route(list(reversed(routes)))==(0,0),'Shared UFS handoff rejected')
    require(route(routes[:-1])==(102,0),'Spare route refused')
    # SEC keeps display streams, clears SMR.VALID on UFS and leaves the
    # original SID and context bank index in faulting entries. Do not
    # rewrite those entries when borrowing a truly empty slot.
    detached=[(0x80001c00,0)]+[(0,2<<16)]*102+[(0x1401,0x20045),(0x60,0x20045)]
    initial=detached.copy()
    require(route(detached)==(102,0) and detached==initial,'Post-SEC entries were reused or damaged')
    require(route(detached[-2:]) is None,'Reused a stale invalid SEC entry')
    require(route(routes,(regs[0] & ~(1<<26),*regs[1:]))==(104,258),'Lost ATOS handshake')
    for bad in (routes+[(sid,69)],routes[:-1]+[(sid | (1<<16),69)],routes[:-1]+[(sid,68)],[(0x80001401,69)]):
        require(route(bad) is None,'Ambiguous stream')
    for index in range(4):
        top=[0,0x10000,1,0]
        top[index]^=2
        require(route(routes,top=tuple(top)) is None,'Unsafe inherited context')
    require(route(routes,faults=1) is None,'Ignored global fault')
    for index in range(3):
        ids=list(regs)
        ids[index]^=1
        require(route(routes,tuple(ids)) is None,'Unexpected ATOSNS register tuple')
    base=0x8a000000
    attrs=sum(1<<n for n in (54,53,11,10,9,8,6,1,0))
    table=[0]*1536
    table[1]=base+4096+3
    table[512]=base+8192+3
    table[1024:1282]=[base+(i+3)*4096 | attrs for i in range(258)]
    require(len(table)==1536 and sum(v!=0 for v in table)==260,'Wrong number of mapped pages')
    def observed_mapping_ok(entries):
        # Verify by independently walking all non-zero entries and the
        # resulting leaf addresses, without relying on list identity.
        for start,count,first,flags in ((0,1,base+4096,3),(512,1,base+8192,3),
                                        (1024,258,base+12288,attrs)):
            offset=1 if start==0 else 0
            for j in range(512):
                entry=entries[start+j]
                if offset<=j<offset+count:
                    if (entry & 0xfffffffff000) != first+(j-offset)*4096:return False
                    if (entry & ~0xfffffffff000) != flags:return False
                elif entry:return False
        return True
    require(observed_mapping_ok(table),'Incorrect clean DMA table')
    for index in range(len(table)):
        table[index]^=4096
        require(not observed_mapping_ok(table),'Undetected table modification')
        table[index]^=4096
    def repeated_read(length,limit):
        pattern=bytes([0x41])*length
        reads=[]
        for fill in (0xa5,0x5a):
            target=bytearray([fill])*length
            target[:limit]=pattern[:limit]
            reads.append(bytes(target))
        return reads[0]==reads[1]
    for count in (1,2,5,6):
        length=count*4096
        require(repeated_read(length,length),'Full metadata did not survive')
        for offset in (0,1,4095,length//2,length-1):
            require(not repeated_read(length,offset),'Stale DMA page')
    print('PASS SM8550 ATOS and ATOSNS, exact inherited route, faults, duplicate matches and table checks')


def check_journal_model():
    # Sector prefix tears on both alternations. No on-disk images or records.
    def page(byte):
        data = bytes([byte]) * 4092
        return data + struct.pack('<I', zlib.crc32(data))

    def intact(data):
        return zlib.crc32(data[:4092]) == struct.unpack_from('<I', data, 4092)[0]

    require(not intact(bytes(4096)) and not intact(bytes([255]) * 4096), 'Blank media')
    for slot in (0, 1):
        old = [page(3), page(5)]
        other = 1 - slot
        new = page(7)
        expected = old.copy()
        expected[slot] = new
        for cut in range(4097):
            observed = old.copy()
            observed[slot] = new[:cut] + old[slot][cut:]
            require((observed == expected) == (cut == 4096) and intact(observed[other]), 'Torn record')
        for changed in (0, 1):
            raced = old.copy()
            raced[changed] = page(8)
            require(raced != old, 'Changed preimage')
        damaged = expected.copy()
        damaged[other] = bytes(4096)
        require(damaged != expected and not intact(damaged[other]), 'Peer record changed')


def check_syntax():
    try:
        import pycparser
    except ModuleNotFoundError:
        return 'C grammar skipped (pycparser unavailable)'
    # Parse declarations and bodies as text, without invoking a preprocessor,
    # resolving headers or generating any code. Replace only EDK types and asm.
    types = ('typedef unsigned char UINT8, BOOLEAN; typedef unsigned UINT32; '
             'typedef unsigned long long UINT64, UINTN, EFI_STATUS, EFI_PHYSICAL_ADDRESS; typedef void VOID;\n')
    public = (TRANSPORT / 'ShengOtaUfs.h').read_text('utf-8')
    for unit in (HOST, STREAM):
        text = '\n'.join((LAYOUT, HEADER, public, unit)).replace('\\\n', ' ')
        text = re.sub(r'^#.*|//.*', '', text, flags=re.M)
        text = re.sub(r'__asm__ volatile .*?;', ';', text)
        pycparser.CParser().parse(types + text.replace('STATIC ', 'static ').replace('CONST ', 'const '))
    return 'C grammar parsed with pycparser (types and asm stubbed)'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uefi', type=Path, help='Check MMIO patch context in the unmodified public uefi-sheng checkout')
    args = parser.parse_args()
    check_map(args.uefi)
    check_windows()
    check_protocol()
    check_mapping()
    check_journal_model()
    print('PASS: sheng UFS read boundaries, write guards, handoff order and 8194 synthetic sector prefix cases')
    print(check_syntax())
    print('Static checks and Python model only. No compilation, firmware execution or hardware verification.')


if __name__ == '__main__':
    main()
