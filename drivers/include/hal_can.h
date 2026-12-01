/**
 * @file hal_can.h
 * @brief Industrial CAN 2.0A/B (ESP-IDF TWAI) non-blocking C HAL driver header.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t id;
    uint8_t dlc;
    bool extended;
    bool rtr;
    uint8_t data[8];
} hal_can_frame_t;

esp_err_t hal_can_init(int tx_gpio, int rx_gpio, uint32_t bitrate_bps, bool listen_only);
esp_err_t hal_can_deinit(void);
esp_err_t hal_can_send(const hal_can_frame_t *frame, uint32_t timeout_ms);
esp_err_t hal_can_recv(hal_can_frame_t *out_frame, uint32_t timeout_ms);
bool hal_can_is_active(void);

#ifdef __cplusplus
}
#endif
