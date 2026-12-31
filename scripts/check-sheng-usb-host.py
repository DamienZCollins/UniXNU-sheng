#!/usr/bin/env python3
"""Exercise the selected sheng USB component and actual DP lane return logic on a host."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from unittest.mock import patch as env_patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root/'scripts'))
from sheng_usb_phy import stage_phy

component = root / 'drivers/QcomDwc3'
patch = root / 'package/usb/restore-usb3.patch'


def function(source, name):
    start = source.index(name)
    depth, end = 1, source.index('{', start)+1
    while depth:
        depth += (source[end]=='{') - (source[end]=='}')
        end += 1
    return source[start:end]


def vote_test(source, work):
    # Use the generated transaction body, not just the upstream plan.
    program = r'''
#include "QcomDwc3Sleep.h"
#include <cassert>
static bool gRscReady = true;
static struct { unsigned va; } gRsc = {1};
static qcom_dwc3_sleep_state gSleepState = {};
enum RpmhSendRc { kRpmhOk, kRpmhPreFail, kRpmhTimeout };
static unsigned writes, value;
static bool fail;
static RpmhSendRc sendOneRpmhLocked(unsigned address, unsigned data) {
    assert(address==42); ++writes; value=data;
    return fail ? kRpmhTimeout : kRpmhOk;
}
''' + function(source, 'RpmhSendRc sendRpmhPairsUnderSmmu(') + r'''
int main() {
    qcom_dwc3_rpmh_pair sleep[2]={{42,0x40000000u},{78,0}};
    qcom_dwc3_rpmh_pair wake[2]={{78,3},{42,0x60000110u}};
    unsigned sent=1;
    assert(sendRpmhPairsUnderSmmu(sleep,2,&sent)==kRpmhPreFail && !sent && !writes);
    gSleepState.xo_addr=78; gSleepState.sn2_addr=42;
    gSleepState.rails_saved=1; gSleepState.sn2_active_cmd=wake[1].value;
    assert(sendRpmhPairsUnderSmmu(sleep,2,&sent)==kRpmhOk && sent==2 && writes==1 && value==sleep[0].value);
    assert(sendRpmhPairsUnderSmmu(wake,2,&sent)==kRpmhOk && sent==2 && writes==2 && value==wake[1].value);
    fail=true;
    assert(sendRpmhPairsUnderSmmu(wake,2,&sent)==kRpmhTimeout && sent==1 && writes==3);
    assert(sendRpmhPairsUnderSmmu(sleep,2,&sent)==kRpmhTimeout && !sent && writes==4);
    for (unsigned i=0;i<128;++i) if (i!=42 && i!=78) {
        sleep[0].address=i;
        assert(sendRpmhPairsUnderSmmu(sleep,2,&sent)==kRpmhPreFail && !sent && writes==4);
    }
    gSleepState.sn2_addr=78;
    assert(sendRpmhPairsUnderSmmu(wake,2,&sent)==kRpmhPreFail && !sent && writes==4);
}
'''
    exe = work / 'vote-test'
    subprocess.run([os.environ.get('CXX','c++'), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                    '-fsanitize=address,undefined', '-I',component,'-x','c++','-', '-o',exe],
                   input=program, text=True, check=True)
    subprocess.run([exe], check=True, timeout=10)
    print('PASS board sleep and rollback affect SN2 only, preserving the shared XO vote')


def test():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        config = work / 'test.gitconfig'
        config.write_text('[core]\n\tautocrlf = true\n')
        with env_patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config)):
            staged = stage_phy(component, patch, work)
        normalized = staged.read_bytes()
        assert b'\r' not in normalized
        assert stage_phy(component, patch, work).read_bytes() == normalized
        source = normalized.decode('utf-8')
        vote_test(source, work)
        assert 'native_usb_stats[34] = reverse;' in source
        assert 'restoreUsb3Phy(reverse);' in source
        assert 'qcom_dwc3_sleep_quiesce(void)' in source
        bad = work / 'unexpected'
        bad.mkdir()
        (bad/'QcomDwc3.cpp').write_text(source)
        for src, target in ((component, component), (bad,work)):
            try:
                stage_phy(src,patch,target)
            except ValueError:
                continue
            raise AssertionError('Accepted an unsafe patch input or destination')
        names = ('void selectUtmiClock() {', 'void selectPipeClock() {', 'bool superSpeedInit(bool hostMode = false) {',
                 'void restoreUsb3Phy(', 'void setCoreRole(int role) {', 'void followOrientation(bool hostMode) {',
                 'extern "C" int qcom_qmp_set_dp_mode(')
        (work/'phy-mode.inc').write_text('\n'.join(function(source, n) for n in names))
        for src in [root/'package/tests/sheng_usb_phy_host.cpp',
                    *[component/'tests'/f'{name}_host.cpp' for name in ('usb_host_guard','ucsi','dwc3_sleep')]]:
            exe = work/src.stem
            subprocess.run([os.environ.get('CXX','c++'), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                            '-Wno-unused-function', '-O1', '-g', '-fsanitize=address,undefined',
                            '-fno-sanitize-recover=all', '-I', component, '-I', work, src, '-o', exe], check=True)
            subprocess.run([exe], check=True, timeout=30)


if __name__ == '__main__':
    test()
