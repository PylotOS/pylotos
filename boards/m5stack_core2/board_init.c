#include "board_config.h"
#include "hal_board.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_core2_desc = {
    .board_id = "m5stack_core2",
    .board_name = "M5Stack Core2",
    .chip_name = "esp32",
    .hw_revision = "unprobed",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_IMU | HAL_CAP_RTC | HAL_CAP_AUDIO | HAL_CAP_PSRAM | HAL_CAP_WIFI |
                    HAL_CAP_BLE,
    .display_width = CORE2_LCD_WIDTH,
    .display_height = CORE2_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
};

esp_err_t hal_board_init(void) {
    /* Phase 2 will initialize shared I2C0/VSPI and probe 0x34 to distinguish
     * Core2 v1.0 (AXP192) vs. Core2 v1.1 (AXP2101 + INA3221). */
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_core2_desc;
}
