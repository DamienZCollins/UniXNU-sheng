"""Render a private, in-memory source overlay on pinned ShengUfs. No filesystem writes."""
from hashlib import sha256
from pathlib import Path
import stat

ROOT = Path(__file__).resolve().parents[1]
REVISION = 'd9cdb02ce0f9a601224612cbbc791dc71c101801'
PINS = {
    'NativeUfs.cpp': '7fba7f220eae323f86a79d7a7a452db062250efcd621872f458974eedb6a18d3',
    'RootCommands.h': '67f4f42f342c0c91bfc51f97ec03fba6bb38b5e812564578c64e1da06dcb5601',
    'RootTransportLayout.h': '5f52df07f7db0c47feccd9234ddc2cfad0057c3ce54cc4e2746a01fb05f44d5c',
    'RootLayout.h': 'a188e7886917d5b8e02f6e7dbab648f5b6ca798584557f1216f5abfcdde67ea9',
}
FILES = ('kernel/ShengOtaStore.inc', 'kernel/ShengOtaStore.h',
         'common/ShengOtaGeometry.h', 'common/ShengOtaLayout.h')


def _source(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 1024 * 1024:
        raise ValueError(f'Expected a regular public source file: {path.name}')
    data = path.read_bytes().replace(b'\r\n', b'\n')
    if b'\r' in data or b'\0' in data:
        raise ValueError(f'Invalid source text: {path.name}')
    return data


def _check(files):
    for name, digest in PINS.items():
        if sha256(files[name]).hexdigest() != digest:
            raise ValueError(f'{name} differs from ShengUfs {REVISION}')


def render(driver_dir):
    """Return {basename: source bytes} to place only in an isolated OTA staging tree.

    Every file in the original submodule except NativeUfs.cpp is copied unchanged
    by the caller. In particular, keep the original RootCommands.h and all
    existing write windows. Never resolve this through a symlink to the driver.
    """
    directory = Path(driver_dir)
    sources = {name: _source(directory / name) for name in PINS}
    _check(sources)
    overlay = {Path(name).name: _source(ROOT / 'ota' / name) for name in FILES}
    if any((directory / name).exists() or (directory / name).is_symlink() for name in overlay):
        raise ValueError('Unexpected OTA files in the original ShengUfs source tree')
    overlay['NativeUfs.cpp'] = sources['NativeUfs.cpp'] + b'\n#include "ShengOtaStore.inc"\n'
    return overlay
