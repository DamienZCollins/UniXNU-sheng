// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included by nw_cfg80211_control.c. The worker binds a selection to the
// current control owner and generation. Retain a revoked selection until
// teardown so a late RPC cannot use the personal or OPEN path.
static struct {
    struct sheng_eap_target target;
    bool associating, associated, pmk, authorized;
    unsigned pairwise, group, management;
} sheng_eap_cfg;

static bool sheng_eap_current(int associated, int require_pmk)
{
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    return t->session && owner == t->owner && generation == t->generation && radio_enabled &&
           primary && primary->ieee80211_ptr &&
           (!associated || (sheng_eap_cfg.associated && primary->ieee80211_ptr->connected &&
             ether_addr_equal(t->peer, primary->ieee80211_ptr->u.client.connected_addr))) &&
           (!require_pmk || sheng_eap_cfg.pmk) &&
           nw_sheng_eap_live(t, associated, require_pmk);
}

static bool sheng_eap_control_event(const struct nw_control_view *view)
{
    const unsigned op = view->header.operation;
    if (op == NW_CONTROL_JOIN_REQUEST) {
        struct sheng_eap_target next = {0};
        int mode = sheng_eap_selection(view, &next);
        if (mode < 0 || (mode && !nw_sheng_eap_bind(&next)) ||
            (!mode && nw_wifi_external_eap_active())) return false;
        memset(&sheng_eap_cfg, 0, sizeof sheng_eap_cfg);
        sheng_eap_cfg.target = next;
        return true;
    }
    if (op == NW_CONTROL_DISCONNECT_REQUEST || op == NW_CONTROL_POWER_REQUEST) {
        memset(&sheng_eap_cfg, 0, sizeof sheng_eap_cfg);
        return true;
    }
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    if (!t->session) {
        if (op == NW_CONTROL_SET_PMK) return false;
        if (op == NW_CONTROL_ASSOC_RESULT || op == NW_CONTROL_DISCONNECTED ||
            op == NW_CONTROL_AUTH_FRAME || op == NW_CONTROL_RX_EAPOL || op == NW_CONTROL_EAPOL_STATUS ||
            op == NW_CONTROL_ASSOC_TIMEOUT || op == NW_CONTROL_AUTH_TIMEOUT)
            return nw_sheng_ordinary_live(owner, generation, 0);
        return true;
    }
    if (!sheng_eap_same(t, view)) return false;
    if (op == NW_CONTROL_DISCONNECTED) {
        size_t n;
        const u8 *bssid = nw_control_get(view, NW_CONTROL_ATTR_BSSID, &n);
        if (!bssid || n != ETH_ALEN || !ether_addr_equal(bssid, t->peer)) return false;
        sheng_eap_cfg.authorized = false;
        sheng_eap_cfg.associating = sheng_eap_cfg.associated = sheng_eap_cfg.pmk = false;
        sheng_eap_cfg.pairwise = sheng_eap_cfg.group = sheng_eap_cfg.management = 0;
    }
    if (op == NW_CONTROL_SET_PMK) {
        size_t n;
        if (sheng_eap_cfg.pmk || !sheng_eap_current(1, 0) || !sheng_eap_token(t, view) ||
            !nw_control_get(view, NW_CONTROL_ATTR_KEY, &n) || n != 32) return false;
        sheng_eap_cfg.pmk = true;
    }
    if (op == NW_CONTROL_ASSOC_RESULT) {
        size_t n, len;
        uint32_t code, frequency;
        const u8 *bssid = nw_control_get(view, NW_CONTROL_ATTR_BSSID, &n);
        const u8 *ies = nw_control_get(view, NW_CONTROL_ATTR_REQUEST_IE, &len);
        if (!sheng_eap_cfg.associating || !sheng_eap_current(0, 0) || !bssid || n != ETH_ALEN ||
            !ether_addr_equal(t->peer, bssid) || nw_control_get_u32(view, NW_CONTROL_ATTR_STATUS_CODE, &code))
            return false;
        if (!code && (nw_control_get_u32(view, NW_CONTROL_ATTR_FREQUENCY, &frequency) ||
                      frequency != t->frequency || !sheng_eap_match_ies(t, ies, len, 1))) return false;
        sheng_eap_cfg.associating = false;
        sheng_eap_cfg.associated = !code;
    }
    return true;
}

static bool sheng_eap_bss(const struct cfg80211_bss *bss, const u8 *ssid, size_t n)
{
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    if (!t->session) return nw_sheng_ordinary_live(owner, generation, 0);
    if (!sheng_eap_current(0, 0) || !bss->channel || (bss->capability & 0x13) != 0x11 ||
        (bss->channel->flags & (IEEE80211_CHAN_DISABLED | IEEE80211_CHAN_NO_20MHZ)) ||
        !sheng_eap_peer(t, bss->bssid, ssid, n, bss->channel->center_freq)) return false;
    rcu_read_lock();
    const struct cfg80211_bss_ies *ies = rcu_dereference(bss->ies);
    bool ok = ies && sheng_eap_match_ies(t, ies->data, ies->len, 0);
    rcu_read_unlock();
    return ok;
}

static bool sheng_eap_associate(const struct nw_control_view *v, u32 pairwise, u32 group,
                                 u32 akm, u32 versions, u32 mfp)
{
    size_t n;
    const u8 *ies = nw_control_get(v, NW_CONTROL_ATTR_IE, &n);
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    u32 explicit_version;
    return sheng_eap_current(0, 0) && !sheng_eap_cfg.associated && sheng_eap_same(t, v) &&
           !nw_control_get_u32(v, NW_CONTROL_ATTR_WPA_VERSIONS, &explicit_version) &&
           explicit_version == versions && !nw_control_get(v, NW_CONTROL_ATTR_PREVIOUS_BSSID, NULL) &&
           sheng_eap_association(t, pairwise, group, akm, versions, mfp, ies, n);
}

// Track only successful installs. Deleting an old GTK during rekey leaves
// the current key intact. Neither SET_OPERSTATE nor PMK arrival grants data.
static int sheng_eap_key_request(const struct nw_control_view *v, u32 flags, u32 index, u32 cipher)
{
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    size_t n;
    const u8 *address = nw_control_get(v, NW_CONTROL_ATTR_BSSID, &n);
    const bool pair = (flags & NW_CONTROL_KEY_PAIRWISE) != 0;
    if (!sheng_eap_same(t, v) || index > 7 || (pair && (!address || n != ETH_ALEN ||
        !ether_addr_equal(address, t->peer))) || (!pair && address &&
        (n != ETH_ALEN || !is_broadcast_ether_addr(address)))) return 0;
    if (flags & NW_CONTROL_KEY_DELETE) return 1;
    if (!sheng_eap_current(1, 1) || !nw_control_get(v, NW_CONTROL_ATTR_KEY, &n) || n != 16) return 0;
    if (pair) return !index && cipher == WLAN_CIPHER_SUITE_CCMP;
    if (index < 4) return cipher == WLAN_CIPHER_SUITE_CCMP;
    return t->pmf && cipher == WLAN_CIPHER_SUITE_AES_CMAC;
}

static bool sheng_eap_keys_installed(void)
{
    return sheng_eap_cfg.pairwise && sheng_eap_cfg.group &&
           (!sheng_eap_cfg.target.pmf || (sheng_eap_cfg.management & 0x30));
}

static void sheng_eap_record_key(const struct nw_control_view *v)
{
    u32 flags, index;
    if (nw_control_get_u32(v, NW_CONTROL_ATTR_KEY_FLAGS, &flags) ||
        nw_control_get_u32(v, NW_CONTROL_ATTR_KEY_INDEX, &index) || index > 7) return;
    unsigned *mask = (flags & NW_CONTROL_KEY_PAIRWISE) ? &sheng_eap_cfg.pairwise :
                     index < 4 ? &sheng_eap_cfg.group : &sheng_eap_cfg.management;
    if (flags & NW_CONTROL_KEY_DELETE) *mask &= ~(1u << index);
    else *mask |= 1u << index;
    if (sheng_eap_cfg.authorized && !sheng_eap_keys_installed()) {
        // Immediately stop data and queue the worker's usual disconnect.
        // The callback is synchronous and cannot outlive this request.
        sheng_eap_cfg.authorized = sheng_eap_cfg.associated = sheng_eap_cfg.pmk = false;
        if (observer.event) observer.event(NW_CONTROL_DISCONNECTED, NW_CONTROL_NOT_READY, v);
    }
}

static bool sheng_eap_authorize(const struct nw_control_view *v)
{
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    if (!t->session)
        return nw_sheng_ordinary_live(owner, generation, 1) && !nw_control_get(v, NW_CONTROL_ATTR_EAP_SESSION, NULL);
    return sheng_eap_current(1, 1) && sheng_eap_token(t, v) && sheng_eap_keys_installed();
}

int nw_cfg80211_tx_external_eapol(uint64_t session, const uint8_t *frame, size_t length)
{
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    if (!frame || length < ETH_HLEN + 4 || length > 2000 || session != t->session ||
        !sheng_eap_current(1, 0) || sheng_eap_be16(frame + 12) != ETH_P_PAE ||
        !ether_addr_equal(frame + ETH_ALEN, primary->dev_addr) ||
        !sheng_eap_destination(frame, t->peer) ||
        !sheng_eap_native(frame + ETH_HLEN, length - ETH_HLEN, 1)) return -EINVAL;
    struct cfg80211_registered_device *rdev = wiphy_to_rdev(primary->ieee80211_ptr->wiphy);
    if (!rdev->ops->tx_control_port) return -EOPNOTSUPP;
    rtnl_lock();
    wiphy_lock(&rdev->wiphy);
    int result = -ENOTCONN;
    struct nw_wifi_status link;
    nw_wifi_status_get(&link);
    if (session == t->session && sheng_eap_current(1, 0) && ether_addr_equal(link.bssid, t->peer)) {
        u64 cookie = 0;
        result = rdev_tx_control_port(rdev, primary, frame + ETH_HLEN, length - ETH_HLEN, t->peer,
                                     cpu_to_be16(ETH_P_PAE), link.state == NW_STA_KEYS, -1, &cookie);
    }
    wiphy_unlock(&rdev->wiphy);
    rtnl_unlock();
    return result;
}

// The sender is checked before handing a frame to en0. Never send a native
// EAP packet to the supplicant, even if the network callback is unavailable.
static int sheng_eap_receive(const struct ethhdr *eth, u8 *payload, size_t n, bool unencrypted)
{
    const struct sheng_eap_target *t = &sheng_eap_cfg.target;
    if (!t->session) return nw_sheng_ordinary_live(owner, generation, 0) ? 0 : -1;
    if (!sheng_eap_current(1, 0) || sheng_eap_be16((const u8 *)eth + 12) != ETH_P_PAE ||
        !ether_addr_equal(eth->h_source, t->peer) ||
        !sheng_eap_destination(eth->h_dest, primary->dev_addr)) return -1;
    if (sheng_eap_key(payload, n)) return 0;
    // Some bridges pad short control frames to the Ethernet minimum.
    // Strip only a zero-filled tail and never pass padding to the system.
    if (n == 46) {
        size_t declared = 4u + sheng_eap_be16(payload + 2);
        if (declared > n) return -1;
        for (size_t i = declared; i < n; ++i) if (payload[i]) return -1;
        n = declared;
    }
    struct nw_wifi_status link;
    nw_wifi_status_get(&link);
    if ((link.state == NW_STA_UP && unencrypted) || !nw_events.rx ||
        !sheng_eap_native(payload, n, 0)) return -1;
    // The caller reserved at least ETH_HLEN bytes immediately before payload.
    memcpy(payload - ETH_HLEN, eth, ETH_HLEN);
    nw_events.rx(payload - ETH_HLEN, n + ETH_HLEN);
    if (nw_events.rx_flush) nw_events.rx_flush();
    return 1;
}
