/**
 * @file board_init.c
 * @brief M5Stack NanoC6 (RISC-V ESP32-C6) board descriptor and early C startup hook.
 */

#include "board_config.h"
#include "hal_board.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_nanoc6_desc = {
    .board_id = "m5stack_nanoc6",
    .board_name = "M5Stack NanoC6",
    .chip_name = "esp32c6",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = 0,
    .display_height = 0,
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
    return &s_nanoc6_desc;
}
