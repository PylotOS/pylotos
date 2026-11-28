/**
 * @file board_init.c
 * @brief M5Stack CoreS3 / CoreS3 SE board descriptor and early C startup hook.
 */

#include "board_config.h"
#include "hal_board.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_cores3_desc = {
    .board_id = "m5stack_cores3",
    .board_name = "M5Stack CoreS3",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_IMU | HAL_CAP_RTC | HAL_CAP_AUDIO | HAL_CAP_PSRAM | HAL_CAP_WIFI |
                    HAL_CAP_BLE,
    .display_width = CORES3_LCD_WIDTH,
    .display_height = CORES3_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
};

esp_err_t hal_board_init(void) {
    /* Future phases will reuse drivers/pmic/axp2101, drivers/display/ili9342c,
     * drivers/touch/ft6336u, and bind the AW9523B I/O expander. */
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_cores3_desc;
}
