#!/usr/bin/env python3
"""Run production sleep, USB, camera and wireless history handlers against typed host fixtures."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

KIT = Path(__file__).resolve().parents[1]/'package'
SOURCE = (KIT/'BootDiagExport.c').read_text()


def handler(name):
    start = re.search(r'static int ' + re.escape(name) + r'\b', SOURCE).start()
    code = SOURCE[start:SOURCE.index('\n}', start) + 2]
    return re.sub(r'#pragma unused[^\n]*\n','',code)+'\n'


code = r'''
#include <stdint.h>
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "WifiJoinHistory.h"
#define BDE_DC
#define SYSCTL_HANDLER_ARGS (void *oidp, struct sysctl_req *req)
#define kauth_cred_get() req->uid
#define kauth_cred_getuid(v) (v)
struct sysctl_req { int uid; const int *newptr; char row[6000]; size_t count; };
static int capture(struct sysctl_req *req, const char *data, size_t n) {
    assert(n && n<=sizeof req->row && data[n-1]==0 && strlen(data)==n-1);
    memcpy(req->row,data,n); req->count=n; return 0;
}
#define SYSCTL_OUT(r,d,n) capture(r,d,n)
static int sysctl_handle_int(void *oid, int *v, int arg, struct sysctl_req *r) {
    if(r->newptr) *v = *r->newptr;
    return 0;
}
static int writes, timed, fault, allocations, failAt;
static int sleep_timer(void){return timed;}
static int set_psci(int set, uint32_t value) { writes+=set; return 0; }
static int fill_sleep(char *out,unsigned cap) {
    if(fault) return fault;
    return snprintf(out,cap,"sleep-version=1");
}
static size_t fill_uvc(char *out,size_t cap) {
    if(fault) return (size_t)fault;
    return (size_t)snprintf(out,cap,"stage=0");
}
static void *IOMallocData(size_t n) {
    if (failAt==allocations+1) return NULL;
    ++allocations; return malloc(n);
}
static void IOFreeData(void *p,size_t n) { assert(allocations>0); --allocations; free(p); }
static int (*timer_fn)(void)=sleep_timer,(*ctrl_fn)(int,uint32_t)=set_psci;
static size_t (*uvc_fn)(char *, size_t)=fill_uvc;
static int (*sleep_fn)(char *,unsigned)=fill_sleep;
static struct sheng_join_history storage, *timeline=&storage;
static volatile uint32_t usb[7], *stats=usb;
#define sheng_sleep_timer_active (*timer_fn)
#define armcpu_sleep_psci_control (*ctrl_fn)
#define sheng_uvc_report (*uvc_fn)
#define sheng_sleep_diag (*sleep_fn)
#define qcom_dwc3_sleep_stats (*((volatile uint32_t (*)[7])stats))
#define native_wifi_joins (*timeline)
static volatile uint32_t mode, *store_mode=&mode;
static volatile uint64_t errors, *io_errors=&errors;
#define native_data_persist_state (*store_mode)
#define native_data_persist_errors (*io_errors)
static void store_snapshot(uint32_t *out) { out[0]=1; out[1]=0; out[2]=2; out[3]=1; }
static void (*store_reader)(uint32_t *)=store_snapshot;
#define native_aks_store_snapshot (*store_reader)
static size_t (*pen_reader)(char *,size_t)=fill_uvc;
#define sheng_pen_diag_format (*pen_reader)
#define sheng_thermal_summary (*pen_reader)
static size_t report(char *row,size_t cap) {
    assert(cap==4096u);
    if (fault) return (size_t)fault;
    memset(row,'s',cap-2u);
    row[cap-2u]=0;
    return cap-2u;
}
static size_t (*report_reader)(char *,size_t)=report;
#define sheng_dp_format_report (*report_reader)
'''
for name in ('unixnu_require_root','unixnu_sleep_diag','unixnu_sleep_psci','unixnu_camera_diag',
             'unixnu_usb_sleep','unixnu_wifi_joins','unixnu_aks_store','unixnu_data_store','unixnu_pen_diag',
             'unixnu_soc_thermal','unixnu_dp_status'):
    code += handler(name)
    if name not in ('unixnu_require_root','unixnu_sleep_psci'):
        assert name+', CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED' in SOURCE
code += r'''
int main(void) {
    struct sysctl_req r={.uid=501};
    assert(!unixnu_dp_status(NULL,&r) && r.count==4095u && !allocations);
    fault=4095;
    assert(unixnu_dp_status(NULL,&r)==EOVERFLOW && !allocations);
    fault=4096;
    assert(unixnu_dp_status(NULL,&r)==EOVERFLOW && !allocations);
    report_reader=NULL;
    assert(unixnu_dp_status(NULL,&r)==ENOTSUP && !allocations);
    fault=0;
    for (mode=0;mode<8;mode++) {
        errors=mode==5 ? UINT64_MAX : 0;
        char expected[50];
        snprintf(expected,sizeof expected,"version=1 state=%u fault=%u",mode,mode==5 ? 1u:0u);
        assert(!unixnu_data_store(NULL,&r) && !strcmp(r.row,expected));
    }
    assert(unixnu_data_store(NULL,&r)==EBUSY);
    mode=2; errors=1;
    assert(!unixnu_data_store(NULL,&r) && strstr(r.row,"fault=1"));
    store_mode=NULL;
    assert(unixnu_data_store(NULL,&r)==ENOTSUP);
    assert(!unixnu_aks_store(NULL,&r) && !strcmp(r.row,"version=1 policy=1 data=0 load=2 sources=1"));
    store_reader=NULL;
    assert(unixnu_aks_store(NULL,&r)==ENOTSUP);
    assert(!unixnu_pen_diag(NULL,&r) && !strcmp(r.row,"stage=0"));
    assert(!unixnu_soc_thermal(NULL,&r) && !strcmp(r.row,"stage=0"));
    fault=384;
    assert(unixnu_pen_diag(NULL,&r)==EOVERFLOW);
    assert(unixnu_soc_thermal(NULL,&r)==EOVERFLOW);
    pen_reader=NULL; fault=0;
    assert(unixnu_pen_diag(NULL,&r)==ENOTSUP);
    assert(unixnu_soc_thermal(NULL,&r)==ENOTSUP);
    assert(!unixnu_sleep_diag(NULL,&r) && !strcmp(r.row,"sleep-version=1"));
    assert(!unixnu_camera_diag(NULL,&r) && !strcmp(r.row,"stage=0"));
    fault=900;
    assert(unixnu_sleep_diag(NULL,&r)==EIO && unixnu_camera_diag(NULL,&r)==EIO);
    fault=-1;
    assert(unixnu_sleep_diag(NULL,&r)==ENOTSUP && unixnu_camera_diag(NULL,&r)==EIO);
    sleep_fn=NULL; uvc_fn=NULL;
    assert(unixnu_sleep_diag(NULL,&r)==ENOTSUP && unixnu_camera_diag(NULL,&r)==ENOTSUP);
    assert(!unixnu_sleep_psci(NULL,&r) && !writes);
    int value=0x40000004;
    r.newptr=&value;
    assert(unixnu_sleep_psci(NULL,&r)==EPERM && !writes);
    r.uid=0; timed=1;
    assert(unixnu_sleep_psci(NULL,&r)==EBUSY && !writes);
    timed=0; value=0x41000044;
    assert(unixnu_sleep_psci(NULL,&r)==EINVAL && !writes);
    value=-1;
    assert(unixnu_sleep_psci(NULL,&r)==EINVAL && !writes);
    value=0x40000004;
    assert(!unixnu_sleep_psci(NULL,&r) && writes==1);
    timer_fn=NULL;
    assert(unixnu_sleep_psci(NULL,&r)==EBUSY && writes==1);
    value=0;
    assert(!unixnu_sleep_psci(NULL,&r) && writes==2);
    r.newptr=NULL;
    for(unsigned i=0;i<7;i++)usb[i]=UINT32_MAX;
    assert(!unixnu_usb_sleep(NULL,&r) && strstr(r.row,"park_failed=4294967295"));
    stats=NULL;
    assert(unixnu_usb_sleep(NULL,&r)==ENOTSUP);
    assert(!unixnu_wifi_joins(NULL,&r) && !strcmp(r.row,"join-v1 records=0 dropped=0\n"));
    for(unsigned i=0;i<80;++i) sheng_join_record_event(timeline,UINT32_MAX,JoinProgress,UINT32_MAX,
                                                       UINT32_MAX,UINT32_MAX,UINT32_MAX);
    assert(!unixnu_wifi_joins(NULL,&r) && !allocations);
    assert(strstr(r.row,"records=64 dropped=0") && strstr(r.row,"4294967295 3 4294967295"));
    storage.busy=1;
    assert(unixnu_wifi_joins(NULL,&r)==EBUSY && !allocations);
    storage.busy=0;
    for(failAt=1;failAt<=2;++failAt) assert(unixnu_wifi_joins(NULL,&r)==ENOMEM && !allocations);
    timeline=NULL;
    assert(unixnu_wifi_joins(NULL,&r)==ENOENT);
    puts("PASS read-only summaries, bounded output, missing devices, PSCI writes and allocation errors");
}
'''
with tempfile.TemporaryDirectory() as temp:
    test = Path(temp)/'diag'
    subprocess.run([os.environ.get('CC','cc'),'-std=c11','-O1','-g','-Wall','-Wextra','-Werror',
                    '-Wno-unused-parameter','-Wno-unknown-pragmas','-fsanitize=address,undefined',
                    '-fno-sanitize-recover=all','-I',KIT,'-x','c','-','-o',test],input=code,text=True,check=True)
    subprocess.run([test],check=True,timeout=20)
