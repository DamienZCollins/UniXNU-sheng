#!/usr/bin/env python3
"""Host tests for the touch stack: GENI SPI register model, NVT protocol/chip model, touch core, board helpers.

Run without the cross-compiler on PATH. These are model tests; none touches hardware.
"""
import argparse
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPI = ROOT / 'drivers/QcomGeniSpi'
if not (SPI / 'GeniSpi.c').is_file():
    SPI = ROOT.parent / 'UniXNU/drivers/QcomGeniSpi'
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--spi', type=Path, default=SPI, help='Path to the pinned QcomGeniSpi checkout')
SPI = parser.parse_args().spi.resolve()
if not (SPI / 'GeniSpi.c').is_file():
    parser.error(f'No GeniSpi.c under {SPI}. Pass --spi /path/to/QcomGeniSpi')
FW = ROOT / '.cache/firmware/novatek/novatek_nt36532_n81a_fw_csot.bin'
CASES = [
    ('geni-spi', [SPI / 'Test/geni-spi.c', SPI / 'GeniSpi.c'], []),
    ('nvt-protocol', ['drivers/ShengNovatekTouch/Test/nvt-protocol.c', 'drivers/ShengNovatekTouch/NvtProtocol.c'],
     [str(FW)] if FW.is_file() else []),
    ('touch-core', ['drivers/ShengNovatekTouch/Test/touch-core.c', 'drivers/ShengNovatekTouch/NvtTouchCore.c'], []),
    ('touch-board', ['package/TouchBoardTests.c'], []),
]

with tempfile.TemporaryDirectory() as tmp:
    for name, sources, args in CASES:
        exe = Path(tmp) / name
        subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-O1', '-fsanitize=address,undefined',
                        *[str(ROOT / s) for s in sources], '-o', str(exe)], check=True)
        out = subprocess.run([str(exe), *args], check=True, capture_output=True, text=True).stdout.strip().splitlines()
        print(f'{name}: {out[-1]}')
print('PASS: touch host tests (register/chip models only)')
