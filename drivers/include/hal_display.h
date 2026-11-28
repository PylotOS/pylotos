#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Unified display C vtable backed by ESP-IDF esp_lcd panel drivers
 * (e.g., ili9342c, st7789v2, gc9107).
 */
typedef struct {
    const char *name;
    uint16_t width;
    uint16_t height;
    esp_err_t (*init)(void);
    esp_err_t (*fill)(uint16_t rgb565);
    esp_err_t (*draw_bitmap)(int x1, int y1, int x2, int y2, const uint16_t *pixels);
    esp_err_t (*flush)(void);
    esp_err_t (*sleep)(bool enable);
} hal_display_ops_t;

#ifdef __cplusplus
}
#endif
