// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included by the sheng copy of nw_mainline.c. All access to sheng_eap
// is under boundary_lock. Only the wireless worker publishes events.
static struct {
    struct sheng_eap_target target;
    u8 pmk[32];
    bool pending, sent;
} sheng_eap;
static u64 sheng_eap_last_session;
static u64 sheng_join_owner, sheng_join_generation;
// Keep the receive guard through teardown until a new ordinary join.
static bool sheng_eap_guard;

uint64_t nw_wifi_external_eap_session(void)
{
    lx_shared_spin_lock(&boundary_lock);
    u64 session = stopping || radio.pending || !radio.enabled ? 0 : sheng_eap.target.session;
    lx_shared_spin_unlock(&boundary_lock);
    return session;
}

int nw_wifi_external_eap_active(void)
{
    return nw_wifi_external_eap_session() != 0;
}

// After an external selection, neither dropping its token nor clearing the
// UI request is enough to make the old generation an ordinary connection.
static bool sheng_join_current_locked(u64 owner, u64 generation)
{
    return owner && generation && sheng_join_owner == owner && sheng_join_generation == generation &&
           !stopping && radio.enabled && !radio.pending && !teardown_active &&
           ui.operation != NW_CONTROL_DISCONNECT_REQUEST && ui.operation != NW_CONTROL_JOIN_REQUEST &&
           status.state >= NW_STA_AUTH;
}

int nw_sheng_ordinary_live(uint64_t owner, uint64_t generation, int require_association)
{
    lx_shared_spin_lock(&boundary_lock);
    bool ok = !sheng_eap_guard && (!sheng_eap_last_session ||
        (sheng_join_current_locked(owner, generation) && (!require_association ||
         status.state == NW_STA_KEYS || status.state == NW_STA_UP)));
    lx_shared_spin_unlock(&boundary_lock);
    return ok;
}

static bool sheng_station_event_locked(unsigned op, const struct nw_control_view *view)
{
    if (!sheng_eap_last_session) return true;
    switch (op) {
    case NW_CONTROL_REPORT_RESULT: {
        uint32_t reason;
        if (!nw_control_get_u32(view, NW_CONTROL_ATTR_REASON, &reason) &&
            reason == NW_CONTROL_SCAN_REQUEST) return true;
        break;
    }
    case NW_CONTROL_AUTHENTICATE:
    case NW_CONTROL_ASSOC_RESULT:
    case NW_CONTROL_SET_PORT:
    case NW_CONTROL_SET_OPERSTATE:
    case NW_CONTROL_DISCONNECTED:
        break;
    default:
        return true;
    }
    if (!sheng_join_current_locked(view->header.session, view->header.generation)) return false;
    if (op == NW_CONTROL_SET_PORT && status.state != NW_STA_KEYS && status.state != NW_STA_UP) return false;
    const struct sheng_eap_target *t = &sheng_eap.target;
    if (!t->session) return !sheng_eap_guard && !nw_control_get(view, NW_CONTROL_ATTR_EAP_SESSION, NULL);
    if (!sheng_eap_same(t, view)) return false;
    if (op == NW_CONTROL_AUTHENTICATE || op == NW_CONTROL_ASSOC_RESULT ||
        (op == NW_CONTROL_DISCONNECTED && view->header.operation == NW_CONTROL_DISCONNECTED)) {
        size_t n;
        const u8 *address = nw_control_get(view, NW_CONTROL_ATTR_BSSID, &n);
        if (!address || n != ETH_ALEN || !ether_addr_equal(address, t->peer)) return false;
        if (op == NW_CONTROL_AUTHENTICATE) {
            uint32_t frequency;
            const u8 *ssid = nw_control_get(view, NW_CONTROL_ATTR_SSID, &n);
            return status.state == NW_STA_AUTH &&
                !nw_control_get_u32(view, NW_CONTROL_ATTR_FREQUENCY, &frequency) &&
                sheng_eap_peer(t, address, ssid, n, frequency);
        }
    }
    return true;
}

static void sheng_eap_retire_locked(unsigned next_state)
{
    // The worker calls link_lost outside boundary_lock. Keep teardown
    // pending throughout that callback, even when a UI scan was queued.
    if (next_state == NW_STA_IDLE && sheng_eap.target.session && !stopping &&
        !radio.pending && ui.operation != NW_CONTROL_JOIN_REQUEST) {
        if (scan_waiting) { scan_waiting = false; scan_ack_pending = true; }
        active_scan_unscoped = false;
        memzero_explicit(&queued_scan, sizeof queued_scan);
        memzero_explicit(&ui, sizeof ui);
        ui.operation = NW_CONTROL_DISCONNECT_REQUEST;
    }
    memzero_explicit(&sheng_eap, sizeof sheng_eap);
    sheng_join_owner = sheng_join_generation = 0;
}

static int sheng_eap_live_locked(const struct sheng_eap_target *t)
{
    const struct sheng_eap_target *active = &sheng_eap.target;
    return !stopping && radio.enabled && !radio.pending && !teardown_active &&
           ui.operation != NW_CONTROL_DISCONNECT_REQUEST && t->session &&
           t->session == active->session && t->owner && t->owner == active->owner &&
           t->generation && t->generation == active->generation &&
           !memcmp(t->peer, active->peer, ETH_ALEN) && (!join_waiting || lx_now_ms() < join_deadline);
}

// Bind to the control owner only when JOIN is actually published. Neither
// socket replacement nor a new attempt may take over an earlier selection.
int nw_sheng_eap_bind(const struct sheng_eap_target *t)
{
    lx_shared_spin_lock(&boundary_lock);
    struct sheng_eap_target *a = &sheng_eap.target;
    int ok = !stopping && radio.enabled && !radio.pending && !teardown_active &&
             ui.operation == NW_CONTROL_JOIN_REQUEST && t->session == a->session &&
             t->upper == a->upper && t->pmf == a->pmf && status.state == NW_STA_AUTH &&
             sheng_eap_peer(a, t->peer, t->ssid, t->ssid_len, t->frequency);
    if (ok) {
        a->owner = t->owner;
        a->generation = t->generation;
    }
    lx_shared_spin_unlock(&boundary_lock);
    return ok;
}

int nw_sheng_eap_live(const struct sheng_eap_target *t, int associated, int pmk)
{
    lx_shared_spin_lock(&boundary_lock);
    int ok = sheng_eap_live_locked(t) && (!pmk || sheng_eap.sent) &&
             (associated ? ((status.state == NW_STA_KEYS || status.state == NW_STA_UP) &&
               ether_addr_equal(status.bssid, t->peer)) : status.state == NW_STA_AUTH);
    lx_shared_spin_unlock(&boundary_lock);
    return ok;
}

int nw_wifi_connect_enterprise(const u8 *ssid, size_t length, const u8 *address,
                               uint64_t session, uint32_t upper)
{
    if (!session || !ssid || !length || length > 32 || !sheng_eap_unicast(address) ||
        (upper != 4 && upper != 0x800)) return -EINVAL;
    struct sheng_eap_target target = { .session = session, .upper = upper, .ssid_len = length };
    memcpy(target.peer, address, ETH_ALEN);
    memcpy(target.ssid, ssid, length);
    lx_shared_spin_lock(&boundary_lock);
    if (stopping || !radio.enabled) { lx_shared_spin_unlock(&boundary_lock); return -ENETDOWN; }
    if (session <= sheng_eap_last_session || radio.pending || teardown_active || status.state >= NW_STA_AUTH ||
        (ui.operation && ui.operation != NW_CONTROL_SCAN_REQUEST)) {
        lx_shared_spin_unlock(&boundary_lock);
        return -EBUSY;
    }
    const u64 now = lx_boottime_ns() / 1000000ULL;
    for (unsigned i = 0; i < bss_count; ++i) {
        const struct nw_bss_info *b = &bsses[i];
        if (!ether_addr_equal(address, b->bssid) || b->ssid_len != length ||
            memcmp(ssid, b->ssid, length) || (b->caps & 0x13) != 0x11 ||
            !bss_heard[i] || now < bss_heard[i] || now - bss_heard[i] >= SHENG_WIFI_RESCAN_MS ||
            b->ie_len > sizeof b->ie || b->freq_mhz < 2412 || b->freq_mhz >= 5925) continue;
        const int mode = sheng_wifi_eap_hint(b->ie, b->ie_len, upper, ssid, length);
        if (!mode) continue;
        target.pmf = mode == 2;
        for (unsigned j = 0; j < channel_snap_count; ++j) {
            if (channels_snap[j].freq_mhz == b->freq_mhz && sheng_wifi_primary_flags(&channels_snap[j])) {
                target.frequency = b->freq_mhz;
                break;
            }
        }
        if (target.frequency) break;
    }
    if (!target.frequency) { lx_shared_spin_unlock(&boundary_lock); return -ENOENT; }
    if (scan_waiting) { scan_waiting = false; scan_ack_pending = true; }
    active_scan_unscoped = false;
    memzero_explicit(&queued_scan, sizeof queued_scan);
    memzero_explicit(&ui, sizeof ui);
    ui.operation = NW_CONTROL_JOIN_REQUEST;
    ui.eap_session = session;
    ui.eap_upper = upper;
    ui.eap_pmf = target.pmf;
    ui.frequency = target.frequency;
    ui.has_bssid = 1;
    memcpy(ui.bssid, address, ETH_ALEN);
    ui.ssid_length = length;
    memcpy(ui.ssid, ssid, length);
    clear_connection(NW_STA_AUTH);
    sheng_eap.target = target;
    sheng_eap_last_session = session;
    WRITE_ONCE(sheng_eap_guard, true);
    status.ssid_len = length;
    memcpy(status.ssid, ssid, length);
    epoch++;
    join_waiting = true;
    join_deadline = lx_now_ms() + 30000;
    sync_p2p_coex_locked();
    request_p2p_preempt_locked(NW_ROC_END_PREEMPT_ROAM);
    lx_shared_spin_unlock(&boundary_lock);
    return 0;
}

static int sheng_eap_encode_join(struct nw_control_builder *b, const struct ui_request *req)
{
    if (!req->eap_session) return nw_control_put(b, NW_CONTROL_ATTR_PASSWORD, req->password, req->password_length);
    return req->password_length || !req->has_bssid ||
        nw_control_put_u64(b, NW_CONTROL_ATTR_EAP_SESSION, req->eap_session) ||
        nw_control_put_u32(b, NW_CONTROL_ATTR_EXTERNAL_EAP, req->eap_upper) ||
        nw_control_put_u32(b, NW_CONTROL_ATTR_MFP, req->eap_pmf);
}

int nw_wifi_set_pmk(const u8 *pmk, size_t length, const u8 *address, uint64_t session)
{
    if (!pmk || length != sizeof sheng_eap.pmk || !session || !sheng_eap_unicast(address)) return -EINVAL;
    lx_shared_spin_lock(&boundary_lock);
    const struct sheng_eap_target *t = &sheng_eap.target;
    if (session != t->session || !sheng_eap_live_locked(t) || !join_waiting || status.state != NW_STA_KEYS ||
        !ether_addr_equal(address, t->peer) || !ether_addr_equal(address, status.bssid) ||
        sheng_eap.pending || sheng_eap.sent) {
        lx_shared_spin_unlock(&boundary_lock);
        return -ENOTCONN;
    }
    memcpy(sheng_eap.pmk, pmk, length);
    sheng_eap.pending = true;
    join_deadline = lx_now_ms() + 15000;
    lx_shared_spin_unlock(&boundary_lock);
    return 0;
}

static void sheng_eap_publish_pmk(void)
{
    u8 bytes[128];
    struct nw_control_builder b;
    lx_shared_spin_lock(&boundary_lock);
    if (!sheng_eap.pending) { lx_shared_spin_unlock(&boundary_lock); return; }
    const struct sheng_eap_target target = sheng_eap.target;
    int failure = !sheng_eap_live_locked(&target) || status.state != NW_STA_KEYS ||
        !ether_addr_equal(target.peer, status.bssid) ||
        nw_control_begin(&b, bytes, sizeof bytes, NW_CONTROL_EVENT, NW_CONTROL_SET_PMK,
                         0, target.owner, target.generation, NW_CONTROL_OK) ||
        nw_control_put_u64(&b, NW_CONTROL_ATTR_EAP_SESSION, target.session) ||
        nw_control_put(&b, NW_CONTROL_ATTR_BSSID, target.peer, ETH_ALEN) ||
        nw_control_put(&b, NW_CONTROL_ATTR_KEY, sheng_eap.pmk, sizeof sheng_eap.pmk);
    memzero_explicit(sheng_eap.pmk, sizeof sheng_eap.pmk);
    sheng_eap.pending = false;
    sheng_eap.sent = !failure;
    lx_shared_spin_unlock(&boundary_lock);
    if (!failure) failure = nw_cfg80211_event_send(&b);
    memzero_explicit(bytes, sizeof bytes);
    if (failure) {
        lx_shared_spin_lock(&boundary_lock);
        if (sheng_eap.target.session == target.session && sheng_eap.target.owner == target.owner &&
            sheng_eap.target.generation == target.generation) {
            sheng_eap.sent = false;
            join_deadline = 0;
        }
        lx_shared_spin_unlock(&boundary_lock);
    }
}
