#!/usr/bin/env python3
"""Check production native callback lifetime, including XNU failed-connect cleanup."""
from pathlib import Path
import hashlib
import json
import subprocess
root = Path(__file__).resolve().parents[1]
source = (root / 'package/WifiProbe.cpp').read_text()
callbacks = 'static bool wifiControlAllowed(' + source.split('static bool wifiControlAllowed(', 1)[1].split('int controlReadMbuf(', 1)[0]
ethernet = (root / 'package/ShengEthernet.cpp').read_text()
caller = ethernet[ethernet.index('extern "C" uint64_t sheng_wifi_eap_caller('):]
callbacks += '\n' + caller[:caller.index('\n}')+2] + '\n'
wire = ethernet[ethernet.index('#define SHENG_SIOCSA80211'):ethernet.index('// XNU extended interface flags')]
fields = ethernet[ethernet.index('    enum { kInputSize'):ethernet.index('    IOBufferMemoryDescriptor *eventRingBuffer')]
request = ethernet[ethernet.index('    IOReturn request(IOExternalMethodArguments *args)'):
                   ethernet.index('    IOReturn externalMethod(')]
out = root / 'build/wifi-control'
out.mkdir(parents=True, exist_ok=True)
(out / 'report.json').unlink(missing_ok=True)
prefix = r'''
#include <cassert>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstdio>
#include <cstring>
#define SHENG_WIFI_OWNER_CDHASH "0123456789abcdef0123456789abcdef01234567"
static const int CS_VALID=1;
static bool enabled, valid, trusted, entitled;
struct cs_blob { uint8_t hash[20]; };
static cs_blob owner;
static bool no_blob;
using proc_t = cs_blob *;
using task_t = proc_t;
static proc_t current_proc() {return &owner;}
static task_t current_task() {return &owner;}
static int proc_selfcsflags(){return valid?CS_VALID:0;}
static int csproc_get_platform_binary(proc_t){return trusted;}
static const char *signer;
static const char *cs_identity_get(proc_t){return signer;}
static uint64_t proc_uniqueid(proc_t){return 12;}
static cs_blob *csproc_get_blob(proc_t proc){return no_blob?nullptr:proc;}
static const uint8_t *csblob_get_cdhash(cs_blob *blob){return blob->hash;}
static void PE_parse_boot_argn(const char *key,uint32_t *out,size_t n) {
    assert(!strcmp(key,"wifi-eap") && n==4); *out=enabled;
}
struct OSObject {};
static OSObject yes, *kOSBooleanTrue=&yes;
struct IOUserClient { static OSObject *copyClientEntitlement(task_t, const char *name) {
    assert(!strcmp(name,"com.apple.wlan.authentication"));
    return entitled?kOSBooleanTrue:nullptr;
}};
#define OSSafeReleaseNULL(obj) do {(obj)=nullptr;} while(0)
using errno_t = int; using kern_ctl_ref = void *;
struct sockaddr_ctl { uint32_t sc_unit; };
struct ControlClient { uint64_t session; uint32_t unit; };
static ControlClient *gControlClient;
static void *gControlLock;
static bool allocation_fail; static int attach_status;
static unsigned allocated, freed, detached, lock_depth;
static void *IOMalloc(size_t n) { if (allocation_fail) return nullptr; allocated++; return malloc(n); }
static void IOFree(void *p, size_t n) { assert(p && n == sizeof(ControlClient)); freed++; free(p); }
static void IOLockLock(void *) { lock_depth++; }
static void IOLockUnlock(void *) { assert(lock_depth); lock_depth--; }
static int controlError(int status) { return status; }
static int nw_wifi_control_attach(uint64_t *session) { if (!attach_status) *session = 42; return attach_status; }
static void nw_wifi_control_detach(uint64_t session) { assert(session == 42); detached++; }
'''
descriptors = r'''
using IOReturn = int;
enum { kIOReturnSuccess=0, kIOReturnNoMemory=-1, kIOReturnBadArgument=-2,
       kIOReturnVMError=-3, kIOReturnNotPrivileged=-4 };
static bool check_wipe, gAwdlEnabled, observer;
static unsigned deliveries, observations, frees;
static void *IOMallocData(size_t n) { return allocation_fail ? nullptr : malloc(n); }
static void IOFreeData(void *p, size_t n) {
    if (check_wipe) for (size_t i=0;i<n;i++) assert(!static_cast<uint8_t *>(p)[i]);
    ++frees;
    free(p);
}
static bool sheng_wifi_accepts_eap_record(uint64_t caller) { return observer && caller==12; }
static uint64_t sheng_wifi_observation_session() {return 81;}
static void sheng_wifi_observation_complete(uint64_t session,int type,uint32_t n) {
    assert(session==81 && type==9);
    if (n==6) ++observations;
}
static int handle(unsigned long code,void *,void *p,uint32_t n) {
    ++deliveries;
    if (code==SHENG_SIOCGA80211) {
        assert(n==6);
        for (unsigned i=0;i<6;i++) assert(!static_cast<uint8_t *>(p)[i]);
        memset(p,0x35,n);
    }
    return 0;
}
static auto gWifiKernelRequest=&handle, gAwdlKernelRequest=&handle;
struct IOMemoryDescriptor {
    uint8_t *data;
    size_t count;
    bool short_io=false, fail_prepare=false, fail_complete=false, wired=false;
    size_t getLength() const { return count; }
    int prepare() { assert(!wired); wired=!fail_prepare; return fail_prepare?-1:0; }
    int complete() { assert(wired); wired=false; return fail_complete?-1:0; }
    size_t readBytes(size_t pos,void *b,size_t n) {
        assert(wired && pos==0 && n && n<=count);
        n-=short_io; memcpy(b,data,n); return n;
    }
    size_t writeBytes(size_t pos,const void *b,size_t n) {
        assert(wired && pos==0 && n && n<=count);
        n-=short_io; memcpy(data,b,n); return n;
    }
};
struct IOExternalMethodArguments {
    IOMemoryDescriptor *structureInputDescriptor, *structureOutputDescriptor;
    uint8_t *structureInput, *structureOutput;
    uint32_t structureInputSize, structureOutputSize, structureOutputDescriptorSize;
};
struct UserClient {
'''
wire_tests = r'''
};
static void exercise_request() {
    UserClient client;
    uint8_t input[UserClient::kInputSize], output[6]={};
    IOMemoryDescriptor in{input,sizeof input}, out{output,sizeof output};
    IOExternalMethodArguments args{&in,&out,nullptr,nullptr,0,0,sizeof output};
    auto put = [&](size_t i,uint32_t v) { memcpy(input+i,&v,4); };
    auto frame = [&](uint32_t code,uint32_t type,uint32_t sent,uint32_t length) {
        memset(input,0xad,sizeof input);
        put(0,code); put(4,sent); put(UserClient::kRequestAt+16,type);
        put(UserClient::kRequestAt+24,length);
        check_wipe=code!=SHENG_SIOCGA80211;
    };
    assert(client.request(nullptr)==kIOReturnBadArgument);
    frame(SHENG_SIOCSA80211,20,3,148);
    allocation_fail=true;
    assert(client.request(&args)==kIOReturnNoMemory && !frees);
    allocation_fail=false;
    client.administrator=true;
    assert(client.request(&args)==kIOReturnBadArgument);
    frame(SHENG_SIOCSA80211,3,147,148);
    assert(client.request(&args)==kIOReturnBadArgument);
    frame(SHENG_SIOCSA80211,3,148,0);
    in.short_io=true;
    assert(client.request(&args)==kIOReturnBadArgument && !in.wired);
    in.short_io=false; in.fail_complete=true;
    assert(client.request(&args)==kIOReturnVMError && !in.wired);
    in.fail_complete=false;
    client.administrator=false;
    signer="com.apple.eapolclient"; valid=trusted=entitled=true;
    assert(client.request(&args)==kIOReturnNotPrivileged);
    observer=true; entitled=false;
    assert(client.request(&args)==kIOReturnNotPrivileged);
    entitled=true; client.isAwdl=true;
    assert(client.request(&args)==kIOReturnNotPrivileged && !deliveries);
    client.isAwdl=false;
    assert(!client.request(&args) && deliveries==1);
    frame(SHENG_SIOCSA80211,20,148,148);
    assert(client.request(&args)==kIOReturnNotPrivileged && deliveries==1);
    // The inline path and the wired path must make the same decision.
    client.administrator=true;
    args.structureInputDescriptor=nullptr;
    args.structureInput=input; args.structureInputSize=sizeof input;
    assert(!client.request(&args) && deliveries==2 && frees==10);
    frame(SHENG_SIOCGA80211,9,0,6);
    out.fail_prepare=true;
    assert(client.request(&args)==kIOReturnVMError && !out.wired);
    out.fail_prepare=false; out.short_io=true;
    assert(client.request(&args)==kIOReturnVMError && !out.wired);
    out.short_io=false; out.fail_complete=true;
    assert(client.request(&args)==kIOReturnVMError && !out.wired && !observations);
    out.fail_complete=false;
    args.structureOutputDescriptorSize=5;
    assert(!client.request(&args) && !observations);
    args.structureOutputDescriptorSize=6;
    assert(!client.request(&args) && !out.wired && observations==1);
    args.structureOutputDescriptor=nullptr; args.structureOutput=output;
    args.structureOutputSize=6;
    assert(!client.request(&args) && observations==2 && output[5]==0x35);
    client.isAwdl=true;
    assert(!client.request(&args) && observations==2);
    puts("IOUserClient: descriptor completion, short packets, SET wipe, permitted EAP and completed reads passed");
}
'''
fixtures = r'''
int main() {
  sockaddr_ctl address{7}; void *info = nullptr;
  enabled=true;
  assert(controlConnect(nullptr,&address,&info)==EPERM && !info && !allocated);
  valid=true;
  assert(!wifiControlAllowed());
  signer="org.unixnu.wifi.supplicant";
  assert(!wifiControlAllowed());
  for (unsigned i=0;i<20;++i) owner.hash[i]=uint8_t((i%8)*0x22+1);
  assert(wifiControlAllowed());
  for (unsigned i=0;i<20;++i) {
    owner.hash[i]^=1;
    assert(!wifiControlAllowed());
    owner.hash[i]^=1;
  }
  no_blob=true; assert(!wifiControlAllowed());
  signer="com.apple.eapolclient";
  no_blob=false;
  assert(!wifiControlAllowed() && !sheng_wifi_eap_caller());
  trusted=true;
  assert(!sheng_wifi_eap_caller());
  entitled=true;
  assert(sheng_wifi_eap_caller()==12);
  valid=false;
  assert(!sheng_wifi_eap_caller());
  valid=true; signer="other";
  assert(!sheng_wifi_eap_caller());
  enabled=false;
  allocation_fail = true;
  assert(controlConnect(nullptr, &address, &info) == ENOMEM);
  assert(!info && !controlDisconnect(nullptr, 7, info) && !detached && !allocated);
  allocation_fail = false; attach_status = EBUSY;
  assert(controlConnect(nullptr, &address, &info) == EBUSY && allocated == freed);
  assert(!info && !controlDisconnect(nullptr, 7, info) && !detached);
  attach_status = 0;
  assert(!controlConnect(nullptr, &address, &info) && info == gControlClient);
  assert(gControlClient->session == 42 && gControlClient->unit == 7);
  assert(!controlDisconnect(nullptr, 7, info) && !gControlClient && detached == 1);
  assert(allocated == freed && !lock_depth);
  exercise_request();
  puts("native control: failed allocation/attach disconnect callbacks, successful owner lifetime and lock balance passed");
}
'''
(out / 'test.cpp').write_text(prefix + callbacks + wire + descriptors + fields + request + wire_tests + fixtures)
subprocess.run(['clang++', '-std=c++17', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
    '-fsanitize=address,undefined', str(out / 'test.cpp'), '-o', str(out / 'test')], check=True)
result = subprocess.run([str(out / 'test')], capture_output=True, text=True)
print(result.stdout, end=''); print(result.stderr, end='')
if result.returncode: raise SystemExit(result.returncode)
(out / 'report.json').write_text(json.dumps({'passed': True, 'xnu_allocation_and_socket_calls_simulated': True,
    'source_sha256': hashlib.sha256(source.encode()).hexdigest(), 'output': result.stdout,
    'ethernet_sha256': hashlib.sha256(ethernet.encode()).hexdigest(),
    'hardware_verified': False}, indent=2) + '\n')
