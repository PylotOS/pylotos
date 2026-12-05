/**
 * @file hal_gnss.c
 * @brief UART GNSS driver (`hal.gnss`) feeding the zero-allocation NMEA-0183 / UBX-NAV-PVT parser.
 */

#include "hal_wireless.h"

#include <string.h>
#include "sdkconfig.h"

#if PYLOTOS_ENABLE_GNSS
#include "driver/uart.h"
#endif

#if PYLOTOS_ENABLE_GNSS
static hal_wdev_t s_gnss_dev;
static bool s_gnss_open = false;
static hal_gnss_hw_cfg_t s_gnss_cfg;
static hal_gnss_parser_t s_parser;
#endif

esp_err_t hal_gnss_open(const hal_gnss_hw_cfg_t *cfg, const char *port_name, hal_wdev_t **out_dev) {
    (void)port_name;
#if PYLOTOS_ENABLE_GNSS
    hal_gnss_hw_cfg_t eff = { .uart_port = 1, .tx_gpio = -1, .rx_gpio = -1, .baudrate = 9600 };
    if (cfg) {
        eff = *cfg;
    } else {
        const hal_wireless_board_cfg_t *bc = hal_wireless_get_board_cfg();
        if (bc && bc->onboard_gnss) {
            eff = *bc->onboard_gnss;
        }
    }
    if (eff.rx_gpio < 0) {
        return ESP_ERR_NOT_FOUND;
    }
    if (eff.baudrate == 0) {
        eff.baudrate = 9600;
    }
    if (s_gnss_open) {
        (void)hal_gnss_close();
    }
    uart_config_t ucfg = {
        .baud_rate = (int)eff.baudrate,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    esp_err_t err = uart_driver_install((uart_port_t)eff.uart_port, 1024, 0, 0, NULL, 0);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        return err;
    }
    (void)uart_param_config((uart_port_t)eff.uart_port, &ucfg);
    (void)uart_set_pin(
        (uart_port_t)eff.uart_port,
        eff.tx_gpio >= 0 ? eff.tx_gpio : UART_PIN_NO_CHANGE,
        eff.rx_gpio,
        UART_PIN_NO_CHANGE,
        UART_PIN_NO_CHANGE);

    hal_gnss_parser_init(&s_parser);
    memset(&s_gnss_dev, 0, sizeof(s_gnss_dev));
    s_gnss_dev.wclass = HAL_WCLASS_GNSS;
    s_gnss_dev.owner = HAL_OWNER_APP;
    s_gnss_dev.driver_name = "uart_gnss";
    s_gnss_dev.active = true;
    s_gnss_cfg = eff;
    s_gnss_open = true;
    if (out_dev) {
        *out_dev = &s_gnss_dev;
    }
    return ESP_OK;
#else
    (void)cfg;
    (void)out_dev;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_gnss_close(void) {
#if PYLOTOS_ENABLE_GNSS
    if (s_gnss_open) {
        (void)uart_driver_delete((uart_port_t)s_gnss_cfg.uart_port);
    }
    s_gnss_open = false;
    s_gnss_dev.active = false;
#endif
    return ESP_OK;
}

esp_err_t hal_gnss_poll(hal_gnss_fix_t *out_fix) {
#if PYLOTOS_ENABLE_GNSS
    if (!s_gnss_open) {
        return ESP_ERR_INVALID_STATE;
    }
    uint8_t buf[128];
    int n = uart_read_bytes((uart_port_t)s_gnss_cfg.uart_port, buf, sizeof(buf), 0);
    for (int i = 0; i < n; ++i) {
        if (hal_gnss_parser_feed(&s_parser, buf[i])) {
            hal_wireless_notify_poll(&s_gnss_dev, 0x0001u);
        }
    }
    if (out_fix) {
        *out_fix = s_parser.fix;
    }
    return ESP_OK;
#else
    (void)out_fix;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

hal_wdev_t *hal_gnss_dev(void) {
#if PYLOTOS_ENABLE_GNSS
    return s_gnss_open ? &s_gnss_dev : NULL;
#else
    return NULL;
#endif
}
