// SPDX-License-Identifier: BSD-2-Clause-Patent
// The native client owns EAP, Start and Logoff only. Read fragmented
// headers outside the spinlock, then check the same epoch and selection
// before accepting ownership. Revalidate the entire PDU at dispatch.
static int sheng_eap_tx_locked(struct tx_slot *slot)
{
    if (!sheng_eap.target.session) return status.state == NW_STA_UP;
    const unsigned saved_epoch = epoch;
    const u64 session = sheng_eap.target.session;
    u8 header[ETH_HLEN + 9];
    const size_t n = min_t(size_t, slot->length, sizeof header);
    lx_shared_spin_unlock(&boundary_lock);
    int error = slot->reader ? slot->reader(slot->context, 0, header, n) : 0;
    if (!slot->reader) memcpy(header, slot->copy, n);
    lx_shared_spin_lock(&boundary_lock);
    if (error || stopping || !tx_ring || saved_epoch != epoch || session != sheng_eap.target.session ||
        !sheng_eap_live_locked(&sheng_eap.target) ||
        (status.state != NW_STA_KEYS && status.state != NW_STA_UP)) return 0;
    if (sheng_eap_be16(header + 12) != ETH_P_PAE) return status.state == NW_STA_UP;
    if (n < ETH_HLEN + 4 || !ether_addr_equal(header + 6, status.mac) ||
        !sheng_eap_destination(header, status.bssid) || !header[14] || header[14] > 3 ||
        header[15] > 2 || sheng_eap_be16(header + 16) != slot->length - (ETH_HLEN + 4)) return 0;
    if (header[15] ? slot->length != ETH_HLEN + 4 :
        (n < sizeof header || header[18] != 2 || !header[22] ||
         sheng_eap_be16(header + 20) != slot->length - (ETH_HLEN + 4))) return 0;
    slot->native_eap = true;
    return 1;
}

// cfg80211 control TX takes the wiphy mutex. Never call it from the
// ordinary bottom-half transmitter, which can run inside lx_pump().
static void sheng_eap_transmit(void)
{
    for (unsigned budget = 0; budget < 8; ++budget) {
        lx_shared_spin_lock(&boundary_lock);
        if (!tx_count || !tx_ring || !tx_ring[tx_head].native_eap) {
            lx_shared_spin_unlock(&boundary_lock);
            return;
        }
        const struct tx_slot item = tx_ring[tx_head];
        tx_head = (tx_head + 1u) & NW_TX_RING_MASK;
        --tx_count;
        tx_bytes -= item.length;
        ++tx_dequeued;
        ++tx_batch_packets;
        ++tx_batches;
        const u64 session = sheng_eap.target.session;
        const int allowed = item.epoch == epoch && sheng_eap_live_locked(&sheng_eap.target) &&
                            (status.state == NW_STA_KEYS || status.state == NW_STA_UP);
        lx_shared_spin_unlock(&boundary_lock);
        if (allowed) {
            u8 *frame = item.copy ? item.copy : kmalloc(item.length, GFP_KERNEL);
            if (frame) {
                if (!item.reader || !item.reader(item.context, 0, frame, item.length))
                    nw_cfg80211_tx_external_eapol(session, frame, item.length);
                if (!item.copy) { memzero_explicit(frame, item.length); kfree(frame); }
            }
        }
        if (item.release) item.release(item.context);
        if (item.copy) { memzero_explicit(item.copy, item.length); lx_free(item.copy); }
    }
}
