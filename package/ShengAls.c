/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Opt-in SM8550 ADSP QSH Ambient Light Sensor (ALS) auto-brightness client over QRTR.
 * Controlled by boot-arg als=0|1|2 (default 0, completely disabled):
 *   als=0  disabled (zero QRTR port registration, zero ADSP traffic, servloc unchanged)
 *   als=1  observe-only (subscribes to ambient_light, logs lux & target nits, never writes backlight)
 *   als=2  closed-loop (drives AppleARMBacklight via sheng_backlight_set_als with EMA/hysteresis/override)
 *
 * NOTE: On sheng, ADSP SNS_CLIENT_SVC (400) may also require TFTP-over-QRTR (svc 4096) or
 * FastRPC sensorspd registry access (Phase 2) if ADSP does not advertise svc 400 after servloc. */
#include <stddef.h>
#include <stdint.h>
#include "QcomQrtr.h"
#include "QcomQshAls.h"
#include "ShengOrientation.h"

/* [0] mode (0 off, 1 observe, 2 active), [1] stage (0 idle, 1 hooked, 2 svc400 seen, 3 suid req sent,
 *     4 suid found, 5 enabled, 6 streaming, <0 error), [2] remote node, [3] remote port,
 * [4] rx indications, [5] parse errors, [6] samples accepted, [7] tx requests,
 * [8] last millilux, [9] smoothed millinits, [10] last target nits, [11] backlight updates applied,
 * [12] suppressed samples (display off), [13] manual overrides, [14] display active, [15] tx errors. */
volatile int32_t native_als_stats[16];
/* [0] qmi resp count, [1] last qmi resp (result<<16|error), [2] als_suid.low lo32,
 * [3] als_suid.high lo32, [4] last ind src_suid.low lo32, [5] suid mismatch count,
 * [6] total sub-events seen, [7] last error event code, [8..15] ring of last 8 msg_ids. */
volatile uint32_t native_als_ev_stats[16];
char native_als_pkt_log[640];
static uint32_t gAlsPktPos;
static uint32_t gAlsPktCount;

extern int PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_arg) __attribute__((weak_import));
extern int sheng_qrtr_register_port(uint32_t service, uint32_t instance, uint32_t port, QcomQrtrReceive receive, void *context);
extern int sheng_qrtr_send_data(uint32_t from_port, uint32_t node, uint32_t port, const uint8_t *data, uint32_t length);
extern void sheng_qrtr_set_service_hook(QcomQrtrServiceEvent hook, void *context);
extern void sheng_backlight_set_als(int32_t nits_16_16) __attribute__((weak_import));
extern uint64_t sheng_als_now_ms(void) __attribute__((weak_import));
extern int sheng_als_hid_active(void) __attribute__((weak_import));
extern void sheng_als_hid_report_lux(uint32_t mlux) __attribute__((weak_import));

#define SHENG_ALS_CLIENT_PORT 0x4001u
#define SHENG_ALS_DATA_TYPE   "ambient_light"

typedef struct {
    uint32_t mode;
    uint32_t remote_node;
    uint32_t remote_port;
    uint16_t txn;
    uint8_t svc_up;
    uint8_t suid_req_sent;
    uint8_t has_suid;
    uint8_t sensor_enabled;
    QshSuid als_suid;
    ShengAlsController ctrl;
    volatile uint32_t display_active;
    volatile uint32_t manual_seq;
    volatile int32_t manual_nits;
    uint32_t seen_manual_seq;
} ShengAlsState;

static ShengAlsState gAls;

/* Only the DSP thread touches the QSH session and filter. The HID service
 * exchanges a lease and a time-stamped result with it, each in one word. */
static struct {
    ShengOrientationFilter filter;
    QshSuid suid;
    uint64_t deadline;
    uint8_t enabled;
} gAccel;
static uint64_t gRotationLease, gOrientation;
static uint32_t gDisplayAngle;
/* STK3BCX cct_front data[0] reports Kelvin on sheng (PR 377,
 * 6689d60a). Keep it separate from the lux and accelerometer streams. */
static struct {
    QshSuid suid;
    uint64_t deadline;
    uint32_t filtered;
    uint8_t enabled;
} gCct;
static uint64_t gCctLease, gCctReading;
static uint32_t gExposureOk;
extern void sheng_orientation_wake(void) __attribute__((weak_import));

static void pkt_put_ch(char c)
{
    if (gAlsPktPos + 1u < sizeof(native_als_pkt_log)) {
        native_als_pkt_log[gAlsPktPos++] = c;
        native_als_pkt_log[gAlsPktPos] = '\0';
    }
}

static void pkt_put_dec(uint32_t v)
{
    char tmp[12];
    unsigned n = 0;
    if (v == 0u) { pkt_put_ch('0'); return; }
    while (v > 0u && n < sizeof tmp) { tmp[n++] = (char)('0' + (v % 10u)); v /= 10u; }
    while (n > 0u) pkt_put_ch(tmp[--n]);
}

static void pkt_put_hex32(uint32_t v)
{
    static const char hex[] = "0123456789abcdef";
    for (int i = 28; i >= 0; i -= 4) pkt_put_ch(hex[(v >> i) & 0xfu]);
}

static void pkt_put_hex_bytes(const uint8_t *p, uint32_t n)
{
    static const char hex[] = "0123456789abcdef";
    for (uint32_t i = 0; i < n; i++) {
        pkt_put_ch(hex[p[i] >> 4]);
        pkt_put_ch(hex[p[i] & 0xfu]);
    }
}

static void pkt_log_event(uint32_t msg_id, uint32_t src_lo, uint32_t plen, const uint8_t *pay)
{
    if (gAlsPktCount >= 16u || gAlsPktPos + 48u >= sizeof(native_als_pkt_log)) return;
    if (gAlsPktCount > 0u) pkt_put_ch(' ');
    pkt_put_dec(msg_id);
    pkt_put_ch(':');
    pkt_put_hex32(src_lo);
    pkt_put_ch(':');
    pkt_put_dec(plen);
    pkt_put_ch(':');
    const uint32_t cpy = plen < 12u ? plen : 12u;
    pkt_put_hex_bytes(pay, cpy);
    gAlsPktCount++;
}

static int str_eq(const char *a, const char *b)
{
    while (*a && *b) {
        if (*a != *b) return 0;
        ++a;
        ++b;
    }
    return *a == *b;
}

static uint64_t now_ms(void)
{
    return &sheng_als_now_ms ? sheng_als_now_ms() : 0u;
}

uint32_t sheng_display_rotation(void)
{
    return __atomic_load_n(&gDisplayAngle, __ATOMIC_ACQUIRE);
}

uint32_t sheng_touch_rotation(void)
{
    const uint64_t lease = __atomic_load_n(&gRotationLease, __ATOMIC_ACQUIRE);
    return (lease & SHENG_ROTATION_COMPENSATE) && now_ms() < (lease >> 11)
         ? (uint32_t)(lease & SHENG_ROTATION_ANGLE) : 0u;
}

uint32_t sheng_orientation_read(void)
{
    const uint64_t snapshot = __atomic_load_n(&gOrientation, __ATOMIC_ACQUIRE);
    const uint64_t lease = __atomic_load_n(&gRotationLease, __ATOMIC_ACQUIRE);
    const uint64_t t = now_ms();
    if (!snapshot || !(lease & SHENG_ROTATION_SUBSCRIBE) || t >= (lease >> 11) ||
        t - (snapshot >> 9) > 600u || !__atomic_load_n(&gAls.display_active, __ATOMIC_ACQUIRE))
        return SHENG_ROTATION_UNKNOWN;
    return (uint32_t)(snapshot & SHENG_ROTATION_ANGLE);
}

int sheng_rotation_request(uint32_t command)
{
    if (!sheng_rotation_command_valid(command)) return 0;
    const uint32_t flags = command & (SHENG_ROTATION_SUBSCRIBE | SHENG_ROTATION_COMPENSATE);
    const uint64_t now = now_ms();
    if (flags && (!now || !__atomic_load_n(&gAls.mode, __ATOMIC_ACQUIRE) || !&sheng_orientation_wake)) return 0;
    const uint64_t lease = flags ? ((now + SHENG_ROTATION_LEASE_MS) << 11) | command : 0u;
    const uint64_t prev = __atomic_exchange_n(&gRotationLease, lease, __ATOMIC_ACQ_REL);
    __atomic_store_n(&gDisplayAngle, command & SHENG_ROTATION_ANGLE, __ATOMIC_RELEASE);
    if (&sheng_orientation_wake && ((prev ^ lease) & SHENG_ROTATION_SUBSCRIBE ||
        ((lease & SHENG_ROTATION_SUBSCRIBE) && (prev >> 11) <= now))) sheng_orientation_wake();
    return 1;
}

/* 2 starts, 1 renews only a previous explicit start, 0 cancels. A manual
 * warmth setting cancels the lease and a stale agent cannot reclaim it. */
int sheng_ambient_request(uint32_t command)
{
    if (command > 2u) return 0;
    const uint64_t now = now_ms();
    if (command && (!now || !&sheng_orientation_wake || !__atomic_load_n(&gAls.mode, __ATOMIC_ACQUIRE))) return 0;
    const uint64_t next = command ? now + SHENG_ROTATION_LEASE_MS : 0u;
    uint64_t prior = __atomic_load_n(&gCctLease, __ATOMIC_ACQUIRE);
    do {
        if (command == 1u && !prior) return 0;
    } while (!__atomic_compare_exchange_n(&gCctLease, &prior, next, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE));
    if (&sheng_orientation_wake && ((!next && prior) || (next && prior <= now))) {
        __atomic_store_n(&gCctReading, 0u, __ATOMIC_RELEASE);
        sheng_orientation_wake();
    }
    return 1;
}

uint32_t sheng_ambient_kelvin(void)
{
    const uint64_t expires = __atomic_load_n(&gCctLease, __ATOMIC_ACQUIRE);
    if (!expires) return 0u;
    const uint64_t reading = __atomic_load_n(&gCctReading, __ATOMIC_ACQUIRE);
    const uint64_t now = now_ms();
    if (!reading || now >= expires || now - (reading >> 16) > 60000u ||
        !__atomic_load_n(&gAls.display_active, __ATOMIC_ACQUIRE) ||
        !__atomic_load_n(&gExposureOk, __ATOMIC_ACQUIRE)) return 0u;
    return (uint32_t)(reading & 0xffffu);
}

uint32_t sheng_ambient_warmth(uint32_t fallback)
{
    const uint32_t k = sheng_ambient_kelvin();
    if (!k) return fallback;
    /* Leave daylight neutral. Cap the automatic correction below the
     * manual maximum, even under very warm illumination. */
    if (k >= 6500u) return 0u;
    return k <= 2600u ? 65u : (6500u - k + 30u) / 60u;
}

static int send_pb(const uint8_t *pb, size_t pb_len)
{
    uint8_t qmi[384];
    if (!gAls.svc_up || !pb || !pb_len || pb_len > 360u) return -1;
    const size_t qlen = qsh_qmi_encode_sns_req(qmi, sizeof qmi, ++gAls.txn, pb, (uint16_t)pb_len);
    if (!qlen) {
        native_als_stats[15]++;
        return -1;
    }
    if (sheng_qrtr_send_data(SHENG_ALS_CLIENT_PORT, gAls.remote_node, gAls.remote_port, qmi, (uint32_t)qlen) != 0) {
        native_als_stats[15]++;
        return -1;
    }
    native_als_stats[7]++;
    return 0;
}

static void send_suid_lookup(void)
{
    uint8_t pb[160];
    const size_t n = qsh_pb_encode_suid_lookup(pb, sizeof pb, SHENG_ALS_DATA_TYPE);
    if (!n || send_pb(pb, n) != 0) {
        native_als_stats[1] = -3;
        return;
    }
    gAls.suid_req_sent = 1;
    native_als_stats[1] = 3;
}

static void send_enable(void)
{
    uint8_t pb[128];
    if (!gAls.svc_up || !gAls.has_suid || gAls.sensor_enabled) return;
    const size_t n = qsh_pb_encode_on_change_enable(pb, sizeof pb, gAls.als_suid);
    if (!n || send_pb(pb, n) != 0) {
        native_als_stats[1] = -5;
        return;
    }
    gAls.sensor_enabled = 1;
    native_als_stats[1] = 5;
}

/* Acceleration uses its own SUID on the ALS QMI client. SUBSCRIBE is leased
 * by the foreground console agent. A missing reply or silent stream is
 * retried at most once every three seconds. No client means no extra lookup. */
static void accel_reset(void)
{
    gAccel.filter = (ShengOrientationFilter){0};
    gAccel.suid = (QshSuid){0, 0};
    gAccel.deadline = 0;
    gAccel.enabled = 0;
    __atomic_store_n(&gOrientation, 0u, __ATOMIC_RELEASE);
}

static int accel_wanted(uint64_t now)
{
    const uint64_t lease = __atomic_load_n(&gRotationLease, __ATOMIC_ACQUIRE);
    return (lease & SHENG_ROTATION_SUBSCRIBE) && now < (lease >> 11) &&
           __atomic_load_n(&gAls.display_active, __ATOMIC_ACQUIRE);
}

static int accel_service(uint64_t now)
{
    const int wanted = accel_wanted(now);
    if (!wanted && !gAccel.deadline) return 0;
    if (!gAls.svc_up || (wanted && now < gAccel.deadline)) return wanted;
    uint8_t pb[160] = {0};
    if (gAccel.enabled) {
        const size_t n = qsh_pb_encode_client_disable(pb, sizeof pb, gAccel.suid);
        if (!n || send_pb(pb, n) != 0) return 1; /* queue full, keep the SUID for retry */
    }
    accel_reset();
    if (wanted) {
        const size_t n = qsh_pb_encode_suid_lookup(pb, sizeof pb, "accel");
        if (n) (void)send_pb(pb, n);
        gAccel.deadline = now + 3000u;
    }
    return wanted;
}

static void cct_reset(void)
{
    gCct.suid = (QshSuid){0, 0};
    gCct.enabled = 0;
    gCct.filtered = 0;
    gCct.deadline = 0;
    __atomic_store_n(&gCctReading, 0u, __ATOMIC_RELEASE);
}

static int cct_wanted(uint64_t now)
{
    return now < __atomic_load_n(&gCctLease, __ATOMIC_ACQUIRE) &&
           __atomic_load_n(&gAls.display_active, __ATOMIC_ACQUIRE);
}

static int cct_service(uint64_t now)
{
    const int wanted = cct_wanted(now);
    if (!wanted && !gCct.deadline) return 0;
    if (!gAls.svc_up || (wanted && now < gCct.deadline)) return wanted;
    uint8_t pb[160] = {0};
    if (gCct.enabled) {
        const size_t n = qsh_pb_encode_client_disable(pb, sizeof pb, gCct.suid);
        if (!n || send_pb(pb, n) != 0) return 1;
    }
    cct_reset();
    if (wanted) {
        const size_t n = qsh_pb_encode_suid_lookup(pb, sizeof pb, "cct_front");
        if (n) (void)send_pb(pb, n);
        gCct.deadline = now + 5000u;
    }
    return wanted;
}

int sheng_orientation_service(void)
{
    if (!gAls.mode) return 0;
    const uint64_t now = now_ms();
    const int accel = accel_service(now);
    const int cct = cct_service(now);
    return accel || cct;
}

static int cct_event(const QshEventParsed *ev)
{
    const uint64_t now = now_ms();
    if (ev->has_suid_resp && str_eq(ev->suid_data_type, "cct_front")) {
        if (!cct_wanted(now) || gCct.enabled ||
            ev->src_suid.low != QSH_SUID_LOOKUP_LOW || ev->src_suid.high != QSH_SUID_LOOKUP_HIGH ||
            (!ev->found_suid.low && !ev->found_suid.high) ||
            (gAls.has_suid && qsh_suid_eq(gAls.als_suid, ev->found_suid)) ||
            (gAccel.enabled && qsh_suid_eq(gAccel.suid, ev->found_suid))) return 1;
        uint8_t pb[128] = {0};
        const size_t n = qsh_pb_encode_on_change_enable(pb, sizeof pb, ev->found_suid);
        if (n && send_pb(pb, n) == 0) {
            gCct.suid = ev->found_suid;
            gCct.enabled = 1;
            gCct.deadline = now + 5000u;
        }
        return 1;
    }
    if (!gCct.enabled || !qsh_suid_eq(ev->src_suid, gCct.suid)) return 0;
    if (!cct_wanted(now)) return 1;
    uint32_t milli = 0;
    if (ev->error_code || (ev->has_sensor_data && (!ev->data_count || !ev->accuracy || ev->accuracy > 3u ||
        !qsh_f32_bits_to_millilux(ev->data_bits[0], &milli) || milli < 1000000u || milli > 15000000u))) {
        __atomic_store_n(&gCctReading, 0u, __ATOMIC_RELEASE);
        gCct.filtered = 0;
        gCct.deadline = now + 5000u;
    } else if (ev->has_sensor_data) {
        const uint32_t kelvin = (milli + 500u) / 1000u;
        const uint32_t old = gCct.filtered;
        const uint32_t delta = old > kelvin ? old - kelvin : kelvin - old;
        if (!old) gCct.filtered = kelvin;
        else if (delta >= 120u) gCct.filtered = (old * 3u + kelvin + 2u) / 4u;
        __atomic_store_n(&gCctReading, (now << 16) | gCct.filtered, __ATOMIC_RELEASE);
        gCct.deadline = now + 60000u;
    }
    return 1;
}

static int accel_event(const QshEventParsed *ev)
{
    const uint64_t now = now_ms();
    if (ev->has_suid_resp && str_eq(ev->suid_data_type, "accel")) {
        if (!accel_wanted(now) || gAccel.enabled || !gAccel.deadline ||
            ev->src_suid.low != QSH_SUID_LOOKUP_LOW || ev->src_suid.high != QSH_SUID_LOOKUP_HIGH ||
            (!ev->found_suid.low && !ev->found_suid.high) ||
            (gAls.has_suid && qsh_suid_eq(ev->found_suid, gAls.als_suid)) ||
            (gCct.enabled && qsh_suid_eq(gCct.suid, ev->found_suid))) return 1;
        uint8_t pb[128] = {0};
        /* 0x41200000 encodes 10 Hz. No accelerometer wake-ups during sleep. */
        const size_t n = qsh_pb_encode_sensor_cfg_ex(pb, sizeof pb, ev->found_suid, 0x41200000u,
                                                     QSH_CLIENT_PROC_SSC, QSH_DELIVERY_NO_WAKEUP);
        if (n && send_pb(pb, n) == 0) {
            gAccel.suid = ev->found_suid;
            gAccel.enabled = 1;
            gAccel.deadline = now + 3000u;
        }
        return 1;
    }
    if (!gAccel.enabled || !qsh_suid_eq(ev->src_suid, gAccel.suid)) return 0;
    if (ev->has_sensor_data && accel_wanted(now)) {
        const uint32_t angle = sheng_orientation_sample(&gAccel.filter, ev->data_bits, ev->data_count, now);
        if (ev->data_count == 3u) gAccel.deadline = now + 3000u;
        const uint64_t snapshot = angle == SHENG_ROTATION_UNKNOWN ? 0u : (now << 9) | angle;
        __atomic_store_n(&gOrientation, snapshot, __ATOMIC_RELEASE);
    }
    return 1;
}

/* Keep the ALS stream alive under NO_WAKEUP delivery when the panel turns off.
 * The accelerometer is explicitly disabled and rearmed on demand. */

static void als_event(QshEventParsed ev)
{
    if (gAccel.deadline && accel_event(&ev)) return;
    if (gCct.deadline && cct_event(&ev)) return;
    native_als_ev_stats[4] = (uint32_t)ev.src_suid.low;
    if (ev.error_code) native_als_ev_stats[7] = ev.error_code;
    const uint32_t rec = ev.ev_count < 8u ? ev.ev_count : 8u;
    for (uint32_t i = 0; i < rec; i++) {
        const uint32_t seq = native_als_ev_stats[6];
        native_als_ev_stats[8u + (seq & 7u)] = ev.ev_msg_ids[i];
        native_als_ev_stats[6] = seq + 1u;
        pkt_log_event(ev.ev_msg_ids[i], (uint32_t)ev.src_suid.low, ev.ev_plens[i], ev.ev_pay[i]);
    }

    const uint32_t mseq = __atomic_load_n(&gAls.manual_seq, __ATOMIC_ACQUIRE);
    if (mseq != gAls.seen_manual_seq) {
        gAls.seen_manual_seq = mseq;
        const int32_t mn = __atomic_load_n(&gAls.manual_nits, __ATOMIC_RELAXED);
        sheng_als_ctrl_manual(&gAls.ctrl, mn, now_ms());
    }

    const int active = __atomic_load_n(&gAls.display_active, __ATOMIC_ACQUIRE) != 0u;
    gAls.ctrl.display_active = (uint8_t)active;

    if (ev.has_suid_resp && str_eq(ev.suid_data_type, SHENG_ALS_DATA_TYPE)) {
        native_als_ev_stats[2] = (uint32_t)ev.found_suid.low;
        native_als_ev_stats[3] = (uint32_t)ev.found_suid.high;
        if ((!ev.found_suid.low && !ev.found_suid.high) ||
            (gCct.enabled && qsh_suid_eq(ev.found_suid, gCct.suid)) ||
            (gAccel.enabled && qsh_suid_eq(ev.found_suid, gAccel.suid))) return;
        gAls.als_suid = ev.found_suid;
        gAls.has_suid = 1;
        native_als_stats[1] = 4;
        send_enable();
        return;
    }

    if (ev.has_sensor_data && ev.data_count >= 1u && gAls.has_suid && !qsh_suid_eq(ev.src_suid, gAls.als_suid)) {
        native_als_ev_stats[5] = native_als_ev_stats[5] + 1u;
        return;
    }
    if (ev.has_sensor_data && ev.data_count >= 1u && gAls.has_suid && qsh_suid_eq(ev.src_suid, gAls.als_suid)) {
        if (!active) {
            native_als_stats[12]++;
            return;
        }
        uint32_t mlux = 0;
        if (!qsh_f32_bits_to_millilux(ev.data_bits[0], &mlux)) {
            __atomic_store_n(&gExposureOk, 0u, __ATOMIC_RELEASE);
            native_als_stats[5]++;
            return;
        }
        native_als_stats[1] = 6;
        native_als_stats[6]++;
        native_als_stats[8] = (int32_t)mlux;
        __atomic_store_n(&gExposureOk, mlux >= 5000u && mlux <= 40000000u, __ATOMIC_RELEASE);

        if (&sheng_als_hid_report_lux) sheng_als_hid_report_lux(mlux);

        int32_t target_16_16 = 0;
        const int update = sheng_als_ctrl_sample(&gAls.ctrl, mlux, now_ms(), &target_16_16);
        native_als_stats[9] = (int32_t)gAls.ctrl.smoothed_mnits;
        const int hid_owned = (&sheng_als_hid_active && sheng_als_hid_active());
        if (update) {
            native_als_stats[10] = (int32_t)((uint32_t)target_16_16 >> 16);
            if (gAls.mode == 2u && !hid_owned && &sheng_backlight_set_als && gAls.ctrl.display_active) {
                sheng_backlight_set_als(target_16_16);
                native_als_stats[11]++;
            }
        }
    }
}

/* A batched SNS indication can contain several events or a second source.
 * Validate the complete packet before use, then decode each event against
 * its own SUID. Never combine samples or let acceleration feed brightness. */
static void als_receive(void *ctx, QcomQrtr *q, uint32_t port, uint32_t node, uint32_t from_port,
                        const uint8_t *data, uint32_t length)
{
    (void)ctx;
    (void)q;
    (void)port;
    if (!gAls.mode || !data || !length || !gAls.svc_up ||
        node != gAls.remote_node || from_port != gAls.remote_port) return;
    if (data[0] == QSH_QMI_TYPE_RESP) {
        uint32_t res_err = 0;
        native_als_ev_stats[0] = native_als_ev_stats[0] + 1u;
        if (qsh_qmi_extract_resp_err(data, length, &res_err) == 0) native_als_ev_stats[1] = res_err;
        return;
    }
    if (data[0] != QSH_QMI_TYPE_IND) return;
    const uint8_t *pb = NULL;
    size_t pb_len = 0;
    uint64_t client_id = 0;
    QshEventParsed ev;
    if (qsh_qmi_extract_ind_pb(data, length, &client_id, &pb, &pb_len) != 0 ||
        qsh_pb_parse_client_event(pb, pb_len, &ev) != 0) {
        native_als_stats[5]++;
        return;
    }
    native_als_stats[4]++;
    if (ev.ev_count <= 1u) {
        als_event(ev);
        return;
    }
    qshpb_reader r;
    qshpb_reader_init(&r, pb, pb_len);
    QshSuid source = {0, 0};
    while (r.pos < pb_len) {
        const size_t start = r.pos;
        uint32_t field = 0, wire = 0;
        if (qshpb_next_field(&r, &field, &wire) != QSHPB_OK || qshpb_skip(&r, wire) != QSHPB_OK) return;
        if (wire != QSHPB_WT_LEN || (field != 1u && field != 2u)) continue;
        if (qsh_pb_parse_client_event(pb + start, r.pos - start, &ev) != 0) return;
        if (field == 1u) source = ev.src_suid;
        else {
            ev.src_suid = source;
            als_event(ev);
        }
    }
}

void sheng_als_link_down(void)
{
    if (!gAls.mode) return;
    accel_reset();
    cct_reset();
    __atomic_store_n(&gExposureOk, 0u, __ATOMIC_RELEASE);
    gAls.svc_up = 0;
    gAls.suid_req_sent = 0;
    gAls.has_suid = 0;
    gAls.sensor_enabled = 0;
    native_als_stats[1] = 1;
    native_als_stats[2] = -1;
    native_als_stats[3] = -1;
}

static void als_service_event(void *ctx, QcomQrtr *q, uint32_t service, uint32_t instance,
                              uint32_t node, uint32_t port, int added)
{
    (void)ctx;
    (void)q;
    (void)instance;
    if (!gAls.mode || service != QSH_SNS_CLIENT_SVC_ID) return;
    if (!added) {
        if (node == gAls.remote_node && port == gAls.remote_port) sheng_als_link_down();
        return;
    }
    if (gAls.svc_up && gAls.remote_node == node && gAls.remote_port == port) return;
    accel_reset();
    cct_reset();
    __atomic_store_n(&gExposureOk, 0u, __ATOMIC_RELEASE);
    gAls.remote_node = node;
    gAls.remote_port = port;
    gAls.svc_up = 1;
    gAls.suid_req_sent = 0;
    gAls.has_suid = 0;
    gAls.sensor_enabled = 0;
    native_als_stats[1] = 2;
    native_als_stats[2] = (int32_t)node;
    native_als_stats[3] = (int32_t)port;
    send_suid_lookup();
    if ((__atomic_load_n(&gRotationLease, __ATOMIC_ACQUIRE) & SHENG_ROTATION_SUBSCRIBE) ||
        __atomic_load_n(&gCctLease, __ATOMIC_ACQUIRE))
        (void)sheng_orientation_service();
}

int sheng_als_enabled(void)
{
    return gAls.mode != 0u;
}

void sheng_als_notify_manual(int32_t nits_16_16)
{
    if (!__atomic_load_n(&gAls.mode, __ATOMIC_ACQUIRE)) return;
    __atomic_store_n(&gAls.manual_nits, nits_16_16, __ATOMIC_RELAXED);
    __atomic_add_fetch(&gAls.manual_seq, 1u, __ATOMIC_RELEASE);
    native_als_stats[13]++;
}

void sheng_als_notify_display(int active)
{
    if (!__atomic_load_n(&gAls.mode, __ATOMIC_ACQUIRE)) return;
    const uint32_t next = active ? 1u : 0u;
    __atomic_store_n(&gAls.display_active, next, __ATOMIC_RELEASE);
    if (!next) __atomic_store_n(&gExposureOk, 0u, __ATOMIC_RELEASE);
    if (&sheng_orientation_wake && ((__atomic_load_n(&gRotationLease, __ATOMIC_ACQUIRE) & SHENG_ROTATION_SUBSCRIBE) ||
        __atomic_load_n(&gCctLease, __ATOMIC_ACQUIRE)))
        sheng_orientation_wake();
    native_als_stats[14] = (int32_t)next;
}

void sheng_als_attach(void)
{
    uint32_t mode = 0u;
    if (&PE_parse_boot_argn) PE_parse_boot_argn("als", &mode, (int)sizeof mode);
    if (mode > 2u) mode = 0u;
    gAls = (ShengAlsState){0};
    accel_reset();
    cct_reset();
    __atomic_store_n(&gCctLease, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gExposureOk, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gRotationLease, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&gDisplayAngle, 0u, __ATOMIC_RELEASE);
    gAls.mode = mode;
    gAls.display_active = 1u;
    sheng_als_ctrl_init(&gAls.ctrl);
    native_als_stats[0] = (int32_t)mode;
    native_als_stats[2] = -1;
    native_als_stats[3] = -1;
    native_als_stats[14] = 1;
    for (unsigned i = 0; i < 16u; ++i) native_als_ev_stats[i] = 0u;
    gAlsPktPos = 0u;
    gAlsPktCount = 0u;
    native_als_pkt_log[0] = '\0';
    if (!mode) return;

    if (sheng_qrtr_register_port(0u, 0u, SHENG_ALS_CLIENT_PORT, als_receive, NULL) != 0) {
        native_als_stats[1] = -1;
        gAls.mode = 0u;
        return;
    }
    sheng_qrtr_set_service_hook(als_service_event, NULL);
    native_als_stats[1] = 1;
}
