#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check sheng's optional encoder with fake build recipes and portable host tests."""
import argparse
import ast
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import runpy
import subprocess
import sys
import tempfile
from unittest.mock import patch

import sheng_video_iris as overlay

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / 'package'
IRIS = ROOT / 'drivers/QcomIris'
MODE = 'UNIXNU_QCOM_IRIS_ENABLE_ENCODER'
DEFINE = '-DQCOM_IRIS_ENABLE_ENCODER=1'
ADAPTER = '-Dvt_host_client_open=sheng_vt_host_client_open'
CC = os.environ.get('CC', 'clang')
CXX = os.environ.get('CXX', 'clang++')
FLAGS = ['-Wall', '-Wextra', '-Werror', '-O1', '-g', '-fsanitize=address,undefined',
         '-fno-sanitize-recover=all', '-fno-omit-frame-pointer']


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def wiring(tmp):
    # Execute the actual VPU section with recording callbacks. No SDK, XNU
    # objects, tool downloads, kernel builder or device are involved.
    script = ROOT / 'scripts/build-gop-legacy-display-27.py'
    source = script.read_text()
    ast.parse(source)
    block = source[source.index('IRIS = Path('):source.index('CAM = Path(')]
    require('qcom_iris_encoder_enabled=iris_encoder' in source, 'Missing board report flag')
    recipe = tmp / 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json'
    recipe.parent.mkdir(parents=True)
    c_script = ROOT / 'scripts/build-qcom-iris.py'
    control = tmp / 'kits/sheng/ShengVideoControl.inc'
    control.parent.mkdir(parents=True)
    control.write_bytes((KIT / control.name).read_bytes())
    component = tmp / 'QcomIris'
    original = overlay.checked_sources(IRIS.resolve(), overlay.ORIGINAL)
    for name, data in original.items():
        path = component / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    linux = component / 'deps/linux/drivers/media/platform/qcom/iris/iris_vpu_buffer.c'
    linux.parent.mkdir(parents=True)
    linux.write_text('/* host fixture */')
    builds = []
    real_process = subprocess.run

    def fake_process(cmd, **kwargs):
        if cmd[0] == 'git' and 'apply' in cmd:
            return real_process(cmd, **kwargs)
        if Path(cmd[1]).name == 'fetch-sources.py':
            return subprocess.CompletedProcess(cmd, 0)
        require(cmd[0] == 'fake-cc' and '-o' in cmd, 'Unrecognized mock compiler')
        builds.append(cmd)
        Path(cmd[cmd.index('-o') + 1]).write_text('host fixture')
        return subprocess.CompletedProcess(cmd, 0, '', '')

    def check_case(value, *, pages=16384, mac=True, mismatch=False, cflag=False, cppflag=False, bad_overlay=False):
        env = dict(os.environ, QCOM_IRIS_DIR=str(component), UNIXNU_XNU_TARGET='macosx' if mac else 'iphoneos',
                   UNIXNU_IPSW_BUILD='26C5035r' if mac else '24A446')
        env.pop(MODE, None)
        if value is not None:
            env[MODE] = value
        builds.clear()
        calls = {}
        recipe.write_text(json.dumps(dict(file='startup.c', directory=str(tmp),
            arguments=['fake-cc', '-c', 'startup.c', '-o', 'startup.o'] + ([DEFINE] if cflag else []))))

        def run(cmd, **kwargs):
            if str(cmd[0]).endswith('llvm-objcopy'):
                return ''
            require(cmd[1] == c_script, 'Unexpected helper')
            require(cmd[-2:] == ['--tree', ROOT], 'Missing recipe tree')
            cmd[-1] = tmp
            with patch.object(sys, 'argv', list(map(str, cmd[1:]))), patch.object(subprocess, 'run', fake_process):
                # Keep synthetic OBJ lines out of test reports.
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    runpy.run_path(str(c_script), run_name='__main__')
            if mismatch:
                (cmd[3] / 'report.json').write_text(json.dumps({'encoder_enabled': value != '1'}))
            if bad_overlay:
                (cmd[3] / 'report.json').write_text(json.dumps({'encoder_enabled': True, 'overlay_sha256': 'bad'}))
            return out.getvalue()

        context = dict(Path=Path, os=os, json=json, require=require, run=run, ROOT=ROOT, DEVICE=ROOT,
                       board_dir=tmp, KITS=KIT, MACOS=mac, BUILD=env['UNIXNU_IPSW_BUILD'], PAGE_SIZE=pages,
                       r={'arguments': [DEFINE] if cppflag else []}, input_objects=[], llvm=tmp,
                       compile_c=lambda *a: None, compile_cpp=lambda src, dst, flags: calls.update({src.stem: (src, flags)}))
        with patch.dict(os.environ, env, clear=True):
            try:
                exec(block, context)
            except SystemExit as exc:
                require(not calls and ('encoder' in str(exc).lower()), f'Unexpected failure: {exc}')
                return False
        enabled = value == '1'
        stage = tmp / 'qcom-iris/c' / overlay.RENDERED if enabled else component
        require(len(builds) == len(list((stage / 'src').glob('*.c'))) + 1 and
                all(cmd.count(DEFINE) == int(enabled) and '-I' + str(stage / 'include') in cmd for cmd in builds), 'C flags')
        require({Path(cmd[2]) for cmd in builds} == set((stage / 'src').glob('*.c')) | {linux}, 'C source selection')
        require(set(calls) == {'VideoProbe', 'VideoToolboxProbe', 'IrisMedia', 'VtHost', 'VtParavirt'}, 'C++ units')
        for name, (src, cmd) in calls.items():
            require(src.parent == (KIT if name.startswith('Video') else stage / 'kernel'), 'C++ source ' + name)
            require(str(stage / 'include') in cmd and str(stage / 'kernel') in cmd, 'C++ includes ' + name)
            require(cmd.count(DEFINE) == int(enabled), 'C++ flags ' + name)
            require(cmd.count(ADAPTER) == int(enabled and name == 'VtParavirt'), 'Transport flags ' + name)
        return True

    for value in (None, '0', '1'):
        require(check_case(value), 'Valid mode refused')
    require(check_case(None, mac=False), 'Decoder-only iPadOS regression')
    for value in ('', ' 1', 'true', '01', '2', '-1'):
        require(not check_case(value), 'Unexpected mode accepted')
    for settings in (dict(pages=4096), dict(mac=False), dict(mismatch=True), dict(cflag=True), dict(cppflag=True),
                     dict(bad_overlay=True)):
        require(not check_case('1', **settings), f'Bad configuration accepted: {settings}')
    require(overlay.checked_sources(component, overlay.ORIGINAL) == original, 'Component modified')
    for changed in (component / 'kernel/VtHost.cpp', tmp / 'qcom-iris/c' / overlay.RENDERED / 'src/IrisCore.c', control):
        data = changed.read_bytes()
        changed.write_bytes(data + b' ')
        require(not check_case('1') and not builds, 'Changed encoder input reached the compiler')
        changed.write_bytes(data)
    require(check_case('0'), 'Rebuilding without the encoder picked up a stale overlay')
    print('PASS encoder build policy, locked source and patch selection, C/C++ flags and default decoder-only mode')


def diagnostics(tmp):
    source = (KIT / 'BootDiagExport.c').read_text()
    require('sheng_video_encoder __attribute__((weak_import))' not in source, 'Do not depend on missing weak data')
    require('unixnu_video_enc_diag, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED' in source,
            'Encoder export must be read-only')
    start = source.index('static int unixnu_video_enc_diag SYSCTL_HANDLER_ARGS')
    handler = source[start:source.index('static const char d_video_enc[]', start)]
    test = r'''
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include "ShengVideoEncoder.h"
#define BDE_DC
#define SYSCTL_HANDLER_ARGS (char *req, const volatile struct sheng_video_encoder_stats *stats)
#define sheng_video_encoder_snapshot(out) (stats ? (*(out)=*stats,1) : 0)
#define SYSCTL_OUT(req, data, len) (memcpy(req, data, len), (int)(len))
''' + handler.replace('#pragma unused(oidp, arg1, arg2)', '') + r'''
int main(void) {
    char row[160];
    const struct sheng_video_encoder_stats s={1,2,3,4,5}, max={UINT32_MAX,UINT32_MAX,UINT32_MAX,UINT32_MAX,UINT32_MAX};
    int n=unixnu_video_enc_diag(row,NULL);
    assert(!strcmp(row,"version=1 enabled=0") && n==(int)strlen(row)+1);
    n=unixnu_video_enc_diag(row,&s);
    assert(!strcmp(row,"version=1 enabled=1 starts=1 accepted=2 queued=3 errors=4 dropped=5") && n==(int)strlen(row)+1);
    n=unixnu_video_enc_diag(row,&max);
    assert(n>0 && n<160 && n==(int)strlen(row)+1 && strstr(row,"dropped=4294967295"));
}
'''
    exe = tmp / 'diag'
    subprocess.run([CC, '-x', 'c', '-std=c11', *FLAGS, '-I', KIT, '-o', exe, '-'],
                   text=True, input=test, check=True)
    subprocess.run([exe], check=True, timeout=15)
    print('PASS production read-only encoder handler, missing component and full-width counters')


def transport(tmp):
    includes = ['-I', IRIS / 'tests/vt-stub', '-I', IRIS / 'kernel']
    exe = tmp / 'transport'
    subprocess.run([CXX, '-std=c++20', *FLAGS, *includes, DEFINE,
                    KIT / 'tests/video_encoder_host.cpp', '-o', exe], check=True)
    subprocess.run([exe], check=True, timeout=15)
    # Both configurations must define the C diagnostic callback at link time.
    stub = tmp/'no-encoder.cpp'
    stub.write_text('''#include "ShengVideoEncoder.h"
#include <cassert>
extern "C" int vt_paravirt_attach(void) { return 0; }
int main() {
    sheng_video_encoder_stats value={1,2,3,4,5};
    assert(!sheng_video_encoder_snapshot(&value));
    assert(!value.starts && !value.accepted && !value.queued && !value.errors && !value.dropped);
}
''')
    subprocess.run([CXX, '-std=c++20', *FLAGS, '-I', KIT, KIT / 'VideoToolboxProbe.cpp',
                    stub, '-o', tmp/'disabled'],check=True)
    subprocess.run([tmp/'disabled'],check=True,timeout=15)
    probe = ROOT / 'tools/sheng-video'
    exe = tmp / 'acceptance'
    subprocess.run([CXX, '-std=c++17', *FLAGS, probe / 'test.cpp', '-o', exe], check=True)
    subprocess.run([exe], check=True, timeout=15)


def stack(tmp, linux, repeat):
    """Run the real host and media code with the component's simulated firmware."""
    lock = json.loads((IRIS / 'tools/source-lock.json').read_text())['linux']
    for rel, digest in lock['files'].items():
        path = linux / rel
        require(path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
                f'Missing or changed pinned Linux input: {path}')
    for mode, source in [('default', IRIS), ('encoder', overlay.prepare(IRIS, tmp / 'staged', KIT))]:
        build = tmp / mode
        build.mkdir()
        stack_case(build, linux / 'drivers/media/platform/qcom/iris', source, mode == 'encoder', repeat)


def stack_case(tmp, iris, source, enabled, repeat):
    kernel = source / 'kernel'
    checks = (IRIS / 'tests/vthost_host.cpp').read_text()
    # QcomIris 3944d59 fixed the AV1 linear output path. Its full-stack
    # fixture still expects the opposite of tests/session_host.c:322-323.
    old = 'CHECK(fw.sawUbwcProp && fw.sawFilmGrainOpsc && fw.sawSuperBlockOpsc);'
    require(checks.count(old) == 1 and
            'assert(find(out_before, HFI_PROP_UBWC_STRIDE_SCANLINE, HFI_PORT_RAW) < 0);' in
            (IRIS / 'tests/session_host.c').read_text(), 'Recheck pinned linear AV1 fixture')
    def adapt(before, after):
        nonlocal checks
        require(checks.count(before) == 1, f'Unexpected QcomIris host fixture: {before}')
        checks = checks.replace(before, after)

    adapt(old, old.replace('fw.sawUbwcProp', '!fw.sawUbwcProp'))
    print(f'{tmp.name} simulation with session_host.c linear AV1 expectation in a temporary copy')
    if enabled:
        # Only the simulated guest, VPU and allocator get the fault controls.
        adapt('        self->cv.notify_all();', '''        self->cv.notify_all();
        // The next dfrm/efrm arrives before the worker returns from replying.
        if (h.flags == FlagReply && (h.type == cc("dfin") || h.type == cc("ecfr"))) {
            for (unsigned n = 0; n < 3000 && holdFinish == h.type; ++n) IOSleep(1);
            CHECK(holdFinish != h.type);
        }''')
        adapt('return gFwThreadStop || !gFwCmdQueue.empty();',
              'return gFwThreadStop || (!stallFirmware && !gFwCmdQueue.empty());')
        adapt('    startFwThread();', '''    const auto *packet = qcom_iris_hfi_next(message, nullptr);
    if (packet && packet->type == HFI_PROP_REQUEST_SYNC_FRAME && failSync.exchange(false)) return -5;
    startFwThread();''')
        adapt('        case HFI_PROP_TOTAL_BITRATE:', '''        case HFI_PROP_RATE_CONTROL:
            rcMode = p->payload[0]; ++rcWrites; break;
        case HFI_PROP_TOTAL_PEAK_BITRATE: peakRate = p->payload[0]; break;
        case HFI_PROP_TOTAL_BITRATE:''')
        adapt('    if (!strcmp(arg, "vt-direct")', '''    if (!strcmp(arg, "vt-hevc") && disableHevc && max_len >= 4) {
        memset(ptr, 0, 4); return true;
    }
    if (!strcmp(arg, "vt-direct")''')
        stub = (IRIS / 'tests/vt-stub/IOKit/IOLib.h').read_text()
        alloc = 'static inline void *IOMalloc(size_t n) { return malloc(n ? n : 1); }'
        require(stub.count(alloc) == 1, 'Unexpected allocator stub')
        (tmp / 'IOKit').mkdir()
        (tmp / 'IOKit/IOLib.h').write_text(stub.replace(alloc, '''extern bool failVideoAlloc(size_t);
static inline void *IOMalloc(size_t n) { return failVideoAlloc(n) ? nullptr : malloc(n ? n : 1); }'''))
    else:
        # The pinned fixture only builds encoder-on. Retain all seven decode
        # cases and the original guest/firmware while omitting encoder calls.
        for start, stop in [('static void testDirectIrisEncoder()', '/* ---- Full VtHost decode test helper'),
                            ('static void testVtEncode(', 'int main(void) {'),
                            ('    /* 3a. H.264 Encode roundtrip', '    vt_host_client_close(g.host);')]:
            a, b = checks.index(start), checks.index(stop)
            require(b > a, 'Unexpected encoder test layout')
            checks = checks[:a] + checks[b:]
        adapt('    testDirectIrisEncoder();', '')
        adapt('ALL 4 DECODE + 2 ENCODE CODECS END-TO-END', 'DEFAULT ALL 4 DECODE CODECS')
    adapt('    vt_host_client_close(g.host);', '    testSheng(g);\n    vt_host_client_close(g.host);')
    (tmp / 'vthost_host.cpp').write_text(checks)
    hfi, host = source / 'src/IrisHfi.c', kernel / 'VtHost.cpp'
    if platform.machine() in ('x86_64', 'AMD64'):
        raw = hfi.read_text()
        require(raw.count('"dsb sy"') == 1, 'Unexpected ARM barrier')
        hfi = tmp / 'IrisHfi.c'
        hfi.write_text(raw.replace('"dsb sy"', '"mfence"'))
        print('Using x86 mfence for the simulated queue, no physical DMA')
    host_extra = []
    if sys.platform.startswith('linux'):
        # The stub uses pthread_t, an integer on glibc. Darwin's uint64_t
        # logging formats and strnstr are also specific to that platform.
        raw = host.read_text()
        require(raw.count('thread_t worker = nullptr;') == 1, 'Unexpected thread stub')
        host = tmp / 'VtHost.cpp'
        host.write_text(raw.replace('thread_t worker = nullptr;', 'thread_t worker = {};'))
        shim = tmp / 'bsd.h'
        shim.write_text('''#include <string.h>
static inline const char *strnstr(const char *s, const char *needle, size_t n) {
    size_t m=strlen(needle), len=strnlen(s,n);
    if (m>len) return nullptr;
    for (size_t i=0;i<=len-m;++i) if (!memcmp(s+i,needle,m)) return s+i;
    return nullptr;
}
''')
        host_extra = ['-include', shim, '-Wno-format']
    dirs = [tmp, IRIS / 'tests/vt-stub', source / 'include', source / 'src', kernel, source / 'shim', iris, KIT]
    flags = [*FLAGS, *([DEFINE] if enabled else []), '-Wno-unused-parameter', '-Wno-unused-function', '-Wno-missing-field-initializers',
             *['-I' + str(d) for d in dirs]]
    objects = []
    for src in (iris / 'iris_vpu_buffer.c', source / 'src/IrisBuffers.c', hfi, source / 'src/IrisSession.c',
                kernel / 'IrisMedia.cpp', host, KIT / 'VideoToolboxProbe.cpp', KIT / 'tests/video_encoder_stack.cpp'):
        compiler = [CC, '-std=gnu11'] if src.suffix == '.c' else [CXX, '-std=gnu++20']
        obj = tmp / (src.stem + '.o')
        subprocess.run([*compiler, *flags, *(host_extra if src == host else []), '-c', src, '-o', obj], check=True)
        objects.append(obj)
    core_test = KIT / 'tests/video_core_host.c' if enabled else IRIS / 'tests/core_host.c'
    subprocess.run([CC, '-std=gnu11', *flags, '-I', IRIS / 'tests', core_test, *objects[:4],
                    *[source / 'src' / f'Iris{name}.c' for name in ('Core', 'Vpu', 'System')],
                    '-o', tmp / 'core'], check=True)
    subprocess.run([tmp / 'core'], check=True, timeout=15)
    subprocess.run([CC, '-std=gnu11', *flags, IRIS / 'tests/session_host.c', *objects[:4],
                    '-o', tmp / 'session'], check=True)
    subprocess.run([tmp / 'session'], check=True, timeout=15)
    exe = tmp / 'stack'
    subprocess.run([CXX, '-fsanitize=address,undefined', '-pthread', *objects, '-o', exe], check=True)
    for index in range(repeat):
        if repeat > 1:
            print(f'{tmp.name} host simulation {index + 1}/{repeat}', flush=True)
        subprocess.run([exe], cwd=tmp, check=True, timeout=60)
    if not enabled:
        require(plistlib.loads((tmp / 'encs.plist').read_bytes()) == [], 'Default encoder list is not empty')
        return
    subprocess.run([exe, '--no-hevc'], cwd=tmp, check=True, timeout=15)
    caps = plistlib.loads((tmp / 'dcap.plist').read_bytes())
    limits = dict(VTIsHardwareAccelerated=True, VTMaxDecodeLevel=150, VTMaxPlaybackLevel=150)
    require(caps == dict(VTSupportedProfiles=[1, 2], VTPerProfileSupport={'1': limits, '2': limits}), 'HEVC dcap')
    props = plistlib.loads((tmp / 'esup.plist').read_bytes())
    for name in ('RealTime', 'AllowFrameReordering', 'ExpectedFrameRate', 'AverageBitRate', 'ConstantBitRate',
                 'MaxKeyFrameInterval'):
        kind = 'Boolean' if name in ('RealTime', 'AllowFrameReordering') else 'Number'
        require(props.get(name) == dict(PropertyType=kind, ReadWriteStatus='ReadWrite'), 'Unsupported ' + name)
    require(len(props) == 7 and props['UsingHardwareAcceleratedVideoEncoder']['ReadWriteStatus'] == 'ReadOnly',
            'Unexpected encoder properties')
    print('PASS independent binary plist checks for HEVC Main/Main 10 dcap and six advertised controls')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stack', type=Path, metavar='LINUX', help='pinned QcomIris deps/linux directory, no downloads')
    parser.add_argument('--repeat', type=int, default=1, help='run each compiled stack simulation N times')
    args = parser.parse_args()
    if args.repeat < 1 or (args.repeat != 1 and not args.stack):
        parser.error('--repeat requires --stack and a positive count')
    with tempfile.TemporaryDirectory(prefix='sheng-encoder-') as folder:
        tmp = Path(folder).resolve()
        wiring(tmp)
        diagnostics(tmp)
        transport(tmp)
        if args.stack:
            stack(tmp, args.stack.resolve(), args.repeat)


if __name__ == '__main__':
    main()
