#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Unified PMIC / power-management C vtable implemented by chip drivers
 * (e.g., axp192, axp2101, ip5306, gpio_power).
 */
typedef struct {
    const char *name;
    esp_err_t (*init)(void);
    esp_err_t (*set_lcd_power)(bool on);
    esp_err_t (*set_backlight)(uint8_t pct);
    esp_err_t (*set_lcd_reset)(bool active);
    esp_err_t (*set_vibration)(uint8_t pct);
    esp_err_t (*get_battery_mv)(uint16_t *mv);
    esp_err_t (*get_battery_pct)(uint8_t *pct);
    esp_err_t (*is_charging)(bool *charging);
    esp_err_t (*power_off)(void);
} hal_pmic_ops_t;

#ifdef __cplusplus
}
#endif
