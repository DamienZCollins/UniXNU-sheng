// SPDX-License-Identifier: BSD-2-Clause-Patent
// Serialized by the existing supplicant event loop. A single early M1 may
// race the native PMK notification. Its lifetime is bounded by this attempt.
static void sheng_eap_reset(struct sheng_driver *driver)
{
    if (driver->eap.target.session)
        nw_sheng_eap_forget(driver->context, &driver->eap.target);
    forced_memzero(&driver->eap, sizeof driver->eap);
}

static void sheng_eap_failure(struct sheng_driver *driver)
{
    sheng_eap_reset(driver);
    nw_sheng_report_auth_failure(driver);
}

static int sheng_eap_select(struct sheng_driver *driver, const struct nw_control_view *view)
{
    struct sheng_eap_target t = {0};
    int mode = sheng_eap_selection(view, &t);
    if (mode < 0 || (mode && (t.generation != driver->generation ||
        t.owner != nw_control_client_session(driver->client)))) {
        nw_sheng_report_request_failure(driver, NW_CONTROL_JOIN_REQUEST, NW_CONTROL_INVALID);
        return -1;
    }
    if (mode) driver->eap.target = t;
    return 0;
}

static void sheng_eap_pmk(struct sheng_driver *driver, const struct nw_control_view *view)
{
    const struct sheng_eap_target *t = &driver->eap.target;
    size_t n;
    const u8 *pmk = nw_control_get(view, NW_CONTROL_ATTR_KEY, &n);
    if (view->header.kind != NW_CONTROL_EVENT || view->header.operation != NW_CONTROL_SET_PMK ||
        nw_control_get(view, NW_CONTROL_ATTR_PASSWORD, NULL) ||
        !t->session || !driver->eap.associated || driver->eap.installed || view->header.status ||
        !sheng_eap_token(t, view) || os_memcmp(driver->bssid, t->peer, ETH_ALEN)) return;
    if (nw_sheng_eap_install(driver->context, t, pmk, n)) {
        sheng_eap_failure(driver);
        return;
    }
    driver->eap.installed = 1;
    if (driver->eap.length) {
        union wpa_event_data event;
        os_memset(&event, 0, sizeof event);
        event.eapol_rx.src = t->peer;
        event.eapol_rx.data = driver->eap.first;
        event.eapol_rx.data_len = driver->eap.length;
        event.eapol_rx.encrypted = FRAME_NOT_ENCRYPTED;
        event.eapol_rx.link_id = -1;
        driver->eap.length = 0;
        wpa_supplicant_event(driver->context, EVENT_EAPOL_RX, &event);
        forced_memzero(driver->eap.first, sizeof driver->eap.first);
    }
}

static int sheng_eap_deliver(struct sheng_driver *driver, const struct nw_control_view *view,
                             const union wpa_event_data *event)
{
    const struct sheng_eap_target *t = &driver->eap.target;
    const u8 *p = event->eapol_rx.data;
    const size_t n = event->eapol_rx.data_len;
    if (view->header.kind != NW_CONTROL_EVENT || view->header.operation != NW_CONTROL_RX_EAPOL ||
        !sheng_eap_same(t, view) || view->header.status || !driver->eap.associated ||
        os_memcmp(event->eapol_rx.src, t->peer, ETH_ALEN) ||
        os_memcmp(driver->bssid, t->peer, ETH_ALEN) || !sheng_eap_key(p, n)) return 0;
    if (driver->eap.installed) return 1;
    const unsigned info = sheng_eap_be16(p + 5);
    if (driver->eap.length || n > sizeof driver->eap.first ||
        event->eapol_rx.encrypted != FRAME_NOT_ENCRYPTED ||
        (info & ~WPA_KEY_INFO_TYPE_MASK) != (WPA_KEY_INFO_KEY_TYPE | WPA_KEY_INFO_ACK)) return 0;
    os_memcpy(driver->eap.first, p, n);
    driver->eap.length = n;
    return 0;
}
