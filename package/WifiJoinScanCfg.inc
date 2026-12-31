// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included only by the sheng copy of nw_cfg80211_control.c. These callbacks
// are serialized on the wireless worker. The control owner and generation
// already separate attempts, even when the network name stays the same.
#include "WifiJoinScan.h"

static struct {
  uint64_t session, generation;
  u8 ssid[32], bssid[ETH_ALEN], ssid_len;
  bool fixed, first;
} sheng_open;

static bool sheng_open_active(void) {
  return owner && sheng_open.session == owner && sheng_open.generation == generation;
}

static void sheng_open_event(const struct nw_control_view *view) {
  unsigned op = view->header.operation;
  if (op != NW_CONTROL_JOIN_REQUEST && op != NW_CONTROL_DISCONNECT_REQUEST &&
      op != NW_CONTROL_DISCONNECTED && op != NW_CONTROL_POWER_REQUEST) return;
  memset(&sheng_open, 0, sizeof(sheng_open));
  if (op != NW_CONTROL_JOIN_REQUEST) return;
#ifdef NW_CONTROL_EXTERNAL_EAP
  if (nw_control_get(view, NW_CONTROL_ATTR_EXTERNAL_EAP, NULL) ||
      nw_control_get(view, NW_CONTROL_ATTR_EAP_SESSION, NULL) ||
      nw_control_get(view, NW_CONTROL_ATTR_MFP, NULL)) return;
#endif
  size_t password_len, ssid_len, bssid_len;
  if (!nw_control_get(view, NW_CONTROL_ATTR_PASSWORD, &password_len) || password_len) return;
  const u8 *ssid = nw_control_get(view, NW_CONTROL_ATTR_SSID, &ssid_len);
  const u8 *bssid = nw_control_get(view, NW_CONTROL_ATTR_BSSID, &bssid_len);
  if (!ssid || !ssid_len || ssid_len > sizeof(sheng_open.ssid) ||
      (bssid && (bssid_len != ETH_ALEN || !is_valid_ether_addr(bssid)))) return;
  sheng_open.session = view->header.session;
  sheng_open.generation = view->header.generation;
  memcpy(sheng_open.ssid, ssid, ssid_len);
  sheng_open.ssid_len = ssid_len;
  if (bssid) { memcpy(sheng_open.bssid, bssid, ETH_ALEN); sheng_open.fixed = true; }
  sheng_open.first = true;
}

static bool sheng_first_open_scan(const struct cfg80211_scan_request *req) {
  if (!sheng_open_active() || !sheng_open.first) return false;
  for (int i = 0; i < req->n_ssids; ++i)
    if (req->ssids[i].ssid_len == sheng_open.ssid_len &&
        !memcmp(req->ssids[i].ssid, sheng_open.ssid, sheng_open.ssid_len)) return true;
  return false;
}

// Called only for an unscoped first directed scan. Keep every channel's
// regulatory flags intact. If only passive channels exist, leave the full
// search in place. Retries and user-specified frequency lists stay intact.
static void sheng_open_channels(struct cfg80211_scan_request *req, const struct wiphy *wiphy) {
  const unsigned bands[] = { NL80211_BAND_5GHZ, NL80211_BAND_2GHZ };
  unsigned n = 0;
  for (unsigned k = 0; k < 2; ++k) {
    const struct ieee80211_supported_band *band = wiphy->bands[bands[k]];
    if (!band) continue;
    for (int i = 0; i < band->n_channels; ++i) {
      struct ieee80211_channel *c = &band->channels[i];
      if (c->flags & (IEEE80211_CHAN_DISABLED | IEEE80211_CHAN_NO_20MHZ |
                      IEEE80211_CHAN_RADAR | IEEE80211_CHAN_NO_IR)) continue;
      req->channels[n++] = c;
    }
  }
  if (n) req->n_channels = n;
}

static bool sheng_open_peer(const struct cfg80211_bss *bss, const u8 *ssid, size_t ssid_len) {
  if (ssid_len != sheng_open.ssid_len || memcmp(ssid, sheng_open.ssid, ssid_len) ||
      (sheng_open.fixed && !ether_addr_equal(bss->bssid, sheng_open.bssid)) ||
      (bss->capability & 3u) != 1 || !bss->channel ||
      (bss->channel->band != NL80211_BAND_2GHZ && bss->channel->band != NL80211_BAND_5GHZ) ||
      (bss->channel->flags & (IEEE80211_CHAN_DISABLED | IEEE80211_CHAN_NO_20MHZ))) return false;
  rcu_read_lock();
  const struct cfg80211_bss_ies *ies = rcu_dereference(bss->ies);
  bool allowed = ies && sheng_wifi_join_open_ies(bss->capability, ies->data, ies->len);
  rcu_read_unlock();
  return allowed;
}
