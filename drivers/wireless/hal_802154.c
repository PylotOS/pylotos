/**
 * @file hal_802154.c
 * @brief Native ESP32-C6 IEEE 802.15.4 raw MAC C HAL driver (`hal.ieee802154`).
 *
 * Compiled strictly when `CONFIG_IEEE802154_ENABLED=y` (`--wireless-profile 802154|thread|zigbee`),
 * incurring 0 bytes on standard non-802.15.4 firmware images.
 */

#include "hal_wireless.h"

#include <stdlib.h>
#include <string.h>
#include "esp_heap_caps.h"
#include "sdkconfig.h"

#if CONFIG_IEEE802154_ENABLED && __has_include("esp_ieee802154.h")
#include "esp_ieee802154.h"
#define PYLOTOS_HAS_802154 1
#endif

#if PYLOTOS_HAS_802154
static hal_wdev_t s_z_dev;
static bool s_z_open = false;

void esp_ieee802154_receive_done(uint8_t *frame, esp_ieee802154_frame_info_t *frame_info) {
    if (!s_z_open || !frame) {
        return;
    }
    uint8_t flen = frame[0];
    if (flen > 0 && flen <= 127) {
        hal_wpkt_meta_t meta;
        memset(&meta, 0, sizeof(meta));
        meta.len = flen;
        if (frame_info) {
            meta.rssi = frame_info->rssi;
            meta.flags = frame_info->lqi;
        }
        if (hal_wring_push(&s_z_dev.rx_ring, frame + 1, flen, &meta)) {
            hal_wireless_notify_poll(&s_z_dev, 0x0001u);
        }
    }
    esp_ieee802154_receive_handle_done(frame);
}
#endif

esp_err_t hal_802154_open(uint8_t channel, uint16_t pan_id, uint16_t short_addr, hal_wdev_t **out_dev) {
#if PYLOTOS_HAS_802154
    if (channel < 11 || channel > 26) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_z_open) {
        (void)hal_802154_close();
    }
    memset(&s_z_dev, 0, sizeof(s_z_dev));
    s_z_dev.wclass = HAL_WCLASS_IEEE802154;
    s_z_dev.owner = HAL_OWNER_APP;
    s_z_dev.driver_name = "esp32c6_802154";
    size_t sz = hal_wring_storage_size(8, 128);
    s_z_dev.rx_storage = (uint8_t *)heap_caps_malloc(sz, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!s_z_dev.rx_storage) {
        return ESP_ERR_NO_MEM;
    }
    hal_wring_init(&s_z_dev.rx_ring, s_z_dev.rx_storage, 8, 128);

    esp_err_t err = esp_ieee802154_enable();
    if (err != ESP_OK) {
        free(s_z_dev.rx_storage);
        s_z_dev.rx_storage = NULL;
        return err;
    }
    (void)esp_ieee802154_set_channel(channel);
    (void)esp_ieee802154_set_panid(pan_id);
    (void)esp_ieee802154_set_short_address(short_addr);
    (void)esp_ieee802154_set_rx_when_idle(true);
    (void)esp_ieee802154_receive();
    s_z_dev.active = true;
    s_z_open = true;
    if (out_dev) {
        *out_dev = &s_z_dev;
    }
    return ESP_OK;
#else
    (void)channel;
    (void)pan_id;
    (void)short_addr;
    (void)out_dev;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_802154_close(void) {
#if PYLOTOS_HAS_802154
    if (s_z_open) {
        (void)esp_ieee802154_disable();
    }
    if (s_z_dev.rx_storage) {
        free(s_z_dev.rx_storage);
        s_z_dev.rx_storage = NULL;
    }
    s_z_open = false;
    s_z_dev.active = false;
#endif
    return ESP_OK;
}

esp_err_t hal_802154_send(const uint8_t *frame, size_t len) {
#if PYLOTOS_HAS_802154
    if (!s_z_open || !frame || len == 0 || len > 125) {
        return ESP_ERR_INVALID_ARG;
    }
    uint8_t buf[128];
    buf[0] = (uint8_t)len;
    memcpy(buf + 1, frame, len);
    esp_err_t err = esp_ieee802154_transmit(buf, true);
    if (err == ESP_OK) {
        s_z_dev.tx_count++;
    }
    return err;
#else
    (void)frame;
    (void)len;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

int32_t hal_802154_recv_into(uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *meta) {
#if PYLOTOS_HAS_802154
    if (!s_z_open) {
        return -1;
    }
    int32_t n = hal_wring_pop_into(&s_z_dev.rx_ring, dst, dst_cap, meta);
    if (hal_wring_count(&s_z_dev.rx_ring) == 0) {
        __sync_fetch_and_and(&s_z_dev.poll_flags, ~0x0001u);
    }
    return n;
#else
    (void)dst; (void)dst_cap; (void)meta;
    return -1;
#endif
}

hal_wdev_t *hal_802154_dev(void) {
#if PYLOTOS_HAS_802154
    return s_z_open ? &s_z_dev : NULL;
#else
    return NULL;
#endif
}
