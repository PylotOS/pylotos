/**
 * @file hal_can_twai.c
 * @brief Industrial CAN 2.0A/B (ESP-IDF TWAI) C HAL driver (compiled when `PYLOTOS_ENABLE_CAN=1`).
 */

#include "hal_can.h"

#include <string.h>
#include "sdkconfig.h"

#if PYLOTOS_ENABLE_CAN && SOC_TWAI_SUPPORTED && __has_include("driver/twai.h")
#include "driver/twai.h"
#include "freertos/FreeRTOS.h"
#define PYLOTOS_HAS_TWAI 1
#endif

static bool s_can_active = false;

esp_err_t hal_can_init(int tx_gpio, int rx_gpio, uint32_t bitrate_bps, bool listen_only) {
#if PYLOTOS_HAS_TWAI
    if (tx_gpio < 0 || rx_gpio < 0) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_can_active) {
        (void)hal_can_deinit();
    }
    twai_general_config_t g_cfg = TWAI_GENERAL_CONFIG_DEFAULT(
        (gpio_num_t)tx_gpio,
        (gpio_num_t)rx_gpio,
        listen_only ? TWAI_MODE_LISTEN_ONLY : TWAI_MODE_NORMAL);
    twai_timing_config_t t_cfg = TWAI_TIMING_CONFIG_500KBITS();
    if (bitrate_bps == 125000UL) {
        twai_timing_config_t c125 = TWAI_TIMING_CONFIG_125KBITS();
        t_cfg = c125;
    } else if (bitrate_bps == 250000UL) {
        twai_timing_config_t c250 = TWAI_TIMING_CONFIG_250KBITS();
        t_cfg = c250;
    } else if (bitrate_bps == 1000000UL) {
        twai_timing_config_t c1m = TWAI_TIMING_CONFIG_1MBITS();
        t_cfg = c1m;
    }
    twai_filter_config_t f_cfg = TWAI_FILTER_CONFIG_ACCEPT_ALL();
    esp_err_t err = twai_driver_install(&g_cfg, &t_cfg, &f_cfg);
    if (err != ESP_OK) {
        return err;
    }
    err = twai_start();
    if (err != ESP_OK) {
        (void)twai_driver_uninstall();
        return err;
    }
    s_can_active = true;
    return ESP_OK;
#else
    (void)tx_gpio;
    (void)rx_gpio;
    (void)bitrate_bps;
    (void)listen_only;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_can_deinit(void) {
#if PYLOTOS_HAS_TWAI
    if (s_can_active) {
        (void)twai_stop();
        (void)twai_driver_uninstall();
    }
#endif
    s_can_active = false;
    return ESP_OK;
}

esp_err_t hal_can_send(const hal_can_frame_t *frame, uint32_t timeout_ms) {
#if PYLOTOS_HAS_TWAI
    if (!s_can_active || !frame || frame->dlc > 8) {
        return ESP_ERR_INVALID_ARG;
    }
    twai_message_t msg;
    memset(&msg, 0, sizeof(msg));
    msg.identifier = frame->id;
    msg.extd = frame->extended ? 1 : 0;
    msg.rtr = frame->rtr ? 1 : 0;
    msg.data_length_code = frame->dlc;
    memcpy(msg.data, frame->data, frame->dlc);
    return twai_transmit(&msg, pdMS_TO_TICKS(timeout_ms));
#else
    (void)frame;
    (void)timeout_ms;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_can_recv(hal_can_frame_t *out_frame, uint32_t timeout_ms) {
#if PYLOTOS_HAS_TWAI
    if (!s_can_active || !out_frame) {
        return ESP_ERR_INVALID_ARG;
    }
    twai_message_t msg;
    esp_err_t err = twai_receive(&msg, pdMS_TO_TICKS(timeout_ms));
    if (err != ESP_OK) {
        return err;
    }
    memset(out_frame, 0, sizeof(*out_frame));
    out_frame->id = msg.identifier;
    out_frame->extended = (msg.extd != 0);
    out_frame->rtr = (msg.rtr != 0);
    out_frame->dlc = msg.data_length_code > 8 ? 8 : msg.data_length_code;
    memcpy(out_frame->data, msg.data, out_frame->dlc);
    return ESP_OK;
#else
    (void)out_frame;
    (void)timeout_ms;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

bool hal_can_is_active(void) {
    return s_can_active;
}
