/**
 * @file hal_rs485.c
 * @brief Hardware DE/RE half-duplex RS-485 C HAL driver (`UART_MODE_RS485_HALF_DUPLEX`).
 *
 * Designed for deterministic Modbus RTU and DMX512 framing with zero Python GPIO bit-banging,
 * pin-guard validation, static C RX ringbuffer, and clean soft-reset teardown (`HAL_OWNER_APP`).
 */

#include "hal_wired.h"

#include <stdlib.h>
#include <string.h>
#include "sdkconfig.h"

#if defined(PYLOTOS_ENABLE_RS485) && PYLOTOS_ENABLE_RS485 && __has_include("driver/uart.h")
#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#define PYLOTOS_HAS_RS485_HW 1
#endif

#define HAL_RS485_RING_BYTES 512u

static bool s_active = false;
static hal_rs485_hw_cfg_t s_cfg;
static hal_rs485_ring_t s_ring;
static uint8_t *s_ring_storage = NULL;
static int s_pin_slot = HAL_PIN_GUARD_MAX_SLOTS - 1; /* Dedicated app pin-guard slot for RS-485 */

esp_err_t hal_rs485_open(const hal_rs485_hw_cfg_t *hw, const char *port_name) {
    (void)port_name;
    if (!hw || hw->tx_gpio < 0 || hw->rx_gpio < 0) {
        return ESP_ERR_INVALID_ARG;
    }

    hal_pin_guard_t *guard = hal_wireless_pin_guard();
    uint64_t claim = hal_gpio_bit(hw->tx_gpio) | hal_gpio_bit(hw->rx_gpio);
    if (hw->de_gpio >= 0) {
        claim |= hal_gpio_bit(hw->de_gpio);
    }
    if (!hal_pin_guard_claim(guard, s_pin_slot, claim, false)) {
        return HAL_ERR_PIN_CONFLICT;
    }

#if defined(PYLOTOS_HAS_RS485_HW)
    if (s_active) {
        (void)hal_rs485_close();
        (void)hal_pin_guard_claim(guard, s_pin_slot, claim, false);
    }
    s_ring_storage = (uint8_t *)malloc(HAL_RS485_RING_BYTES);
    if (!s_ring_storage) {
        hal_pin_guard_release(guard, s_pin_slot);
        return ESP_ERR_NO_MEM;
    }
    hal_rs485_ring_init(&s_ring, s_ring_storage, HAL_RS485_RING_BYTES);

    uart_port_t port = (uart_port_t)(hw->uart_port >= 0 ? hw->uart_port : UART_NUM_1);
    uart_config_t ucfg;
    memset(&ucfg, 0, sizeof(ucfg));
    ucfg.baud_rate = (int)(hw->baudrate ? hw->baudrate : 9600UL);
    ucfg.data_bits = UART_DATA_8_BITS;
    ucfg.parity = (hw->parity == 1) ? UART_PARITY_EVEN : (hw->parity == 2 ? UART_PARITY_ODD : UART_PARITY_DISABLE);
    ucfg.stop_bits = (hw->stop_bits == 2) ? UART_STOP_BITS_2 : UART_STOP_BITS_1;
    ucfg.flow_ctrl = UART_HW_FLOWCTRL_DISABLE;
    ucfg.source_clk = UART_SCLK_DEFAULT;

    esp_err_t err = uart_driver_install(port, 512, 0, 0, NULL, 0);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        free(s_ring_storage);
        s_ring_storage = NULL;
        hal_pin_guard_release(guard, s_pin_slot);
        return err;
    }
    (void)uart_param_config(port, &ucfg);
    (void)uart_set_pin(port, hw->tx_gpio, hw->rx_gpio,
                       hw->de_gpio >= 0 ? hw->de_gpio : UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    if (hw->de_gpio >= 0) {
        (void)uart_set_mode(port, UART_MODE_RS485_HALF_DUPLEX);
    }
    s_cfg = *hw;
    s_cfg.uart_port = (int8_t)port;
    s_active = true;
    return ESP_OK;
#else
    hal_pin_guard_release(guard, s_pin_slot);
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_rs485_close(void) {
#if defined(PYLOTOS_HAS_RS485_HW)
    if (s_active) {
        (void)uart_driver_delete((uart_port_t)s_cfg.uart_port);
    }
#endif
    hal_pin_guard_release(hal_wireless_pin_guard(), s_pin_slot);
    if (s_ring_storage) {
        free(s_ring_storage);
        s_ring_storage = NULL;
    }
    memset(&s_ring, 0, sizeof(s_ring));
    s_active = false;
    return ESP_OK;
}

int32_t hal_rs485_write(const uint8_t *data, size_t len, uint32_t timeout_ms) {
#if defined(PYLOTOS_HAS_RS485_HW)
    if (!s_active || !data) {
        return -1;
    }
    int n = uart_write_bytes((uart_port_t)s_cfg.uart_port, (const char *)data, len);
    if (n > 0) {
        (void)uart_wait_tx_done((uart_port_t)s_cfg.uart_port, pdMS_TO_TICKS(timeout_ms ? timeout_ms : 50));
        if (s_cfg.turnaround_us > 0) {
            esp_rom_delay_us(s_cfg.turnaround_us);
        }
        s_ring.tx_bytes += (uint32_t)n;
    }
    return (int32_t)n;
#else
    (void)data;
    (void)len;
    (void)timeout_ms;
    return -1;
#endif
}

int32_t hal_rs485_read_into(uint8_t *dst, size_t max_len, uint32_t timeout_ms) {
#if defined(PYLOTOS_HAS_RS485_HW)
    if (!s_active || !dst || max_len == 0u) {
        return -1;
    }
    /* Pull any pending UART FIFO bytes into our ringbuffer */
    uint8_t tmp[64];
    int got_hw = uart_read_bytes((uart_port_t)s_cfg.uart_port, tmp, sizeof(tmp), pdMS_TO_TICKS(timeout_ms));
    if (got_hw > 0) {
        (void)hal_rs485_ring_push(&s_ring, tmp, (size_t)got_hw);
    }
    return (int32_t)hal_rs485_ring_pop_into(&s_ring, dst, max_len);
#else
    (void)dst;
    (void)max_len;
    (void)timeout_ms;
    return -1;
#endif
}

esp_err_t hal_rs485_tx_break(uint32_t break_us, uint32_t mab_us) {
#if defined(PYLOTOS_HAS_RS485_HW)
    if (!s_active) {
        return ESP_ERR_INVALID_STATE;
    }
    /* DMX512 standard: >= 88 us LOW break + >= 8 us Mark-After-Break (MAB) */
    uint32_t b_us = break_us ? break_us : 92u;
    uint32_t m_us = mab_us ? mab_us : 12u;
    (void)uart_wait_tx_done((uart_port_t)s_cfg.uart_port, pdMS_TO_TICKS(50));
    (void)uart_set_line_inverse((uart_port_t)s_cfg.uart_port, UART_SIGNAL_TXD_INV);
    esp_rom_delay_us(b_us);
    (void)uart_set_line_inverse((uart_port_t)s_cfg.uart_port, UART_SIGNAL_INV_DISABLE);
    esp_rom_delay_us(m_us);
    return ESP_OK;
#else
    (void)break_us;
    (void)mab_us;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_rs485_set_param(hal_rs485_param_id_t key, int32_t val) {
    if (!s_active) {
        return ESP_ERR_INVALID_STATE;
    }
    switch (key) {
        case HAL_RS485_PARAM_BAUDRATE:
            s_cfg.baudrate = (uint32_t)val;
#if defined(PYLOTOS_HAS_RS485_HW)
            return uart_set_baudrate((uart_port_t)s_cfg.uart_port, (uint32_t)val);
#else
            return ESP_OK;
#endif
        case HAL_RS485_PARAM_PARITY:
            s_cfg.parity = (uint8_t)val;
            return ESP_OK;
        case HAL_RS485_PARAM_STOP_BITS:
            s_cfg.stop_bits = (uint8_t)val;
            return ESP_OK;
        case HAL_RS485_PARAM_TURNAROUND_US:
            s_cfg.turnaround_us = (uint16_t)val;
            return ESP_OK;
        default:
            return ESP_ERR_INVALID_ARG;
    }
}

esp_err_t hal_rs485_get_param(hal_rs485_param_id_t key, int32_t *out_val) {
    if (!s_active || !out_val) {
        return ESP_ERR_INVALID_STATE;
    }
    switch (key) {
        case HAL_RS485_PARAM_BAUDRATE:      *out_val = (int32_t)s_cfg.baudrate; return ESP_OK;
        case HAL_RS485_PARAM_PARITY:        *out_val = (int32_t)s_cfg.parity; return ESP_OK;
        case HAL_RS485_PARAM_STOP_BITS:     *out_val = (int32_t)s_cfg.stop_bits; return ESP_OK;
        case HAL_RS485_PARAM_TURNAROUND_US: *out_val = (int32_t)s_cfg.turnaround_us; return ESP_OK;
        default:                            return ESP_ERR_INVALID_ARG;
    }
}

const hal_rs485_ring_t *hal_rs485_ring(void) { return &s_ring; }
bool hal_rs485_active(void) { return s_active; }

size_t hal_wired_reset_app_handles(void) {
    size_t released = 0u;
    if (hal_can_bus_active()) {
        (void)hal_can_bus_close();
        released++;
    }
    if (hal_rs485_active()) {
        (void)hal_rs485_close();
        released++;
    }
    /* NOTE: `hal.net` Ethernet / USB-NCM is `HAL_OWNER_OS` and intentionally stays alive! */
    return released;
}
