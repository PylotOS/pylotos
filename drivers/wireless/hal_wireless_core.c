/**
 * @file hal_wireless_core.c
 * @brief PylotOS Wireless C HAL registry, pin guard, coexistence, Wi-Fi 6 TWT, BLE Coded PHY,
 *        ESP-NOW zero-copy driver, RF/NFC attach dispatcher, and soft-reset cleanup.
 */

#include "hal_wireless.h"

#include <stdlib.h>
#include <string.h>
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/portmacro.h"
#include "hal_bus.h"
#include "sdkconfig.h"

#if defined(__has_include)
#if __has_include("esp_coexist.h")
#include "esp_coexist.h"
#define PYLOTOS_HAS_COEX 1
#endif
#if CONFIG_SOC_WIFI_HE_SUPPORT && __has_include("esp_wifi_he.h")
#include "esp_wifi_he.h"
#define PYLOTOS_HAS_WIFI_HE 1
#endif
#if __has_include("esp_now.h")
#include "esp_now.h"
#define PYLOTOS_HAS_ESPNOW 1
#endif
#endif

#if (defined(PYLOTOS_ENABLE_RF_SX1262) && PYLOTOS_ENABLE_RF_SX1262) || \
    (defined(PYLOTOS_ENABLE_RF_CC1101) && PYLOTOS_ENABLE_RF_CC1101)
#define PYLOTOS_HAS_RF_CORE 1
#else
#define PYLOTOS_HAS_RF_CORE 0
#endif

#if defined(PYLOTOS_ENABLE_NFC) && PYLOTOS_ENABLE_NFC
#define PYLOTOS_HAS_NFC_CORE 1
#else
#define PYLOTOS_HAS_NFC_CORE 0
#endif

#if PYLOTOS_HAS_RF_CORE
static const char *TAG = "hal_wireless";
#endif

static hal_wireless_board_cfg_t s_board_cfg;
static bool s_board_cfg_set = false;
static hal_pin_guard_t s_pin_guard;
static hal_rf_reg_state_t s_rf_reg;
static bool s_core_inited = false;
static hal_wdev_t s_slots[HAL_PIN_GUARD_WIRELESS_SLOTS];
static bool s_ble_coded_phy = false;

/* Weak platform wakeup hook implemented in MicroPython binding (`mod_hal_wireless.c`). */
__attribute__((weak)) void hal_wireless_platform_wake(bool from_isr) {
    (void)from_isr;
}

static void ensure_core_init(void) {
    if (s_core_inited) {
        return;
    }
    s_core_inited = true;
    hal_pin_guard_init(&s_pin_guard, 0ULL, 0ULL);
    hal_rf_reg_init(&s_rf_reg, HAL_RF_REGION_EU868);
    memset(s_slots, 0, sizeof(s_slots));
    for (int i = 0; i < HAL_PIN_GUARD_WIRELESS_SLOTS; ++i) {
        s_slots[i].slot_id = i;
    }
}

void hal_wireless_register_board(const hal_wireless_board_cfg_t *cfg) {
    ensure_core_init();
    if (!cfg) {
        return;
    }
    s_board_cfg = *cfg;
    s_board_cfg_set = true;
    uint64_t exp_mask = 0ULL;
    for (size_t i = 0; i < cfg->exp_port_count && cfg->exp_ports; ++i) {
        for (int p = 0; p < 6; ++p) {
            if (cfg->exp_ports[i].pins[p] >= 0) {
                exp_mask |= hal_gpio_bit(cfg->exp_ports[i].pins[p]);
            }
        }
    }
    hal_pin_guard_init(&s_pin_guard, cfg->reserved_pin_mask, exp_mask);
}

const hal_wireless_board_cfg_t *hal_wireless_get_board_cfg(void) {
    ensure_core_init();
    return s_board_cfg_set ? &s_board_cfg : NULL;
}

hal_pin_guard_t *hal_wireless_pin_guard(void) {
    ensure_core_init();
    return &s_pin_guard;
}

hal_rf_reg_state_t *hal_wireless_rf_reg(void) {
    ensure_core_init();
    return &s_rf_reg;
}

void hal_wireless_notify_poll(hal_wdev_t *dev, uint32_t flags) {
    if (!dev) {
        return;
    }
    __sync_fetch_and_or(&dev->poll_flags, flags);
    hal_wireless_platform_wake(xPortInIsrContext() != 0);
}

hal_wdev_t *hal_wireless_get_slot(int slot_id) {
    ensure_core_init();
    if (slot_id < 0 || slot_id >= HAL_PIN_GUARD_WIRELESS_SLOTS) {
        return NULL;
    }
    return &s_slots[slot_id];
}

int hal_wireless_find_by_class(hal_wdev_class_t wclass) {
    ensure_core_init();
    for (int i = 0; i < HAL_PIN_GUARD_WIRELESS_SLOTS; ++i) {
        if (s_slots[i].active && s_slots[i].wclass == wclass) {
            return i;
        }
    }
    return -1;
}

static hal_wdev_t *alloc_slot(hal_wdev_class_t wclass, hal_wdev_owner_t owner) {
    ensure_core_init();
    for (int i = 0; i < HAL_PIN_GUARD_WIRELESS_SLOTS; ++i) {
        if (!s_slots[i].active) {
            memset(&s_slots[i], 0, sizeof(s_slots[i]));
            s_slots[i].slot_id = i;
            s_slots[i].wclass = wclass;
            s_slots[i].owner = owner;
            s_slots[i].active = true;
            return &s_slots[i];
        }
    }
    return NULL;
}

static void release_slot(hal_wdev_t *dev) {
    if (!dev) {
        return;
    }
    hal_pin_guard_release(&s_pin_guard, dev->slot_id);
    if (dev->rx_storage) {
        free(dev->rx_storage);
        dev->rx_storage = NULL;
    }
    memset(&dev->rx_ring, 0, sizeof(dev->rx_ring));
    dev->active = false;
    dev->attached_runtime = false;
    dev->owner = HAL_OWNER_NONE;
    dev->ops = NULL;
    dev->driver_ctx = NULL;
    dev->poll_flags = 0;
}

#if PYLOTOS_HAS_RF_CORE || PYLOTOS_HAS_NFC_CORE
static const hal_exp_port_t *find_exp_port(const char *port_name) {
    if (!port_name || !port_name[0] || !s_board_cfg_set || !s_board_cfg.exp_ports) {
        return NULL;
    }
    for (size_t i = 0; i < s_board_cfg.exp_port_count; ++i) {
        if (s_board_cfg.exp_ports[i].name && strcmp(s_board_cfg.exp_ports[i].name, port_name) == 0) {
            return &s_board_cfg.exp_ports[i];
        }
    }
    return NULL;
}
#endif

/* --------------------------------------------------------------------------
 * `hal.net` (Coexistence + Wi-Fi 6 iTWT) & `hal.ble` (Coded PHY)
 * -------------------------------------------------------------------------- */

esp_err_t hal_net_set_coex_preference(int prefer) {
#if PYLOTOS_HAS_COEX
    esp_coex_prefer_t p = ESP_COEX_PREFER_BALANCE;
    if (prefer == 1) {
        p = ESP_COEX_PREFER_WIFI;
    } else if (prefer == 2) {
        p = ESP_COEX_PREFER_BT;
    }
    return esp_coex_preference_set(p);
#else
    (void)prefer;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_net_configure_twt(bool enable, uint16_t wake_interval_ms, uint8_t min_wake_ms) {
#if PYLOTOS_HAS_WIFI_HE
    if (!enable) {
        return esp_wifi_sta_itwt_teardown(FLOW_ID_ALL);
    }
    /* Compute exponent + mantissa so mant * 2^expn ~= wake_interval_ms * 1000 us */
    uint64_t us = (uint64_t)(wake_interval_ms < 10 ? 10 : wake_interval_ms) * 1000ULL;
    uint16_t expn = 0;
    while (us > 65535ULL && expn < 31) {
        us >>= 1;
        expn++;
    }
    uint8_t wake_dura = (uint8_t)((min_wake_ms < 1 ? 1 : min_wake_ms) * 4u);
    if (wake_dura == 0) {
        wake_dura = 255;
    }
    wifi_itwt_setup_config_t cfg = {
        .setup_cmd = TWT_REQUEST,
        .trigger = 1,
        .flow_type = 1,
        .flow_id = 0,
        .wake_invl_expn = expn,
        .wake_duration_unit = 0,
        .min_wake_dura = wake_dura,
        .wake_invl_mant = (uint16_t)us,
        .twt_id = 0,
        .timeout_time_ms = 5000,
    };
    return esp_wifi_sta_itwt_setup(&cfg);
#else
    (void)enable;
    (void)wake_interval_ms;
    (void)min_wake_ms;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_ble_set_coded_phy(bool enable, bool s8_long_range) {
    (void)s8_long_range;
#if CONFIG_IDF_TARGET_ESP32S3 || CONFIG_IDF_TARGET_ESP32C3 || CONFIG_IDF_TARGET_ESP32C6
    s_ble_coded_phy = enable;
    return ESP_OK;
#else
    (void)enable;
    s_ble_coded_phy = false;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

bool hal_ble_coded_phy_enabled(void) {
    return s_ble_coded_phy;
}

/* --------------------------------------------------------------------------
 * `hal.espnow` — Zero-copy C ringbuffer driver over ESP-IDF `esp_now`
 * -------------------------------------------------------------------------- */

static hal_wdev_t *s_espnow_dev = NULL;

#if PYLOTOS_HAS_ESPNOW
static void espnow_recv_cb(const esp_now_recv_info_t *info, const uint8_t *data, int data_len) {
    hal_wdev_t *dev = s_espnow_dev;
    if (!dev || !dev->active || !data || data_len <= 0) {
        return;
    }
    hal_wpkt_meta_t meta;
    memset(&meta, 0, sizeof(meta));
    meta.len = (uint16_t)data_len;
    meta.ts_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
    if (info && info->src_addr) {
        memcpy(meta.src_addr, info->src_addr, 6);
    }
    if (info && info->rx_ctrl) {
        meta.rssi = info->rx_ctrl->rssi;
        meta.flags = (uint8_t)info->rx_ctrl->channel;
    }
    if (hal_wring_push(&dev->rx_ring, data, (uint16_t)data_len, &meta)) {
        hal_wireless_notify_poll(dev, 0x0001u /* MP_STREAM_POLL_RD */);
    }
}

static void espnow_send_cb(const esp_now_send_info_t *tx_info, esp_now_send_status_t status) {
    (void)tx_info;
    hal_wdev_t *dev = s_espnow_dev;
    if (!dev) {
        return;
    }
    if (status == ESP_NOW_SEND_SUCCESS) {
        dev->tx_count++;
    } else {
        dev->err_count++;
    }
}
#endif

esp_err_t hal_espnow_open(hal_wdev_owner_t owner) {
    ensure_core_init();
#if PYLOTOS_HAS_ESPNOW
    if (s_espnow_dev && s_espnow_dev->active) {
        return ESP_OK;
    }
    hal_wdev_t *dev = alloc_slot(HAL_WCLASS_ESPNOW, owner);
    if (!dev) {
        return ESP_ERR_NO_MEM;
    }
    size_t sz = hal_wring_storage_size(8, 256);
    dev->rx_storage = (uint8_t *)heap_caps_malloc(sz, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!dev->rx_storage) {
        release_slot(dev);
        return ESP_ERR_NO_MEM;
    }
    hal_wring_init(&dev->rx_ring, dev->rx_storage, 8, 256);
    dev->driver_name = "espnow";
    esp_err_t err = esp_now_init();
    if (err != ESP_OK && err != ESP_ERR_ESPNOW_EXIST) {
        release_slot(dev);
        return err;
    }
    s_espnow_dev = dev;
    (void)esp_now_register_recv_cb(espnow_recv_cb);
    (void)esp_now_register_send_cb(espnow_send_cb);
    return ESP_OK;
#else
    (void)owner;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_espnow_close(void) {
#if PYLOTOS_HAS_ESPNOW
    if (!s_espnow_dev) {
        return ESP_OK;
    }
    (void)esp_now_unregister_recv_cb();
    (void)esp_now_unregister_send_cb();
    (void)esp_now_deinit();
    hal_wdev_t *dev = s_espnow_dev;
    s_espnow_dev = NULL;
    release_slot(dev);
    return ESP_OK;
#else
    return ESP_OK;
#endif
}

esp_err_t hal_espnow_add_peer(const uint8_t mac[6], uint8_t channel, const uint8_t *lmk16) {
#if PYLOTOS_HAS_ESPNOW
    if (!s_espnow_dev || !mac) {
        return ESP_ERR_INVALID_STATE;
    }
    esp_now_peer_info_t peer;
    memset(&peer, 0, sizeof(peer));
    memcpy(peer.peer_addr, mac, 6);
    peer.channel = channel;
    peer.ifidx = WIFI_IF_STA;
    if (lmk16) {
        peer.encrypt = true;
        memcpy(peer.lmk, lmk16, 16);
    }
    if (esp_now_is_peer_exist(mac)) {
        return esp_now_mod_peer(&peer);
    }
    return esp_now_add_peer(&peer);
#else
    (void)mac;
    (void)channel;
    (void)lmk16;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_espnow_del_peer(const uint8_t mac[6]) {
#if PYLOTOS_HAS_ESPNOW
    if (!s_espnow_dev || !mac) {
        return ESP_ERR_INVALID_STATE;
    }
    return esp_now_del_peer(mac);
#else
    (void)mac;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_espnow_send(const uint8_t mac[6], const uint8_t *data, size_t len) {
#if PYLOTOS_HAS_ESPNOW
    if (!s_espnow_dev || !data || len == 0 || len > 250) {
        return ESP_ERR_INVALID_ARG;
    }
    return esp_now_send(mac, data, len);
#else
    (void)mac;
    (void)data;
    (void)len;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

int32_t hal_espnow_recv_into(uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *meta) {
    if (!s_espnow_dev || !s_espnow_dev->active) {
        return -1;
    }
    int32_t n = hal_wring_pop_into(&s_espnow_dev->rx_ring, dst, dst_cap, meta);
    if (hal_wring_count(&s_espnow_dev->rx_ring) == 0) {
        __sync_fetch_and_and(&s_espnow_dev->poll_flags, ~0x0001u);
    }
    return n;
}

hal_wdev_t *hal_espnow_dev(void) {
    return s_espnow_dev;
}

/* --------------------------------------------------------------------------
 * `hal.rf` — Sub-GHz / LoRa registry & runtime `attach` with pin guard + ISM check
 * -------------------------------------------------------------------------- */

#if PYLOTOS_HAS_RF_CORE
static const hal_rf_ops_t *resolve_rf_ops(const char *driver_name) {
    if (!driver_name) {
        return NULL;
    }
#if PYLOTOS_ENABLE_RF_SX1262
    if (strcmp(driver_name, "sx1262") == 0) {
        return &g_hal_rf_sx1262_ops;
    }
#endif
#if PYLOTOS_ENABLE_RF_CC1101
    if (strcmp(driver_name, "cc1101") == 0) {
        return &g_hal_rf_cc1101_ops;
    }
#endif
    return NULL;
}

static esp_err_t rf_open_internal(
    const hal_rf_hw_cfg_t *hw, hal_wdev_owner_t owner, bool runtime_attach, const char *port_name,
    hal_wdev_t **out_dev) {
    ensure_core_init();
    if (!hw || !hw->driver_name) {
        return ESP_ERR_INVALID_ARG;
    }
    const hal_rf_ops_t *ops = resolve_rf_ops(hw->driver_name);
    if (!ops) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    hal_rf_hw_cfg_t eff = *hw;
    if (runtime_attach && port_name && port_name[0]) {
        const hal_exp_port_t *ep = find_exp_port(port_name);
        if (!ep) {
            return ESP_ERR_INVALID_ARG;
        }
        if (eff.spi_host <= 0 && ep->spi_host > 0) {
            eff.spi_host = ep->spi_host;
        }
        if (eff.cs_gpio < 0 && ep->pins[0] >= 0) eff.cs_gpio = ep->pins[0];
        if (eff.rst_gpio < 0 && ep->pins[1] >= 0) eff.rst_gpio = ep->pins[1];
        if (eff.busy_gpio < 0 && ep->pins[2] >= 0) eff.busy_gpio = ep->pins[2];
        if (eff.irq_gpio < 0 && ep->pins[3] >= 0) eff.irq_gpio = ep->pins[3];
        if (eff.rf_sw_i2c_port < 0 && ep->rf_sw_i2c_port >= 0) {
            eff.rf_sw_i2c_port = ep->rf_sw_i2c_port;
            eff.rf_sw_i2c_addr = ep->rf_sw_i2c_addr;
            eff.rf_sw_pin = ep->rf_sw_pin;
        }
    }

    hal_wdev_t *dev = alloc_slot(HAL_WCLASS_RF, owner);
    if (!dev) {
        return ESP_ERR_NO_MEM;
    }
    if (runtime_attach) {
        uint64_t claim = hal_gpio_bit(eff.cs_gpio) | hal_gpio_bit(eff.rst_gpio) |
                         hal_gpio_bit(eff.busy_gpio) | hal_gpio_bit(eff.irq_gpio);
        if (!hal_pin_guard_claim(&s_pin_guard, dev->slot_id, claim, port_name != NULL && port_name[0] != '\0')) {
            release_slot(dev);
            return HAL_ERR_PIN_CONFLICT;
        }
    }
    size_t sz = hal_wring_storage_size(4, 256);
    dev->rx_storage = (uint8_t *)heap_caps_malloc(sz, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!dev->rx_storage) {
        release_slot(dev);
        return ESP_ERR_NO_MEM;
    }
    hal_wring_init(&dev->rx_ring, dev->rx_storage, 4, 256);
    dev->driver_name = ops->driver_name;
    dev->ops = ops;
    dev->attached_runtime = runtime_attach;
    dev->freq_hz = 868100000UL;
    dev->tx_power_dbm = 14;
    dev->sf = 7;
    dev->bw_hz = 125000UL;
    dev->cr = 1;
    dev->preamble = 8;
    dev->crc_on = true;

    esp_err_t err = ops->init(dev, &eff);
    if (err != ESP_OK) {
        release_slot(dev);
        return err;
    }
    if (out_dev) {
        *out_dev = dev;
    }
    return ESP_OK;
}

esp_err_t hal_rf_open_onboard(hal_wdev_owner_t owner, hal_wdev_t **out_dev) {
    ensure_core_init();
    int existing = hal_wireless_find_by_class(HAL_WCLASS_RF);
    if (existing >= 0) {
        if (out_dev) *out_dev = &s_slots[existing];
        return ESP_OK;
    }
    if (!s_board_cfg_set || !s_board_cfg.onboard_rf) {
        return ESP_ERR_NOT_FOUND;
    }
    return rf_open_internal(s_board_cfg.onboard_rf, owner, false, NULL, out_dev);
}

esp_err_t hal_rf_attach(const hal_rf_hw_cfg_t *hw, const char *port_name, hal_wdev_t **out_dev) {
    return rf_open_internal(hw, HAL_OWNER_APP, true, port_name, out_dev);
}

esp_err_t hal_rf_detach(hal_wdev_t *dev) {
    if (!dev || !dev->active || dev->wclass != HAL_WCLASS_RF) {
        return ESP_ERR_INVALID_ARG;
    }
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    if (ops && ops->deinit) {
        (void)ops->deinit(dev);
    }
    release_slot(dev);
    return ESP_OK;
}

esp_err_t hal_rf_send(hal_wdev_t *dev, const uint8_t *payload, size_t len, uint32_t timeout_ms) {
    if (!dev || !dev->active || !dev->ops || !payload || len == 0 || len > 255) {
        return ESP_ERR_INVALID_ARG;
    }
    uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
    uint32_t toa_ms = hal_rf_lora_toa_ms((uint16_t)len, dev->sf, dev->bw_hz, dev->cr, dev->preamble, dev->crc_on);
    uint32_t cooldown_ms = 0;
    if (!hal_rf_reg_check_tx(&s_rf_reg, now_ms, dev->freq_hz, dev->tx_power_dbm, toa_ms, &cooldown_ms)) {
        ESP_LOGW(TAG, "RF TX blocked by %s regulatory/duty limit (cooldown=%lu ms)",
                 hal_rf_region_to_str(s_rf_reg.region), (unsigned long)cooldown_ms);
        return HAL_ERR_REGULATORY;
    }
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    esp_err_t err = ops->start_tx(dev, payload, len, timeout_ms);
    if (err == ESP_OK) {
        hal_rf_reg_record_tx(&s_rf_reg, now_ms, toa_ms);
        dev->tx_count++;
    } else {
        dev->err_count++;
    }
    return err;
}

int32_t hal_rf_recv_into(hal_wdev_t *dev, uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *meta) {
    if (!dev || !dev->active) {
        return -1;
    }
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    if (ops && ops->poll_service) {
        (void)ops->poll_service(dev);
    }
    int32_t n = hal_wring_pop_into(&dev->rx_ring, dst, dst_cap, meta);
    if (hal_wring_count(&dev->rx_ring) == 0) {
        __sync_fetch_and_and(&dev->poll_flags, ~0x0001u);
    }
    return n;
}
#else /* !PYLOTOS_HAS_RF_CORE */
esp_err_t hal_rf_open_onboard(hal_wdev_owner_t owner, hal_wdev_t **out_dev) {
    (void)owner; (void)out_dev;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_rf_attach(const hal_rf_hw_cfg_t *hw, const char *port_name, hal_wdev_t **out_dev) {
    (void)hw; (void)port_name; (void)out_dev;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_rf_detach(hal_wdev_t *dev) {
    (void)dev;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_rf_send(hal_wdev_t *dev, const uint8_t *payload, size_t len, uint32_t timeout_ms) {
    (void)dev; (void)payload; (void)len; (void)timeout_ms;
    return ESP_ERR_NOT_SUPPORTED;
}
int32_t hal_rf_recv_into(hal_wdev_t *dev, uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *meta) {
    (void)dev; (void)dst; (void)dst_cap; (void)meta;
    return -1;
}
#endif /* PYLOTOS_HAS_RF_CORE */

/* --------------------------------------------------------------------------
 * `hal.nfc` — WS1850S / MFRC522 / PN532 dispatcher & runtime attach
 * -------------------------------------------------------------------------- */

#if PYLOTOS_HAS_NFC_CORE
static const hal_nfc_ops_t *resolve_nfc_ops(const char *driver_name) {
    if (!driver_name) {
        return NULL;
    }
    if (strcmp(driver_name, "ws1850s") == 0 || strcmp(driver_name, "mfrc522") == 0) {
        return &g_hal_nfc_mfrc522_ops;
    }
    if (strcmp(driver_name, "pn532") == 0) {
        return &g_hal_nfc_pn532_ops;
    }
    return NULL;
}

static esp_err_t nfc_open_internal(
    const hal_nfc_hw_cfg_t *hw, hal_wdev_owner_t owner, bool runtime_attach, const char *port_name,
    hal_wdev_t **out_dev) {
    ensure_core_init();
    if (!hw || !hw->driver_name) {
        return ESP_ERR_INVALID_ARG;
    }
    const hal_nfc_ops_t *ops = resolve_nfc_ops(hw->driver_name);
    if (!ops) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    hal_nfc_hw_cfg_t eff = *hw;
    if (runtime_attach && port_name && port_name[0]) {
        const hal_exp_port_t *ep = find_exp_port(port_name);
        if (!ep) {
            return ESP_ERR_INVALID_ARG;
        }
        if (!eff.use_spi && ep->i2c_port >= 0) {
            eff.bus_port = ep->i2c_port;
        }
    }
    hal_wdev_t *dev = alloc_slot(HAL_WCLASS_NFC, owner);
    if (!dev) {
        return ESP_ERR_NO_MEM;
    }
    if (runtime_attach) {
        uint64_t claim = hal_gpio_bit(eff.cs_gpio) | hal_gpio_bit(eff.rst_gpio) | hal_gpio_bit(eff.irq_gpio);
        if (!hal_pin_guard_claim(&s_pin_guard, dev->slot_id, claim, false)) {
            release_slot(dev);
            return HAL_ERR_PIN_CONFLICT;
        }
    }
    dev->driver_name = ops->driver_name;
    dev->ops = ops;
    dev->attached_runtime = runtime_attach;
    esp_err_t err = ops->init(dev, &eff);
    if (err != ESP_OK) {
        release_slot(dev);
        return err;
    }
    if (out_dev) {
        *out_dev = dev;
    }
    return ESP_OK;
}

esp_err_t hal_nfc_open_onboard(hal_wdev_owner_t owner, hal_wdev_t **out_dev) {
    ensure_core_init();
    int existing = hal_wireless_find_by_class(HAL_WCLASS_NFC);
    if (existing >= 0) {
        if (out_dev) *out_dev = &s_slots[existing];
        return ESP_OK;
    }
    if (!s_board_cfg_set || !s_board_cfg.onboard_nfc) {
        return ESP_ERR_NOT_FOUND;
    }
    return nfc_open_internal(s_board_cfg.onboard_nfc, owner, false, NULL, out_dev);
}

esp_err_t hal_nfc_attach(const hal_nfc_hw_cfg_t *hw, const char *port_name, hal_wdev_t **out_dev) {
    return nfc_open_internal(hw, HAL_OWNER_APP, true, port_name, out_dev);
}

esp_err_t hal_nfc_detach(hal_wdev_t *dev) {
    if (!dev || !dev->active || dev->wclass != HAL_WCLASS_NFC) {
        return ESP_ERR_INVALID_ARG;
    }
    const hal_nfc_ops_t *ops = (const hal_nfc_ops_t *)dev->ops;
    if (ops && ops->deinit) {
        (void)ops->deinit(dev);
    }
    release_slot(dev);
    return ESP_OK;
}

esp_err_t hal_nfc_poll_tag(
    hal_wdev_t *dev, uint8_t *uid_out, size_t uid_cap, size_t *uid_len, uint8_t *sak_out) {
    if (!dev || !dev->active || !dev->ops) {
        return ESP_ERR_INVALID_STATE;
    }
    const hal_nfc_ops_t *ops = (const hal_nfc_ops_t *)dev->ops;
    return ops->poll_tag(dev, uid_out, uid_cap, uid_len, sak_out);
}
#else /* !PYLOTOS_HAS_NFC_CORE */
esp_err_t hal_nfc_open_onboard(hal_wdev_owner_t owner, hal_wdev_t **out_dev) {
    (void)owner; (void)out_dev;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_nfc_attach(const hal_nfc_hw_cfg_t *hw, const char *port_name, hal_wdev_t **out_dev) {
    (void)hw; (void)port_name; (void)out_dev;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_nfc_detach(hal_wdev_t *dev) {
    (void)dev;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_nfc_poll_tag(
    hal_wdev_t *dev, uint8_t *uid_out, size_t uid_cap, size_t *uid_len, uint8_t *sak_out) {
    (void)dev; (void)uid_out; (void)uid_cap; (void)uid_len; (void)sak_out;
    return ESP_ERR_NOT_SUPPORTED;
}
#endif /* PYLOTOS_HAS_NFC_CORE */

/* --------------------------------------------------------------------------
 * Deterministic Soft-Reset & `stop_app()` Cleanup (Preserves `HAL_OWNER_OS` & Wired Slots!)
 * -------------------------------------------------------------------------- */

size_t hal_wireless_reset_app_handles(void) {
    ensure_core_init();
    size_t cleaned = 0;
    for (int i = 0; i < HAL_PIN_GUARD_WIRELESS_SLOTS; ++i) {
        hal_wdev_t *dev = &s_slots[i];
        if (!dev->active || dev->owner != HAL_OWNER_APP) {
            continue;
        }
        switch (dev->wclass) {
            case HAL_WCLASS_ESPNOW:
                (void)hal_espnow_close();
                break;
#if PYLOTOS_HAS_RF_CORE
            case HAL_WCLASS_RF:
                (void)hal_rf_detach(dev);
                break;
#endif
#if PYLOTOS_HAS_NFC_CORE
            case HAL_WCLASS_NFC:
                (void)hal_nfc_detach(dev);
                break;
#endif
            case HAL_WCLASS_IR:
                (void)hal_ir_close();
                break;
#if defined(PYLOTOS_ENABLE_GNSS) && PYLOTOS_ENABLE_GNSS
            case HAL_WCLASS_GNSS:
                (void)hal_gnss_close();
                break;
#endif
#if CONFIG_IEEE802154_ENABLED
            case HAL_WCLASS_IEEE802154:
                (void)hal_802154_close();
                break;
#endif
            default:
                release_slot(dev);
                break;
        }
        cleaned++;
    }
    /* Release ONLY wireless pin-guard slots [0..HAL_PIN_GUARD_WIRELESS_SLOTS-1];
     * wired CAN/RS-485 slots are managed independently by hal_wired_reset_app_handles(). */
    for (int i = 0; i < HAL_PIN_GUARD_WIRELESS_SLOTS; ++i) {
        hal_pin_guard_release(&s_pin_guard, i);
    }
    return cleaned;
}
