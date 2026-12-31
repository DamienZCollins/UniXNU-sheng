#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Test the real stand-alone and bundled display agent with simulated macOS APIs."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / 'tools/sheng-rotation'
service = (ROOT / 'package/ShengAlsHidService.cpp').read_text()
startup = service[service.index('bool handleStart('):service.index('void handleStop(')]
assert 'setProperty(SHENG_WARMTH_STATUS_KEY, 101ULL, 32)' in startup, 'Desk must see warmth before the first request'
menu = (ROOT / 'tools/sheng-desk/ShengDisplay.m').read_text(encoding='utf-8')
for status in (10, 11):
    assert f'!ambient && child.terminationStatus == {status}' in menu
assert (menu.index('self.rotateItem.state = NSControlStateValueOff') <
        menu.index('child.terminationReason != NSTaskTerminationReasonExit') < menu.index('child.terminationStatus == 10'))

# No display, private framework or registry access. Use real POSIX file locks
# under a unique temporary directory. The macOS calls are confined to this TU.
STUB = r'''
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#include <dlfcn.h>
#include "ShengRotation.h"

typedef int CGError;
typedef unsigned CGDirectDisplayID, io_service_t;
typedef const void *CFTypeRef, *CFDictionaryRef, *CFNumberRef, *CFMutableDictionaryRef;
typedef const char *CFStringRef;
typedef int kern_return_t;
enum { kIOMainPortDefault=0, kCGErrorSuccess=0, IO_OBJECT_NULL=0, KERN_SUCCESS=0, kCFNumberSInt64Type=4,
       kCFNumberIntType=8 };
#ifndef __APPLE__
#define CLOCK_UPTIME_RAW 0
#endif
#define kCFBooleanTrue ((const void *)1)
#define kCFBooleanFalse ((const void *)2)
#define CFSTR(x) (x)
#define kCGSessionUserIDKey "uid"
#define kCGSessionOnConsoleKey "console"
#define kCGSessionLoginDoneKey "login"
#define os_log_error(...) ((void)0)
static int console=1, logged=1, locked, mirror, asleep, changed, ambient, registry, parent=45;
static int cover, coverAttached, coverInput=1, setting, shown=90, latches=10;
enum { Normal, Lost, Intermittent, Unstable, Refused, Restored, TurnedBack, Manual, LateFrame, MissingFrame };
static int scenario, noReply, sensor, noLatch;
static void advance(void);
static int64_t uid=501, property;
static const char *directory;
static int64_t test_time;
static size_t test_confstr(int ignored, char *buf, size_t cap) {
    if (!directory) return 0;
    return (size_t)snprintf(buf,cap,"%s",directory)+1;
}
#ifdef _CS_DARWIN_USER_TEMP_DIR
#undef _CS_DARWIN_USER_TEMP_DIR
#endif
#define _CS_DARWIN_USER_TEMP_DIR 1
#define confstr test_confstr
static uid_t actual_user;
#define getuid() 501u
#define geteuid() 501u
#define getppid() parent
#include <sys/stat.h>
static int test_stat(int fd,struct stat *st) {
    int r=fstat(fd,st);
    if (!r && st->st_uid==actual_user) st->st_uid=501;
    return r;
}
#define fstat test_stat
static void CFRelease(CFTypeRef o) {}
static int CFGetTypeID(CFTypeRef o) {return 4;}
static int CFNumberGetTypeID(void) {return 4;}
static int CFNumberGetValue(CFNumberRef v,int type,void *out) {
    if (!v) return 0;
    *(int64_t *)out=*(const int64_t *)v;
    return 1;
}
static CFNumberRef CFNumberCreate(void *a,int type,const void *value) {
    setting=*(const int *)value;
    return &setting;
}
static CFDictionaryRef CGSessionCopyCurrentDictionary(void) {return &uid;}
static CFTypeRef CFDictionaryGetValue(CFDictionaryRef d,CFStringRef key) {
    if (!strcmp(key,"uid")) return &uid;
    int yes=!strcmp(key,"console")?console:!strcmp(key,"login")?logged:locked;
    return yes?kCFBooleanTrue:kCFBooleanFalse;
}
static CGError CGGetOnlineDisplayList(unsigned max,CGDirectDisplayID *ids,uint32_t *n) {
    ids[0]=12;*n=1;return 0;
}
static int CGDisplayIsBuiltin(unsigned d) {return d==12;}
static int CGDisplayIsActive(unsigned d) {return 1;}
static int CGDisplayIsOnline(unsigned d) {return 1;}
static int CGDisplayIsAsleep(unsigned d) {return asleep;}
static int CGDisplayIsInMirrorSet(unsigned d) {return mirror;}
static double CGDisplayRotation(unsigned d) {return shown;}
static unsigned CGDisplayVendorNumber(unsigned d) {return 1;}
static unsigned CGDisplayModelNumber(unsigned d) {return 2;}
static int rotate(unsigned d,uint32_t value) {
    assert(d==12);
    ++changed;
    if (scenario==Refused || scenario==TurnedBack) return 1;
    if (scenario==Restored && changed==1) return 0; /* accepted, never shown */
    shown=scenario==Manual ? 180 : (int)value;
    return 0;
}
static void *load(const char *path,int flags) {return &setting;}
static void *resolve(void *handle,const char *name) {return (void *)rotate;}
#define dlopen load
#define dlsym resolve
#define dlclose(handle) ((void)0)
static CFMutableDictionaryRef IOServiceMatching(const char *key) {return key;}
static io_service_t IOServiceGetMatchingService(int port,CFMutableDictionaryRef dict) {
    return !strcmp((const char *)dict,"ShengKeyboardCover") ? cover : 23;
}
static void IOObjectRelease(io_service_t o) {}
static CFTypeRef IORegistryEntryCreateCFProperty(io_service_t s,CFStringRef key,void *a,int opts) {
    if (!strcmp(key,"ShengCoverAttached")) return coverAttached<0?NULL:coverAttached?kCFBooleanTrue:kCFBooleanFalse;
    if (!strcmp(key,"ShengCoverInputEnabled")) return coverInput<0?NULL:coverInput?kCFBooleanTrue:kCFBooleanFalse;
    property=!strcmp(key,SHENG_ROTATION_SHOWN_KEY)?shown:!strcmp(key,SHENG_ROTATION_LATCH_KEY)?(noLatch?0:++latches):
             !strcmp(key,SHENG_ORIENTATION_KEY)?sensor:0;
    return &property;
}
static int IORegistryEntrySetCFProperty(io_service_t s,CFStringRef key,CFNumberRef value) {
    ++registry;
    if (noReply && !strcmp(key,SHENG_ROTATION_KEY)) return 1;
    if (!strcmp(key,SHENG_AMBIENT_KEY)) ambient=*(const int *)value;
    return 0;
}
static uint64_t test_clock(int clock) {return (uint64_t)test_time;}
static int test_sleep(const struct timespec *delay,struct timespec *left) {
    test_time+=delay->tv_sec*1000000000ll+delay->tv_nsec;
    advance();
    return 0;
}
#define clock_gettime_nsec_np test_clock
#define nanosleep test_sleep
#define main agent_main
#include "sheng-rotated.c"
#undef main

static void advance(void) {
    const uint64_t ms=now_ms();
    if (ms>=27000u) stopping=1;
    if (scenario==Intermittent) {
        noReply=ms<3000u || ms>=4500u;
        mirror=ms>=7500u && ms<12000u;
        asleep=ms>=12000u && ms<16500u;
        locked=ms>=16500u && ms<21000u;
        console=ms<21000u || ms>=24000u;
    }
    if (scenario==TurnedBack && ms>=2500u) sensor=0;
    noLatch=scenario==MissingFrame || (scenario==LateFrame && ms<2500u);
}

static int automatic(int which) {
    Agent a={23,12,rotate,0,-1};
    scenario=which;
    test_time=stopping=changed=shown=0;
    cover=11; coverAttached=0;
    sensor=which==Unstable ? SHENG_ROTATION_UNKNOWN : which>=Refused ? 90 : 0;
    noReply=which==Lost;
    advance();
    int status=run(&a,0,0,SR_UNKNOWN);
    release_lease(&a);
    stopping=noReply=scenario=0;
    if (status) assert(now_ms()>=SHENG_ROTATION_LEASE_MS && now_ms()<10000u);
    else assert(now_ms()>=27000u);
    return status;
}

int main(int argc,char **argv) {
    assert(argc==2);
    (void)parent;
    actual_user=(uid_t)strtoul(getenv("TEST_UID"),NULL,10);
    directory=NULL; assert(user_lock(0)<0);
    directory="relative"; assert(user_lock(0)<0);
    directory=argv[1];
    int r=user_lock(0), t=user_lock(1);
    assert(r>=0 && t>=0 && user_lock(0)<0 && user_lock(1)<0);
    close(t); close(r);
    assert(chdir(directory)==0);
    const char *path="org.unixnu.sheng-rotate.lock";
    assert(chmod(path,0666)==0 && user_lock(0)<0);
    assert(chmod(path,0600)==0 && link(path,"other")==0 && user_lock(0)<0);
    assert(unlink(path)==0 && symlink("other",path)==0 && user_lock(0)<0);
    assert(unlink(path)==0 && unlink("other")==0);
    assert(mkfifo(path,0600)==0 && user_lock(0)<0 && unlink(path)==0);
    assert(available(12) && !available(42));
    console=0; assert(!on_console()); console=1;
    logged=0; assert(!on_console()); logged=1;
    uid=502; assert(!on_console()); uid=501;
    locked=1; assert(!available(12)); locked=0;
    mirror=1; assert(!available(12)); mirror=0;
    asleep=1; assert(!available(12)); asleep=0;
    assert(cover_state()==SR_DETACHED);
    cover=11; coverAttached=1; assert(cover_state()==SR_ATTACHED);
    coverInput=0; assert(cover_state()==SR_DETACHED);
    coverInput=-1; assert(cover_state()==SR_ATTACHED);
    coverAttached=-1; assert(cover_state()==SR_UNKNOWN);
    cover=0; assert(cover_state()==SR_UNKNOWN);
    char *reset[]={"agent","--set","0",NULL};
#ifdef SHENG_DESK_CHILD
    char *portrait[]={"agent","--set","90",NULL}, *warm[]={"agent","--warm","5",NULL};
    assert(agent_main(3,portrait)==2 && agent_main(3,warm)==2 && !registry);
    parent=1; assert(agent_main(3,reset)==1 && !registry);
    parent=45; locked=1; assert(agent_main(3,reset)==1 && !registry); locked=0;
#endif
    assert(agent_main(3,reset)==0 && changed==1 && shown==0);
    assert(agent_main(3,reset)==3 && changed==1);
    Agent a={23,12,rotate,0,-1};
#ifdef SHENG_DESK_CHILD
    parent=46; assert(!running() && !request(&a,90) && !ambient_command(a.service,2)); parent=45;
#endif
    assert(running() && ambient_command(a.service,2) && ambient==2);
    stop_agent(SIGTERM);
    assert(!request(&a,90) && !ambient_command(a.service,1) && ambient_command(a.service,0));
    assert(ambient==0 && changed==1);
#ifdef SHENG_DESK_CHILD
    const int outage=10, blocked=11;
    assert(automatic(LateFrame)==0 && changed==1 && shown==90);
    assert(automatic(MissingFrame)==blocked && !changed);
#else
    const int outage=0, blocked=0;
#endif
    assert(automatic(Lost)==outage && !changed);
    assert(automatic(Intermittent)==0 && !changed);
    assert(automatic(Unstable)==0 && !changed);
    assert(automatic(Refused)==blocked && changed==1);
    assert(automatic(Restored)==blocked && changed==2);
    assert(automatic(TurnedBack)==0 && changed==1);
    assert(automatic(Manual)==0 && changed==1 && shown==180);
    puts("PASS display helper locks, owner/session gates, reset, rotation failures and passive waits");
    return 0;
}
'''

with tempfile.TemporaryDirectory(prefix='sheng-display-child-') as folder:
    path = Path(folder)
    for name in ['CoreFoundation/CoreFoundation.h', 'CoreGraphics/CoreGraphics.h', 'IOKit/IOKitLib.h', 'os/log.h']:
        stub = path / name
        stub.parent.mkdir(exist_ok=True)
        stub.write_text('/* provided in the test fixture */\n')
    for mode in ('standalone', 'child'):
        case = path / mode
        case.mkdir()
        exe = path / (mode + '-test')
        flags = ['-DSHENG_DESK_CHILD=1'] if mode == 'child' else []
        subprocess.run([os.environ.get('CC', 'cc'), '-x', 'c', '-std=c11', '-D_DARWIN_C_SOURCE', '-D_DEFAULT_SOURCE',
                        '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-O1', '-g', *flags,
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I', path,
                        '-I', ROOT / 'package', '-I', AGENT, '-o', exe, '-'], input=STUB, text=True, check=True)
        result = subprocess.run([exe, case], env=dict(os.environ, TEST_UID=str(os.getuid())),
                                capture_output=True, text=True, timeout=15)
        if result.returncode or result.stderr.count('Cannot acquire the per-user display control lock.') != 1:
            raise SystemExit(f'{mode} lock simulation failed: {result.stdout} {result.stderr}')
        print(mode, result.stdout.strip())
