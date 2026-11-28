/**
 * @file board_init.c
 * @brief M5Stack Cardputer (v1.0 / v1.1) board descriptor and early C startup hook.
 */

#include "board_config.h"
#include "hal_board.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_cardputer_desc = {
    .board_id = "m5stack_cardputer",
    .board_name = "M5Stack Cardputer",
    .chip_name = "esp32s3",
    .hw_revision = "v1.1",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_KEYBOARD | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_AUDIO | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = CARDPUTER_LCD_WIDTH,
    .display_height = CARDPUTER_LCD_HEIGHT,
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
    return &s_cardputer_desc;
}
