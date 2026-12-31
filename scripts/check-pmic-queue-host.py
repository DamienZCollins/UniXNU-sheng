#!/usr/bin/env python3
"""Run the ADSP client queue and real GLINK peers with simulated FIFOs and locks."""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'kits/sheng' if (ROOT / 'kits/sheng').is_dir() else ROOT / 'package'
driver = (PACKAGE / 'AdspProbe.cpp').read_text()


def section(start, end):
    at = driver.index(start)
    return driver[at:driver.index(end, at)]


source = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>
#include "ShengAdsp.h"
#include "QcomGlink.h"

struct IOLock { bool held; };
static IOLock lock;
void IOLockLock(IOLock *p) { assert(!p->held); p->held = true; }
void IOLockUnlock(IOLock *p) { assert(p->held); p->held = false; }
using vm_size_t = size_t;
using event_t = volatile uint32_t *;
void *IOMallocData(size_t n) { return malloc(n); }
void IOFreeData(void *ptr, size_t) { free(ptr); }
void thread_wakeup(event_t) { assert(!lock.held); }
#if !defined(__APPLE__) && !defined(strlcpy)
#define strlcpy(dst, src, n) snprintf(dst, n, "%s", src)
#endif

namespace {
QcomGlink gGlink;
bool gGlinkStarted;
volatile uint32_t gPending;
[[maybe_unused]]
''' + section('constexpr uint32_t kEvSmp2p', 'struct Window') + section(
    '// ---- clients ----', '// ---- interrupts:') + section(
    '// ---- client glue', '// ---- the bring-up') + '}\n' + section(
    'extern "C" ShengAdspChannel *sheng_adsp_channel(', 'extern "C" void sheng_battery_probe(') + r'''

static QcomGlink peer;
struct Client {
    ShengAdspChannel *channel;
    QcomGlinkChannel *remote;
    uint8_t storage[64];
    uint32_t session, ups, downs;
    std::vector<uint32_t> received;
    int send(uint32_t value) { return sheng_adsp_send(channel, &value, sizeof value); }
};
static Client pmic, audio, router;
void state(void *context, int up) {
    assert(!lock.held);
    Client &c = *static_cast<Client *>(context);
    if (up) {
        ++c.ups;
        if (&c == &pmic) {
            c.session = sheng_adsp_pmic_session();
            assert(c.session && c.send(11) == (c.ups == 1 ? 0 : -1));
        }
    } else {
        ++c.downs;
        // A state callback can re-enter the client send API.
        assert(c.send(12) == (&c == &pmic ? -1 : 0));
    }
}
void receive(void *context, const uint8_t *, uint32_t) {
    assert(!lock.held);
    assert(static_cast<Client *>(context)->send(13) == 0);
}
void delivered(void *context, QcomGlinkChannel *, const uint8_t *data, uint32_t n) {
    uint32_t value;
    assert(n == sizeof value);
    memcpy(&value, data, n);
    static_cast<Client *>(context)->received.push_back(value);
}
void openPeer(Client &c) {
    const QcomGlinkClient remote = {nullptr, delivered};
    c.remote = qcom_glink_channel(&peer, c.channel->name, sizeof c.storage, 1, c.storage, &remote, &c, 1);
    assert(c.remote);
}
void add(Client &c, const char *name) {
    const ShengAdspClient local = {state, receive};
    c.channel = sheng_adsp_channel(name, 64, 1, 0, &local, &c);
    assert(c.channel);
    openPeer(c);
}
void settle() {
    for (unsigned i = 0; i < 20; ++i) {
        assert(qcom_glink_poll(&peer) >= 0);
        assert(qcom_glink_poll(&gGlink) >= 0);
        pumpSends();
    }
    assert(!lock.held && !gGlink.broken && !peer.broken);
}
void closePeer(Client &c) {
    auto &fifo = peer.tx;
    const uint8_t close[] = {QCOM_GLINK_CLOSE, 0, (uint8_t)c.remote->lcid, 0, 0, 0, 0, 0};
    for (uint8_t b : close) {
        fifo.data[*fifo.head] = b;
        *fifo.head = (*fifo.head + 1) % fifo.length;
    }
    assert(qcom_glink_poll(&gGlink) > 0 && !c.channel->glink->up);
}
int main() {
    static uint32_t desc[4];
    static uint8_t tx[4096], rx[4096];
    QcomGlinkFifo out = {desc, desc + 1, tx, sizeof tx}, in = {desc + 2, desc + 3, rx, sizeof rx};
    qcom_glink_init(&gGlink, out, in, nullptr, nullptr);
    qcom_glink_init(&peer, in, out, nullptr, nullptr);
    gClientLock = &lock;
    add(pmic, "PMIC_RTR_ADSP_APPS");
    add(audio, "adsp_apps");
    add(router, "IPCRTR");
    assert(!pmic.send(10)); // Registered before the first OPEN, as at boot.
    gGlinkStarted = true;
    gPmicSession = UINT32_MAX; // A wrap must skip the disconnected token.
    applyClients();
    assert(!pmic.ups && !pmic.downs);
    settle();
    assert((pmic.received == std::vector<uint32_t>{10, 11}));
    const uint32_t old = pmic.session;
    assert(old == 1 && sheng_adsp_pmic_resume(audio.channel, old) != 0);
    // One intent. The first payload reaches the FIFO. Both old limits remain in the queue.
    assert(!pmic.send(20) && !pmic.send(22000000) && !pmic.send(15));
    pumpSends();
    assert(pmic.channel->count == 2);
    closePeer(pmic);
    assert(!pmic.channel->count && pmic.send(21) == -1);
    assert(sheng_adsp_pmic_resume(pmic.channel, old) != 0 && pmic.send(22) == -1);
    assert(!audio.send(30) && !router.send(40));
    settle();
    assert(pmic.ups == 2 && pmic.downs == 1 && old != pmic.session);
    assert((pmic.received == std::vector<uint32_t>{10, 11, 20}));
    assert(audio.received.back() == 30 && router.received.back() == 40);
    // A timer from the previous session ran after OPEN, before the battery work loop.
    assert(sheng_adsp_pmic_resume(pmic.channel, old) != 0 && pmic.send(22000000) == -1);
    assert(sheng_adsp_pmic_resume(pmic.channel, 0) != 0 && pmic.send(23) == -1);
    assert(!sheng_adsp_pmic_resume(pmic.channel, pmic.session) && !pmic.send(300000));
    settle();
    assert((pmic.received == std::vector<uint32_t>{10, 11, 20, 300000}));
    uint32_t msg = 9;
    assert(qcom_glink_send(&peer, pmic.remote, &msg, sizeof msg) == QcomGlinkOk);
    settle();
    assert(pmic.received.back() == 13); // receive callback re-entered send

    // A replacement OPEN without CLOSE also invalidates an entire full queue.
    for (unsigned i = 0; i < kQueue; ++i) assert(!pmic.send(100 + i));
    assert(pmic.send(42) == -1);
    const uint32_t replaced = pmic.session;
    pmic.remote->used = 0;
    openPeer(pmic);
    settle();
    assert(pmic.downs == 2 && pmic.ups == 3 && !pmic.channel->count);
    assert(sheng_adsp_pmic_resume(pmic.channel, replaced) != 0 && pmic.send(24) == -1);
    const uint32_t overtaken = pmic.session;
    closePeer(pmic);
    settle();
    assert(pmic.session != overtaken && sheng_adsp_pmic_resume(pmic.channel, overtaken) != 0);
    assert(pmic.send(24) == -1);
    assert(!sheng_adsp_pmic_resume(pmic.channel, pmic.session) && !pmic.send(25));
    settle();
    assert((pmic.received == std::vector<uint32_t>{10, 11, 20, 300000, 13, 25}));

    // Other clients preserve pending sends as well as sends made while down.
    for (Client *c : {&audio, &router}) {
        assert(!c->send(50));
        closePeer(*c);
        assert(!c->send(51));
        settle();
        assert(c->downs == 1 && c->ups == 2 && c->received.size() == 4);
        assert(c->received[1] == 50 && c->received[2] == 12 && c->received[3] == 51);
    }
    for (unsigned i = 0; i < gClientCount; ++i) {
        free(gClients[i].storage);
        free(gClients[i].queue);
    }
    puts("PASS PMIC GLINK queue: initial OPEN, CLOSE, replacement OPEN, stale sessions, re-entry, audio and QRTR");
}
'''

with tempfile.TemporaryDirectory() as tmp:
    cpp, obj, exe = (Path(tmp) / name for name in ('queue.cpp', 'glink.o', 'queue'))
    cpp.write_text(source)
    flags = ['-Wall', '-Wextra', '-Werror', '-O1', '-g', '-fsanitize=address,undefined',
             '-fno-sanitize-recover=all', '-I', str(PACKAGE)]
    subprocess.run(['cc', '-std=c11', *flags, '-c', str(PACKAGE / 'QcomGlink.c'), '-o', str(obj)], check=True)
    subprocess.run(['c++', '-std=c++17', *flags, str(cpp), str(obj), '-o', str(exe)], check=True)
    subprocess.run([str(exe)], check=True, timeout=10)
