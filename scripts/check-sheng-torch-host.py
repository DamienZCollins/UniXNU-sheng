#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the actual sheng rear torch controller and sysctls against host models."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'package'
FLAGS = ['-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
         '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-fno-omit-frame-pointer']


def runtime(tmp):
    source = (PACKAGE / 'ShengTorch.cpp').read_text()
    for name in re.findall(r'^#include <((?:IOKit|kern)/[^>]+)>', source, re.M):
        path = tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('/* provided by the synchronous test model */\n')
    exe = tmp / 'torch'
    subprocess.run([os.getenv('CXX', 'clang++'), '-std=c++17', *FLAGS, '-Wno-attributes', '-Wno-address',
                    '-I', tmp, PACKAGE / 'tests/sheng_torch_host.cpp', '-o', exe], check=True)
    subprocess.run([exe], check=True, timeout=20)


def sysctls(tmp):
    source = (PACKAGE / 'BootDiagExport.c').read_text()
    require_root = source[source.index('static int unixnu_require_root('):source.index('static int unixnu_power_mode ')]
    block = source[source.index('static int unixnu_torch SYSCTL_HANDLER_ARGS'):
                   source.index('static const char d_torch_diag[')]
    if ('unixnu_torch, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED' not in block or
            'unixnu_torch_diag, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED' not in source or
            'CTLFLAG_ANYBODY' in block):
        raise SystemExit('Unexpected torch sysctl permissions')
    code = r'''
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
struct sysctl_req { int *newptr; size_t newlen; int old,uid; char line[100]; };
#define SYSCTL_HANDLER_ARGS (void *oidp, struct sysctl_req *req)
#define SYSCTL_PROC(...) static void consume_desc(void) { (void)d_torch; }
#define SYSCTL_OUT(req, data, n) (memcpy((req)->line, data, n),0)
#define BDE_DC
#define kauth_cred_get() req->uid
#define kauth_cred_getuid(v) (v)
static int calls, target;
static int set(int value) { ++calls; target = value; return 0; }
static int get(unsigned *reason, unsigned *ma, unsigned *left) {
    *reason=0; *ma=target ? 25 : 0; *left=target ? 9000 : 0; return target;
}
static int (*sheng_torch_read)(unsigned *,unsigned *,unsigned *)=get;
static int (*sheng_torch_control)(int)=set;
static int sysctl_handle_int(void *oidp, int *value, int arg, struct sysctl_req *req) {
    req->old = *value;
    if (req->newptr) *value = *req->newptr;
    return 0;
}
''' + require_root + block.replace('#pragma unused(oidp, arg1, arg2)', '').replace('#pragma unused(arg1, arg2)', '') + r'''
int main(void) {
    consume_desc();
    int value=1;
    struct sysctl_req req={.uid=501};
    assert(!unixnu_torch(NULL,&req) && !req.old && !calls);
    req.newptr=&value;
    assert(unixnu_torch(NULL,&req)==EPERM && !calls);
    req.uid=0;
    req.newlen=8; assert(unixnu_torch(NULL,&req)==EINVAL && !calls);
    req.newlen=sizeof(int);
    value=-1; assert(unixnu_torch(NULL,&req)==EINVAL && !calls);
    value=2; assert(unixnu_torch(NULL,&req)==EINVAL && !calls);
    value=1; assert(!unixnu_torch(NULL,&req) && target==1 && calls==1);
    req.newptr=NULL; req.uid=501;
    assert(!unixnu_torch_diag(NULL,&req));
    assert(!strcmp(req.line,"version=1 state=1 reason=0 target_ma=25 left_ms=9000"));
    req.uid=0; req.newptr=&value;
    value=0; assert(!unixnu_torch(NULL,&req) && !target && calls==2);
    sheng_torch_read=NULL;
    assert(unixnu_torch(NULL,&req)==ENOTSUP && unixnu_torch_diag(NULL,&req)==ENOTSUP);
    puts("PASS torch sysctls reject nonroot writes, unsupported inputs and absent service");
}
'''
    exe = tmp / 'sysctl'
    subprocess.run([os.getenv('CC', 'clang'), '-x', 'c', '-std=c11', *FLAGS, '-o', exe, '-'],
                   text=True, input=code, check=True)
    subprocess.run([exe], check=True, timeout=10)


def references(folder):
    board = (folder / 'sm8550-xiaomi-sheng.dts').read_text()
    pmic = (folder / 'pm8550.dtsi').read_text()
    linux = (folder / 'leds-qcom-flash.c').read_text()
    led = re.search(r'&pm8550_flash\s*\{(.*?)\n\};', board, re.S)
    if not led or re.findall(r'led-sources\s*=\s*<([^>]+)>', led[1]) != ['1']:
        raise SystemExit('Expected exactly one rear flash source, hardware channel 0')
    if not all(value in led[1] for value in ('LED_COLOR_ID_WHITE', 'led-max-microamp = <400000>',
                                               'flash-max-timeout-us = <300000>')):
        raise SystemExit('Board rating mismatch')
    if not re.search(r'pm8550: pmic@1\s*\{.*?reg = <0x1 SPMI_USID>;.*?pm8550_flash: led-controller@ee00', pmic, re.S):
        raise SystemExit('Check PM8550 SID and flash peripheral')
    regs = linux.split('mvflash_4ch_regs[REG_MAX_COUNT] = {')[1].split('};')[0]
    for name, address in (('STATUS1', '06'), ('STATUS2', '07'), ('STATUS3', '09'), ('CHAN_TIMER', '3e'),
                          ('ITARGET', '42'), ('MODULE_EN', '46'), ('IRESOLUTION', '49'), ('CHAN_STROBE', '4a'),
                          ('CHAN_EN', '4e'), ('TORCH_CLAMP', 'ed')):
        if not re.search(r'\[REG_' + name + r'\]\s*=\s*REG_FIELD(?:_ID)?\(0x' + address + ',', regs):
            raise SystemExit('Unexpected PM8550 four-channel field: ' + name)
    if not re.search(r'#define TORCH_IRES_UA\s+5000\b', linux) or 'chan_id[i] = channels[i] - 1;' not in linux:
        raise SystemExit('Torch resolution or channel numbering mismatch')
    print('PASS Xiaomi single white source, 400 mA board limit and PM8550 four-channel register layout')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--references', type=Path, help='optional folder containing the two DTS inputs and Linux flash driver')
    args = parser.parse_args()
    if args.references:
        references(args.references)
    shell = ROOT / 'tools/sheng-torch/torch.sh'
    subprocess.run(['bash', '-n', shell], check=True)
    text = shell.read_text()
    commands = re.findall(r'do shell script "([^"]+)" with administrator privileges', text)
    if commands != ['/usr/sbin/sysctl -w kern.unixnu_torch=' + val for val in ('1', '0')] or text.count('do shell script') != 2:
        raise SystemExit('Unexpected torch helper command')
    if "'ShengTorch'" not in (ROOT / 'scripts/build-gop-legacy-display-27.py').read_text():
        raise SystemExit('Missing board object')
    with tempfile.TemporaryDirectory(prefix='sheng-torch-') as root:
        runtime(Path(root))
        sysctls(Path(root))
