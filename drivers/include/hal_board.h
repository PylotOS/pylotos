#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"
#include "hal_display.h"
#include "hal_pmic.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    HAL_CAP_DISPLAY  = (1u << 0),
    HAL_CAP_TOUCH    = (1u << 1),
    HAL_CAP_KEYBOARD = (1u << 2),
    HAL_CAP_SDCARD   = (1u << 3),
    HAL_CAP_BATTERY  = (1u << 4),
    HAL_CAP_IMU      = (1u << 5),
    HAL_CAP_RTC      = (1u << 6),
    HAL_CAP_AUDIO    = (1u << 7),
    HAL_CAP_PSRAM    = (1u << 8),
    HAL_CAP_WIFI     = (1u << 9),
    HAL_CAP_BLE      = (1u << 10),
} hal_cap_flags_t;

typedef struct {
    const char *board_id;
    const char *board_name;
    const char *chip_name;
    const char *hw_revision;
    uint32_t capabilities;
    uint16_t display_width;
    uint16_t display_height;
    const hal_pmic_ops_t *pmic;
    const hal_display_ops_t *display;
} hal_board_desc_t;

/**
 * Implemented once per board under boards/<board_id>/board_init.c.
 */
esp_err_t hal_board_init(void);
const hal_board_desc_t *hal_board_get_desc(void);

#ifdef __cplusplus
}
#endif
