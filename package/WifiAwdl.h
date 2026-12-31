/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Kernel entry points for macOS software AWDL (awdl0). */
#ifndef SHENG_WIFI_AWDL_H
#define SHENG_WIFI_AWDL_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

void sheng_wifi_awdl_start(const uint8_t primary_mac[6]);
/* False asks the station worker to retry a late controller without blocking en0. */
bool sheng_wifi_awdl_try_start(const uint8_t primary_mac[6]);
int sheng_wifi_awdl_ready(void);
int sheng_wifi_sta_2ghz(void);
void sheng_wifi_awdl_sleep_quiesce(void);
void sheng_wifi_awdl_radio_power(int on);
void sheng_wifi_awdl_panel_power(int on);

#ifdef __cplusplus
}
#endif

#endif /* SHENG_WIFI_AWDL_H */
