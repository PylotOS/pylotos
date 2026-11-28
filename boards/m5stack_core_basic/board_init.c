/**
 * @file board_init.c
 * @brief M5Stack Core Basic board descriptor and early C startup hook.
 */

#include "board_config.h"
#include "hal_board.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_core_basic_desc = {
    .board_id = "m5stack_core_basic",
    .board_name = "M5Stack Core Basic",
    .chip_name = "esp32",
    .hw_revision = "v2.7",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_SDCARD | HAL_CAP_BATTERY | HAL_CAP_AUDIO |
                    HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = CORE_BASIC_LCD_WIDTH,
    .display_height = CORE_BASIC_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
};

esp_err_t hal_board_init(void) {
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_core_basic_desc;
}
