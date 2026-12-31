// SPDX-License-Identifier: BSD-2-Clause-Patent
// The test driver includes the board's dispatch implementation verbatim.
// Stand in only for the Apple HID event allocator and delivery boundary.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>
#include "ShengPenHidCore.h"
using IOReturn = int;
using IOFixed = int32_t;
using IOOptionBits = uint32_t;
enum { kIOReturnSuccess=0, kIOReturnNoMemory=1, kIOReturnNotReady=2, kIOReturnBadArgument=3 };
static uint64_t tick=100;
static uint64_t mach_absolute_time() { return tick; }
static void absolutetime_to_nanoseconds(uint64_t ticks, uint64_t *ns) { *ns=ticks; }
static volatile uint32_t sheng_pen_pmax=4095, sheng_pen_tilt_scale=2, sheng_pen_pscale=1;
static volatile uint32_t sheng_pen_barrel_btns=1, sheng_pen_hover_move=0;
static uint32_t gPenHidEventCount;
struct EventData {
    uint64_t ts;
    unsigned type;
    IOFixed x,y;
    int32_t values[32];
};
static std::vector<EventData> sent;
static unsigned allocations, failsAt, failCount, live;
struct IOHIDEvent {
    EventData data;
    IOHIDEvent *child=nullptr;
    unsigned refs=1;
    static IOHIDEvent *digitizerEvent(uint64_t ts,uint32_t,uint32_t type,bool,uint32_t,
                                     IOFixed x,IOFixed y,int,IOFixed,int,int,IOOptionBits) {
        if (++allocations>=failsAt && failCount) { --failCount; return nullptr; }
        auto *event=new IOHIDEvent;
        ++live;
        event->data={ts,type,x,y,{}};
        return event;
    }
    void release() {
        if (--refs) return;
        if (child) child->release();
        --live;
        delete this;
    }
};
static void sheng_iohid_event_set_int(IOHIDEvent *e,unsigned f,int32_t value,unsigned) {
    assert((f&0xffff)<32);
    e->data.values[f&31]=value;
}
#define sheng_iohid_event_set_fixed sheng_iohid_event_set_int
static void sheng_iohid_event_append_child(IOHIDEvent *parent,IOHIDEvent *child) {
    assert(!parent->child);
    ++child->refs;
    parent->child=child;
}
static int field(const EventData &e, uint32_t f) { return e.values[f&31]; }
struct OSObject {};
struct IOService {};
struct MockLoop {
    using Action = IOReturn (*)(OSObject *, void *, void *, void *, void *);
    IOReturn runAction(Action a,OSObject *owner) {
        return a(owner,nullptr,nullptr,nullptr,nullptr);
    }
};
struct IOHIDEventService: OSObject {
    virtual void handleStop(IOService *) {}
};
#define OSDynamicCast(type, obj) static_cast<type *>(obj)
struct ShengPenHidService;
static ShengPenHidService *gPenHidService;
#include "sample.inc"
struct ShengPenHidService: IOHIDEventService {
    MockLoop storage, *workLoop=&storage;
    void unpublish() {gPenHidService=nullptr;}
    void dispatchEvent(IOHIDEvent *event,unsigned) {
        assert((penMode==6u)==(event->child==nullptr));
        auto &v=event->child ? event->child->data : event->data;
        assert(v.type==SHENG_HID_TRANSDUCER_TYPE_STYLUS);
        if (event->child) {
            assert(field(event->data,SHENG_HID_FIELD_DIG_COLLECTION)==1);
            assert(field(event->data,SHENG_HID_FIELD_DIG_TOUCH)==field(v,SHENG_HID_FIELD_DIG_TOUCH));
        }
        assert(!field(v,SHENG_HID_FIELD_DIG_COLLECTION));
        assert(sent.empty() || v.ts>sent.back().ts);
        sent.push_back(v);
    }
#include "dispatch.inc"
};
static int sheng_pen_hid_active() {return gPenHidService!=nullptr;}
static uint32_t sheng_pen_hid_event_count() {return gPenHidEventCount;}
#include "diag.inc"
static void reset(ShengPenHidService &svc, unsigned mode, unsigned hover) {
    assert(!live);
    svc.penMode=mode;
    sheng_pen_hover_move=hover;
    sent.clear();
    allocations=failsAt=failCount=0;
    gPenHidService=&svc;
}
static void closed() {
    assert(!live && !sent.empty());
    const auto &v=sent.back();
    assert(!field(v,SHENG_HID_FIELD_DIG_RANGE) && !field(v,SHENG_HID_FIELD_DIG_TOUCH));
    assert(!field(v,SHENG_HID_FIELD_DIG_BUTTON_MASK) && !field(v,SHENG_HID_FIELD_DIG_PRESSURE));
}
static void motion(unsigned mode, unsigned hover) {
    const ShengPenSample down{1200,900,2048,15,30,-20}, up{1200,900,0,0,0,0};
    ShengPenHidService svc;
    reset(svc,mode,hover);
    assert(!svc.dispatchSample(down) && sent.size()==2 && !live);
    const auto contact=sent.back();
    assert(field(contact,SHENG_HID_FIELD_DIG_PRESSURE)==int(sheng_pen_scale_pressure_u16(2048,4095)));
    assert(field(contact,SHENG_HID_FIELD_DIG_BUTTON_MASK)==7);
    assert(field(contact,SHENG_HID_FIELD_DIG_TILT_X)>0 && field(contact,SHENG_HID_FIELD_DIG_TILT_Y)<0);
    svc.handleStop(nullptr);
    assert(!gPenHidService && sent.size()==4);
    assert(sent[2].x==contact.x && sent[2].y==contact.y);
    assert(!field(sent[2],SHENG_HID_FIELD_DIG_TOUCH) && field(sent[2],SHENG_HID_FIELD_DIG_RANGE));
    closed();
    svc.handleStop(nullptr);
    assert(sent.size()==4 && svc.reportAction(&svc,(void *)&down,nullptr,nullptr,nullptr)==kIOReturnNotReady);

    const unsigned objects=mode==6 ? 1u : 2u;
    for (unsigned phase=0;phase<3;phase++) {
        // Lose an allocation in the enter/down pair, a drag, or an up/exit pair.
        for (unsigned offset=1;offset<=(phase==1?1u:2u)*objects;offset++) {
            for (unsigned failures=1;failures<=3;failures++) {
                ShengPenHidService s;
                reset(s,mode,hover);
                if (phase) assert(!s.dispatchSample(down));
                failsAt=allocations+offset;
                failCount=failures;
                assert(s.dispatchSample(phase==2?up:down)==kIOReturnNoMemory && !live);
                if (s.releasePending && failCount) {
                    auto count=sent.size();
                    assert(s.dispatchSample(down)==kIOReturnNoMemory && sent.size()==count && !live);
                }
                failCount=0;
                assert(!s.dispatchSample(up) && !s.releasePending && !s.prevInRange && !s.prevTouch);
                if (!sent.empty()) closed();
                auto count=sent.size();
                assert(!s.dispatchSample(down) && sent.size()==count+2);
                assert(!s.dispatchSample(up) && sent.size()==count+4);
                closed();
            }
        }
    }
    gPenHidService=nullptr;
}
int main() {
    for (unsigned mode:{4u,5u,6u}) for (unsigned hover:{0u,1u}) motion(mode,hover);
    char buf[384]={};
    assert(!sheng_pen_diag_format(buf,sizeof buf));
    gPenDiag.mode=4;
    assert(sheng_pen_diag_format(buf,sizeof buf) && strstr(buf,"ble=2 r5=0"));
    penLinkObserved(true,33);
    penLinkObserved(true,33);
    penLinkObserved(true,55);
    assert(sheng_pen_diag_format(buf,sizeof buf) && strstr(buf,"ble=1 r5=2"));
    assert(!strstr(buf,"xy=") && !strstr(buf,"raw=") && !strstr(buf,"key=") && !strstr(buf,"hex="));
    tick+=2000000001ull;
    assert(sheng_pen_diag_format(buf,sizeof buf) && strstr(buf,"ble=2 r5=2"));
    penLinkObserved(false,0);
    assert(sheng_pen_diag_format(buf,sizeof buf) && strstr(buf,"ble=0 r5=2"));
    assert(!sheng_pen_diag_format(buf,10) && !buf[0]);
    puts("PASS 3 pen HID modes, both hover policies, 150 injected allocation failures, stop and passive counters");
}
