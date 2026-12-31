// SPDX-License-Identifier: BSD-2-Clause-Patent
// Contract tests with fixed dummy bytes. No filesystem, security service or keys.
#include <cassert>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <cstdio>
#include <cerrno>
#include <thread>
#include <vector>

#define SHENG_HAVE_AKS_KEYBAG_FILE 1
#define SHENG_HAVE_AKS_IDENTITY_FILE 1
#define NODEV (-1)
static int native_owner_data_stage=4, native_owner_data_device=7, native_owner_data_status=0;
static int policy=1, fileError, loaderError;
static bool allocFailed;
static unsigned fileReads, loaderCalls;
static std::atomic<unsigned> identityReads;
static uint8_t mockDevice[8]={11};
static int native_aks_keybag_enabled() {return policy;}
static bool PE_parse_boot_argn(const char *name,unsigned *n,size_t bytes) {
    assert(!strcmp(name,"aks-data-identity") && bytes==4);
    *n=1;
    return true;
}
static void *IOMallocData(size_t n) { return allocFailed ? nullptr : malloc(n); }
static void native_aks_keybag_free_scratch(void *p,size_t) { free(p); }
static int native_aks_keybag_load_slots(const uint8_t *a,const uint8_t *b) {
    ++loaderCalls;
    assert(a && b==a+16);
    return loaderError;
}
namespace unixnu {
namespace aks_keybag {constexpr size_t kDualSlotBytes=32, kSlotSize=16;}
namespace aks_keybag_file {
int loadDualSlots(int dev,uint8_t *p) {
    assert(dev==7 && p);
    ++fileReads;
    return fileError;
}
}
namespace aks_identity {
constexpr size_t kIdentityBytes=16;
int loadOrCreateDataIdentity(int dev,uint8_t *p,bool create) {
    assert(!create && dev==7);
    ++identityReads;
    if (fileError) return fileError;
    memset(p,0x55,kIdentityBytes);
    std::this_thread::yield();
    return 0;
}
}
}
static bool chosenAvailable=true;
struct OSData {
    size_t getLength() const {return sizeof mockDevice;}
    const uint8_t *getBytesNoCopy() const {return mockDevice;}
};
static int gIODTPlane;
struct IORegistryEntry {
    static IORegistryEntry *fromPath(const char *,int) {
        static IORegistryEntry r;
        return chosenAvailable ? &r : nullptr;
    }
    OSData *getProperty(const char *) {static OSData p;return &p;}
    void release() {}
};
#define OSDynamicCast(t, v) static_cast<t *>(v)
#include "store.inc"
static void check(unsigned expected, unsigned sources) {
    unsigned reads=fileReads, ids=identityReads.load();
    uint32_t v[4]={};
    native_aks_store_snapshot(v);
    assert(v[0]==(unsigned)policy && v[1]==(unsigned)keybag_data_ready());
    assert(v[2]==expected && v[3]==sources);
    assert(fileReads==reads && identityReads.load()==ids);
}
int main() {
    policy=0;
    native_aks_keybag_try_load();
    check(0,0);
    policy=1;
    native_owner_data_stage=3;
    native_aks_keybag_try_load();
    check(0,0);
    native_owner_data_stage=4;
    allocFailed=true;
    native_aks_keybag_try_load();
    check(0,0);
    assert(!loaderCalls && !fileReads);
    allocFailed=false;
    for (int err:{0,ENOENT,EIO}) for(int rc:{0,-1}) {
        fileError=err;
        loaderError=rc;
        gKeybagLoaded=0;
        fileReads=loaderCalls=0;
        native_aks_keybag_try_load();
        native_aks_keybag_try_load();
        assert(fileReads==1 && loaderCalls==(unsigned)(err!=EIO));
        check(err==EIO ? 2 : rc ? 5 : err==ENOENT ? 4 : 3,0);
    }
    uint8_t out[16];
    assert(!native_aks_device_id(nullptr,sizeof out));
    chosenAvailable=false;
    assert(native_aks_device_id(out,sizeof out)==0);
    check(2,4);
    chosenAvailable=true;
    assert(native_aks_device_id(out,sizeof out)==8 && out[0]==11);
    check(2,6);
    fileError=0;
    std::atomic<unsigned> ready{0};
    std::vector<std::thread> readers;
    for(unsigned i=0;i<8;i++) readers.emplace_back([&] {
        ++ready;
        while(ready.load()!=8) std::this_thread::yield();
        for(unsigned k=0;k<256;k++) {
            uint8_t fields[16]={};
            assert(native_aks_device_id(fields,sizeof fields)==16);
            for(unsigned char c:fields) assert(c==0x55);
        }
    });
    for(auto &reader:readers) reader.join();
    check(2,7);
    assert(identityReads.load()<=10);
    puts("PASS read-only store status, load outcomes, separate source flags and 2048 concurrent cache reads");
}
