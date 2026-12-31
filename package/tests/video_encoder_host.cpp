// SPDX-License-Identifier: GPL-2.0-only
// Exercise the board callback with the real QcomIris wire writer, without a VPU.
#include "../VideoToolboxProbe.cpp"
#include <cassert>
#include <cstdio>
#include <cstring>

using namespace vtwire;

struct Client {
    VtSend sink;
    bool result;
    int calls;
};

extern "C" int vt_paravirt_attach(void) { return 0; }
extern "C" void *vt_host_client_open(void *transport, VtSend callback, task_t, int) {
    static_cast<Client *>(transport)->sink = callback;
    return transport;
}
static bool deliver(void *transport, const uint8_t *, uint32_t) {
    Client *c = static_cast<Client *>(transport);
    ++c->calls;
    return c->result;
}
static bool alternate(void *, const uint8_t *, uint32_t) { return false; }

static void emit(Client &client, uint32_t type, uint32_t flags, int32_t error, bool payload = false) {
    uint8_t bytes[256] = {}, uuid[16] = {};
    Writer w(bytes, sizeof bytes);
    w.header(type, flags, uuid, 123);
    if (error != INT32_MAX) w.s32(cc(",err"), error);
    assert(w.ok());
    uint32_t len = w.size();
    if (payload) {
        put32(bytes + len, 17);
        put32(bytes + len + 4, cc("para"));
        put32(bytes + len + 8, cc(",sbf"));
        put32(bytes + len + 12, cc("=sbf"));
        bytes[len + 16] = 42;
        len += 17;
    }
    uint8_t before[sizeof bytes];
    memcpy(before, bytes, sizeof bytes);
    const int calls = client.calls;
    assert(client.sink(&client, bytes, len) == client.result);
    assert(client.calls == calls + 1 && !memcmp(before, bytes, sizeof bytes));
}

int main() {
    Client a = {nullptr, true, 0}, b = {nullptr, true, 0};
    assert(sheng_vt_host_client_open(&a, deliver, nullptr, 1) == &a);
    assert(sheng_vt_host_client_open(&b, deliver, nullptr, 2) == &b);
    const volatile auto &s = sheng_video_encoder;
    sheng_video_encoder_stats counters = {};
    assert(!sheng_video_encoder_snapshot(nullptr));
    assert(sheng_video_encoder_snapshot(&counters) && counters.starts==s.starts &&
           counters.accepted==s.accepted && counters.queued==s.queued &&
           counters.errors==s.errors && counters.dropped==s.dropped);
    emit(a, cc("dsta"), FlagReply, 0);
    emit(a, cc("dfrm"), FlagReply, 0);
    emit(a, cc("Demt"), FlagHostRequest, 0, true);
    emit(a, cc("esta"), FlagRequest, 0);
    emit(a, cc("efrm"), FlagGuestReply, 0);
    assert(!s.starts && !s.accepted && !s.queued && !s.errors && !s.dropped);
    emit(a, cc("esta"), FlagReply, 0);
    emit(a, cc("efrm"), FlagReply, 0);
    emit(a, cc("Eemt"), FlagHostRequest, 0, true);
    emit(b, cc("esta"), FlagReply, 0);
    emit(b, cc("efrm"), FlagReply, 0);
    emit(b, cc("Eemt"), 0x10u, 0, true);
    emit(b, cc("Eemt"), 0x10u, INT32_MAX, true);
    assert(s.queued == 1);
    emit(b, cc("Eemt"), FlagHostRequest, INT32_MAX, true);
    emit(a, cc("efin"), FlagReply, 0);
    emit(b, cc("ecfr"), FlagReply, 0);
    assert(s.starts == 2 && s.accepted == 2 && s.queued == 2 && !s.errors && !s.dropped);
    emit(a, cc("esta"), FlagReply, -12911);
    emit(a, cc("efrm"), FlagReply, -12902);
    emit(a, cc("efrm"), FlagReply, INT32_MAX);
    emit(a, cc("Eemt"), FlagHostRequest, -12902);
    emit(a, cc("Eemt"), FlagHostRequest, 0);
    a.result = false;
    emit(a, cc("efrm"), FlagReply, 0);
    emit(a, cc("Eemt"), FlagHostRequest, 0, true);
    assert(s.starts == 2 && s.accepted == 2 && s.queued == 2 && s.errors == 4 && s.dropped == 3);
    Client other = {};
    assert(sheng_vt_host_client_open(&other, alternate, nullptr, 3) == &other);
    assert(other.sink == alternate && s.errors == 5);
    puts("PASS QcomIris decoder isolation, split samples, encoder rejects and send failures");
}
