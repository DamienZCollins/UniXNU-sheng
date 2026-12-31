#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run synthetic camera, UVC, lens and board-gate tests without opening any device."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from sheng_camera_overlay import PKG, prepare

ROOT = PKG.parent
CAM = ROOT / "drivers/QcomCamera"
TESTS = PKG / "tests"
CC = os.environ.get("CC", "clang")
CXX = os.environ.get("CXX", "clang++")
FLAGS = ["-O1", "-g", "-Wall", "-Wextra", "-Wshadow", "-Werror", "-Wno-attributes",
         "-fsanitize=address,undefined", "-fno-omit-frame-pointer", f"-I{PKG}",
         f"-I{CAM}/include", f"-I{CAM}/kernel", f"-I{CAM}/src"]
STRICT = ["-Wconversion", "-Wsign-conversion"]


def run(*args, cwd=None):
    subprocess.run(args, check=True, cwd=cwd)


def arm_syntax(tmp, staged):
    # Keep this separate from the host model's mock SDK and from Mac PAC/link checks.
    include = tmp / "freestanding"
    (include / "pexpert").mkdir(parents=True)
    (include / "stdlib.h").write_text("#pragma once\n#include <stddef.h>\n")
    (include / "string.h").write_text(
        '#pragma once\n#include <stddef.h>\nextern "C" void *memset(void *, int, size_t);\n'
        'extern "C" void *memcpy(void *, const void *, size_t);\nextern "C" size_t strlen(const char *);\n')
    (include / "pexpert/pexpert.h").write_text(
        "#pragma once\n#include <kern/sched_prim.h>\n#define KERN_SUCCESS 0\n"
        "extern int kernel_thread_start(thread_continue_t, void *, thread_t *);\n"
        "extern void thread_deallocate(thread_t);\nextern int thread_terminate(thread_t);\n"
        "extern bool PE_parse_boot_argn(const char *, void *, int);\n")
    flags = ["-target", "arm64e-apple-macos27.0", "-mkernel", "-ffreestanding", "-fno-builtin",
             "-mgeneral-regs-only", "-DXNU_TARGET_OS_OSX=1", "-Werror", "-Wall", "-Wextra", "-fsyntax-only",
             f"-I{include}", f"-I{PKG}", f"-I{CAM}/kernel", f"-I{CAM}/include", f"-I{CAM}/src",
             f"-I{CAM}/tests/kernel-stub"]
    run(CC, "-std=c11", *flags, *(staged.get(p.name, p) for p in (CAM / "src").glob("*.c")), cwd=tmp)
    run(CXX, "-std=gnu++2b", "-fno-exceptions", "-fno-rtti", *flags, staged["QcomCameraDarwin.cpp"],
        PKG / "CameraProbe.cpp", cwd=tmp)
    print("PASS arm64e syntax with mock kernel headers: C core, staged bridge and CameraProbe", flush=True)


def uvc_stubs(tmp):
    # Compile actual controller overrides against the exact fixture signatures.
    # The host model has neither XNU vtables nor PAC. Those remain a Mac check.
    for name in ("CameraProbe.cpp", "ShengVirtualUvc.cpp"):
        for header in re.findall(r"^#include <((?:IOKit|libkern|kern|pexpert)/[^>]+)>",
                                 (PKG / name).read_text(), re.M):
            path = tmp / header
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("#pragma once\n")
    abi = json.loads((ROOT / "scripts/usb-uvc-26C5035r.json").read_text())
    lines = []
    for section in ("controller", "port"):
        cls = abi[section]
        lines.append(f"class {cls['class']} : public IOService {{ public:")
        for slot, name in cls["macros"].items():
            method = cls["methods"][slot]
            ret = method["returns"]
            qualifier = " const" if method.get("const") else ""
            body = "{}" if ret == "void" else "{ return {}; }"
            lines.append(f" virtual {ret} {name}({method['parameters']}){qualifier} {body}")
        lines.append("};")
    (tmp / "OriginalUsbUvcABI.h").write_text("\n".join(lines) + "\n")


def check_wiring():
    build = (ROOT / "scripts/build-gop-legacy-display-27.py").read_text()
    assert "use_sheng_uvc = MACOS and BUILD == '26C5035r'" in build
    assert "['--sheng-uvc'] if use_sheng_uvc else []" in build
    assert "CAM_OUT / 'c/QcomCameraDarwin.cpp' if use_sheng_uvc else CAM / 'kernel/QcomCameraDarwin.cpp'" in build
    assert "compile_cpp(cam_source," in build and "compile_cpp(KITS / 'CameraProbe.cpp'," in build
    torch = (PKG / "ShengTorch.cpp").read_text()
    sleep = (PKG / "ShengSleep.cpp").read_text()
    assert torch.index("!sheng_camera_torch_acquire()") < torch.index("!torch.start(")
    assert "if (torchHeld && !torch.state())" in torch and "sheng_camera_torch_release();" in torch
    assert sleep.index("!sheng_camera_pm_acquire()") < sleep.index("= qcom_dwc3_sleep_quiesce()")
    assert sleep.index("qcom_dwc3_sleep_wake() >= 0") < sleep.index("sheng_camera_pm_release();")
    assert "sheng_uvc_report(row, sizeof row)" in (PKG / "BootDiagExport.c").read_text()
    assert "sheng_led_should_light(mode, mic || camera, sleeping)" in (PKG / "ShengLed.cpp").read_text()
    print("PASS camera bridge, PM, torch, privacy LED and diagnostics wiring", flush=True)


def check(tmp, syntax):
    check_wiring()
    staged, sources = prepare(CAM, tmp)
    assert PKG / "ShengCameraBridge.inc" in sources
    if syntax:
        arm_syntax(tmp, staged)
    # No read from the real board. Only temporary copies are modified.
    mismatch = tmp / "mismatch"
    for src in sources:
        if CAM in src.parents:
            dest = mismatch / src.relative_to(CAM)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.read_bytes())
    (mismatch / "src/QcomCamIsp.c").write_text("changed")
    try:
        prepare(mismatch, tmp / "rejected")
    except ValueError as error:
        assert "Unrecognized QcomCamera" in str(error)
    else:
        raise AssertionError("Source drift was accepted")
    assert not (tmp / "rejected").exists()

    def test(name, *files, flags=(), cc=False):
        exe = tmp / name
        driver = [CC, "-std=c11"] if cc else [CXX, "-std=c++20"]
        run(*driver, *flags, *FLAGS, *files, "-o", exe)
        run(exe, cwd=tmp)

    test("uvc", TESTS / "sheng_uvc_host.cpp", flags=STRICT)
    test("focus", TESTS / "sheng_camera_focus_host.cpp", flags=STRICT)
    test("chroma", TESTS / "sheng_camera_chroma_host.c", flags=[*STRICT, f"-I{tmp}"], cc=True)
    objects = []
    for src in sorted((CAM / "src").glob("*.c")):
        obj = tmp / (src.stem + ".o")
        run(CC, "-std=c11", *FLAGS, *STRICT, "-c", staged.get(src.name, src), "-o", obj)
        objects.append(obj)
    for stem in ("hw", "cci", "csiphy", "csid_vfe", "sensor", "isp", "pipeline"):
        name = f"cam_{stem}_host"
        test(name, CAM / "tests" / (name + ".c"), *objects, cc=True, flags=STRICT)
    stub = [f"-I{CAM}/tests/kernel-stub", f"-I{CAM}/tests", f"-I{tmp}", "-DQCOM_CAM_HOST_STUB"]
    test("darwin_baseline", CAM / "kernel/QcomCameraDarwin.cpp", CAM / "tests/cam_darwin_host.cpp",
         *objects, flags=stub)
    test("darwin", TESTS / "sheng_camera_bridge_host.cpp", *objects, flags=stub)
    # Replay a complete CSID edge during conversion. The real ISR gives
    # the slot being read back to DMA at the midpoint of the YUY2 loop.
    isp = staged['QcomCamIsp.c'].read_text()
    idx = isp.index('int qcom_cam_debayer_raw10_to_yuy2(')
    loop = 'for (uint32_t dy = 0; dy < dst_h; dy++) {'
    assert isp[idx:].count(loop) == 1
    interleaved = tmp / 'crossed-frame.c'
    interleaved.write_text('extern void rotateDmaDuringConversion(void);\n' + isp[:idx] +
        isp[idx:].replace(loop, loop + '\n        if (dy==dst_h/2U) rotateDmaDuringConversion();'))
    irq_isp = tmp / 'crossed-frame.o'
    run(CC, '-std=c11', *FLAGS, *STRICT, '-c', interleaved, '-o', irq_isp)
    test('irq-during-debayer', TESTS / 'sheng_camera_bridge_host.cpp',
         *[irq_isp if x.name=='QcomCamIsp.o' else x for x in objects], flags=[*stub, '-DSHENG_INJECT_DMA'])
    print('PASS reject mixed front and rear DMA frames, recover on the next stable frame')
    uvc_stubs(tmp)
    test("stream", TESTS / "sheng_camera_uvc_host.cpp",
         flags=[f"-I{tmp}", "-DXNU_TARGET_OS_OSX=1", *STRICT, "-Wno-pointer-bool-conversion", "-pthread"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm64e-syntax", action="store_true", help="Also run Clang -fsyntax-only with mock headers")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="sheng-camera-") as temp:
        check(Path(temp), args.arm64e_syntax)
    print("PASS sheng camera host checks (synthetic buffers and mocked I/O only)")
