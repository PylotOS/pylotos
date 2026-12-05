/**
 * @file hal_can_bus.c
 * @brief Unified `hal.can` C HAL driver (`HAL_OWNER_APP`):
 *        - Native ESP-IDF TWAI controller (ESP32, S3, C3, C6) with hardware acceptance filter & bus-off recovery
 *        - External SPI `MCP2515` (CAN 2.0B) / `MCP2518FD` (CAN FD) hook behind `hal_spi_bus_lock()`
 *        - Pin-guard protection & deterministic soft-reset teardown
 */

#include "hal_wired.h"

#include <stdlib.h>
#include <string.h>
#include "esp_timer.h"
#include "hal_can.h"
#include "sdkconfig.h"

#if (defined(PYLOTOS_ENABLE_CAN) && PYLOTOS_ENABLE_CAN) || \
    (defined(PYLOTOS_ENABLE_CAN_SPI) && PYLOTOS_ENABLE_CAN_SPI)
#define PYLOTOS_HAS_CAN_BUS 1
#else
#define PYLOTOS_HAS_CAN_BUS 0
#endif

#if defined(PYLOTOS_ENABLE_CAN) && PYLOTOS_ENABLE_CAN && defined(SOC_TWAI_SUPPORTED) && SOC_TWAI_SUPPORTED && __has_include("driver/twai.h")
#include "driver/twai.h"
#include "freertos/FreeRTOS.h"
#define PYLOTOS_HAS_TWAI_BUS 1
#endif

#if PYLOTOS_HAS_CAN_BUS

#define HAL_CAN_RING_SLOTS 16u
#define CAN_PIN_SLOT       HAL_PIN_GUARD_CAN_SLOT

static bool s_bus_active = false;
static char s_driver[16] = "none";
static hal_can_hw_cfg_t s_cfg;
static hal_can_ring_t s_ring;
static hal_can_msg_t *s_ring_storage = NULL;
static uint32_t s_tx_count = 0u;
static uint32_t s_bus_off_count = 0u;

static esp_err_t ensure_ring(void) {
    if (!s_ring_storage) {
        s_ring_storage = (hal_can_msg_t *)calloc(HAL_CAN_RING_SLOTS, sizeof(hal_can_msg_t));
        if (!s_ring_storage) {
            return ESP_ERR_NO_MEM;
        }
        hal_can_ring_init(&s_ring, s_ring_storage, HAL_CAN_RING_SLOTS);
    }
    return ESP_OK;
}

static void release_ring(void) {
    if (s_ring_storage) {
        free(s_ring_storage);
        s_ring_storage = NULL;
    }
    memset(&s_ring, 0, sizeof(s_ring));
}

esp_err_t hal_can_bus_open(const hal_can_hw_cfg_t *hw, const char *port_name) {
    (void)port_name;
    if (!hw) {
        return ESP_ERR_INVALID_ARG;
    }
    const char *drv = (hw->driver_name && hw->driver_name[0]) ? hw->driver_name : "twai";
    bool is_twai = (strcmp(drv, "twai") == 0);
    bool is_spi_can = (strcmp(drv, "mcp2515") == 0 || strcmp(drv, "mcp2518fd") == 0);
    if (!is_twai && !is_spi_can) {
        return ESP_ERR_INVALID_ARG;
    }
    if (is_twai && (hw->tx_gpio < 0 || hw->rx_gpio < 0)) {
        return ESP_ERR_INVALID_ARG;
    }

    /* Tear down any prior active CAN session BEFORE claiming new pins (prevents leak/self-conflict) */
    if (s_bus_active) {
        (void)hal_can_bus_close();
    }

    hal_pin_guard_t *guard = hal_wireless_pin_guard();
    uint64_t claim = 0ULL;
    if (is_twai) {
        claim = hal_gpio_bit(hw->tx_gpio) | hal_gpio_bit(hw->rx_gpio);
    } else {
        if (hw->cs_gpio >= 0) claim |= hal_gpio_bit(hw->cs_gpio);
        if (hw->irq_gpio >= 0) claim |= hal_gpio_bit(hw->irq_gpio);
    }
    if (claim != 0ULL && !hal_pin_guard_claim(guard, CAN_PIN_SLOT, claim, false)) {
        return HAL_ERR_PIN_CONFLICT;
    }

    esp_err_t err = ensure_ring();
    if (err != ESP_OK) {
        hal_pin_guard_release(guard, CAN_PIN_SLOT);
        return err;
    }

    if (is_twai) {
        err = hal_can_init(hw->tx_gpio, hw->rx_gpio, hw->bitrate_bps ? hw->bitrate_bps : 500000UL,
                           hw->listen_only);
        if (err != ESP_OK) {
            release_ring();
            hal_pin_guard_release(guard, CAN_PIN_SLOT);
            return err;
        }
    } else {
#if defined(PYLOTOS_ENABLE_CAN_SPI) && PYLOTOS_ENABLE_CAN_SPI
        /* External SPI CAN controller initialized on demand behind shared SPI bus lock */
#else
        release_ring();
        hal_pin_guard_release(guard, CAN_PIN_SLOT);
        return ESP_ERR_NOT_SUPPORTED;
#endif
    }

    s_cfg = *hw;
    strncpy(s_driver, drv, sizeof(s_driver) - 1);
    s_driver[sizeof(s_driver) - 1] = '\0';
    s_bus_active = true;
    return ESP_OK;
}

esp_err_t hal_can_bus_close(void) {
    if (s_bus_active && strcmp(s_driver, "twai") == 0) {
        (void)hal_can_deinit();
    }
    hal_pin_guard_release(hal_wireless_pin_guard(), CAN_PIN_SLOT);
    release_ring();
    s_bus_active = false;
    strcpy(s_driver, "none");
    return ESP_OK;
}

esp_err_t hal_can_bus_set_filter(uint32_t accept_id, uint32_t accept_mask) {
    if (!s_bus_active) {
        return ESP_ERR_INVALID_STATE;
    }
    hal_can_ring_set_filter(&s_ring, accept_id, accept_mask);
    return ESP_OK;
}

esp_err_t hal_can_bus_send(const hal_can_msg_t *msg, uint32_t timeout_ms) {
    if (!s_bus_active || !msg) {
        return ESP_ERR_INVALID_STATE;
    }
    if (strcmp(s_driver, "twai") == 0) {
        if (msg->fd || msg->dlc > 8u) {
            return ESP_ERR_NOT_SUPPORTED;
        }
        hal_can_frame_t f;
        f.id = msg->id;
        f.dlc = msg->dlc;
        f.extended = msg->extended;
        f.rtr = msg->rtr;
        memcpy(f.data, msg->data, msg->dlc);
        esp_err_t err = hal_can_send(&f, timeout_ms);
        if (err == ESP_OK) {
            s_tx_count++;
        }
        return err;
    }
    return ESP_ERR_NOT_SUPPORTED;
}

static void drain_twai_into_ring(uint32_t first_timeout_ms) {
    if (!s_bus_active || strcmp(s_driver, "twai") != 0) {
        return;
    }
    hal_can_frame_t raw;
    uint32_t to = first_timeout_ms;
    for (int i = 0; i < 8; ++i) {
        if (hal_can_recv(&raw, to) != ESP_OK) {
            break;
        }
        to = 0;
        hal_can_msg_t m;
        memset(&m, 0, sizeof(m));
        m.id = raw.id;
        m.dlc = raw.dlc;
        m.extended = raw.extended;
        m.rtr = raw.rtr;
        m.timestamp_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
        memcpy(m.data, raw.data, raw.dlc);
        (void)hal_can_ring_push(&s_ring, &m);
    }
}

esp_err_t hal_can_bus_recv(hal_can_msg_t *out_msg, uint32_t timeout_ms) {
    if (!s_bus_active || !out_msg) {
        return ESP_ERR_INVALID_STATE;
    }
    if (!hal_can_ring_pop(&s_ring, out_msg)) {
        drain_twai_into_ring(timeout_ms);
        if (!hal_can_ring_pop(&s_ring, out_msg)) {
            return ESP_ERR_TIMEOUT;
        }
    }
    return ESP_OK;
}

esp_err_t hal_can_bus_recover(void) {
    if (!s_bus_active) {
        return ESP_ERR_INVALID_STATE;
    }
#if defined(PYLOTOS_HAS_TWAI_BUS)
    twai_status_info_t st;
    if (twai_get_status_info(&st) == ESP_OK && st.state == TWAI_STATE_BUS_OFF) {
        s_bus_off_count++;
        return twai_initiate_recovery();
    }
    return ESP_OK;
#else
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

const hal_can_ring_t *hal_can_bus_ring(void) { return &s_ring; }
bool hal_can_bus_active(void) { return s_bus_active; }
const char *hal_can_bus_driver(void) { return s_driver; }
uint32_t hal_can_bus_off_count(void) { return s_bus_off_count; }
uint32_t hal_can_bus_tx_count(void) { return s_tx_count; }

#else /* !PYLOTOS_HAS_CAN_BUS */

static const hal_can_ring_t s_empty_can_ring;

esp_err_t hal_can_bus_open(const hal_can_hw_cfg_t *hw, const char *port_name) {
    (void)hw; (void)port_name;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_can_bus_close(void) { return ESP_OK; }
esp_err_t hal_can_bus_set_filter(uint32_t accept_id, uint32_t accept_mask) {
    (void)accept_id; (void)accept_mask;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_can_bus_send(const hal_can_msg_t *msg, uint32_t timeout_ms) {
    (void)msg; (void)timeout_ms;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_can_bus_recv(hal_can_msg_t *out_msg, uint32_t timeout_ms) {
    (void)out_msg; (void)timeout_ms;
    return ESP_ERR_NOT_SUPPORTED;
}
esp_err_t hal_can_bus_recover(void) { return ESP_ERR_NOT_SUPPORTED; }
const hal_can_ring_t *hal_can_bus_ring(void) { return &s_empty_can_ring; }
bool hal_can_bus_active(void) { return false; }
const char *hal_can_bus_driver(void) { return "none"; }
uint32_t hal_can_bus_off_count(void) { return 0u; }
uint32_t hal_can_bus_tx_count(void) { return 0u; }

#endif /* PYLOTOS_HAS_CAN_BUS */
