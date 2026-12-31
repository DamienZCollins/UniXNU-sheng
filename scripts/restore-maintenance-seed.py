#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Recover only the existing scratch image from a hash-pinned CI boot artifact.

This is not a device reader. Never create a new seed, mount a filesystem, log
identity data, or upload the extracted file. The normal runtime builder records
the recovered seed in inputs.json and binds its original volume identity again.
"""
import argparse
import ctypes as c
import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib

ARCHIVE_SHA = "500f339b09e7312bfaaba7907e84e6d89305e94e9a008efa8d02e6dd56cf1f36"
BOOT_SHA = "bfd8d17792f126b6f83b4eee968c2bbcb006bec2a166b3054040b28821e802b1"
SOURCE_SHA = "c548e291aeec7332db89f90994c445975947b89374a83393faafd5b0c9152776"
MIB = 1 << 20


def require(ok, category):
    if not ok:
        raise SystemExit("Installation recovery stopped: " + category)


def verified(path, limit, expected):
    require(0 < path.stat().st_size <= limit, "file size")
    require(hashlib.sha256(path.read_bytes()).hexdigest() == expected, "SHA256")


def compressed_volume(archive):
    verified(archive, 85*MIB, ARCHIVE_SHA)
    with zipfile.ZipFile(archive) as z:
        require(z.namelist() == ["boot-8gb.img"] and
                z.getinfo("boot-8gb.img").file_size == 71995392, "boot member")
        data = z.read("boot-8gb.img")
    require(hashlib.sha256(data).hexdigest() == BOOT_SHA, "base image SHA256")
    size, ramdisk = struct.unpack_from("<II", data, 8)
    require(data[:8] == b"ANDROID!" and struct.unpack_from("<I", data, 40)[0] == 4
            and 0 < size <= len(data)-4096 and not ramdisk, "Android v4")
    decoder = zlib.decompressobj(31)
    raw = decoder.decompress(data[4096:4096+size], 128*MIB)
    require(decoder.eof and decoder.unused_data.startswith(bytes.fromhex("d00dfeed")), "UEFI container")
    pos = raw.rfind(b"UNXNFAT1")
    require(pos > 0, "FAT marker")
    return raw[pos:]


def decoder_from_source(source, tmp):
    # Compile just the pinned EFI decoder. Do not install Python packages or run
    # arbitrary package build scripts in the runner.
    verified(source, 8*MIB, SOURCE_SHA)
    base = "uefi_firmware-1.17/uefi_firmware/compression/"
    with tarfile.open(source, "r:gz") as tar:
        for name in ("Tiano/Decompress.c", "Tiano/Decompress.h", "Include/BaseTypes.h",
                     "Include/CompressionTypes.h", "Include/ProcessorBind.h", "Include/EfiFile.h"):
            member = tar.getmember(base + name)
            require(member.isfile() and member.size < MIB, "decoder source")
            (tmp / Path(name).name).write_bytes(tar.extractfile(member).read())
    shared = "-dynamiclib" if sys.platform == "darwin" else "-shared"
    subprocess.run(["clang", shared, "-fPIC", "-O2", "Decompress.c", "-I.", "-o", "efi.so"],
                   check=True, cwd=tmp)
    lib = c.CDLL(str(tmp / "efi.so"))
    lib.EfiGetInfo.argtypes = (c.c_void_p, c.c_size_t, c.POINTER(c.c_size_t), c.POINTER(c.c_size_t))
    lib.EfiGetInfo.restype = c.c_size_t
    lib.EfiDecompress.argtypes = (c.c_void_p, c.c_size_t) * 3
    lib.EfiDecompress.restype = c.c_size_t
    return lib


def decode(volume, lib, path):
    size, chunk, count = struct.unpack_from("<QII", volume, 8)
    require((size, chunk, count) == (256*MIB, MIB, 256), "payload geometry")
    end = 24 + 8*count
    with path.open("xb") as dest:
        for i in range(count):
            start, n = struct.unpack_from("<II", volume, 24+i*8)
            require(n >= 8 and end <= start < start+n <= len(volume), "chunk table")
            end = start+n
            data = volume[start:end]
            outsize, scratch = c.c_size_t(), c.c_size_t()
            require(lib.EfiGetInfo(data, n, c.byref(outsize), c.byref(scratch)) == 0
                    and outsize.value == chunk and 0 < scratch.value < MIB, "chunk sizes")
            out = c.create_string_buffer(chunk)
            scratchbuf = c.create_string_buffer(scratch.value)
            require(lib.EfiDecompress(data, n, out, chunk, scratchbuf, scratch.value) == 0,
                    "EFI decompression")
            dest.write(out.raw)
    require(path.stat().st_size == size, "FAT size")


def recover(archive, source, runtime):
    dest = runtime / "data.dbr"
    require(not dest.exists() and not (runtime / "inputs.json").exists(), "runtime already exists")
    volume = compressed_volume(archive)
    with tempfile.TemporaryDirectory(prefix="verified-boot-") as tmp:
        root = Path(tmp)
        fat = root / "volume.fat"
        decode(volume, decoder_from_source(source, root), fat)
        candidate = root / "scratch.img"
        subprocess.run(["mcopy", "-i", str(fat), "::/EFI/UniXNU/Payloads/scratch-data.img",
                        str(candidate)], check=True, stdin=subprocess.DEVNULL)
        require(candidate.stat().st_size == 21844144, "original seed size")
        runtime.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as out:
            out.write(candidate.read_bytes())
    print("Restored the scratch payload from the verified 8 GiB base image")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    ap.add_argument("decoder_source", type=Path)
    ap.add_argument("runtime", type=Path)
    opts = ap.parse_args()
    recover(opts.archive, opts.decoder_source, opts.runtime)
