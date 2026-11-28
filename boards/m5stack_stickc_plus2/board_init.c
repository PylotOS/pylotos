/**
 * @file board_init.c
 * @brief M5Stack StickC Plus2 board descriptor and early power-hold latch.
 *
 * CRITICAL HARDWARE DETAIL:
 * On StickC Plus2, releasing the power button cuts battery power immediately unless
 * firmware drives `STICKC_P2_POWER_HOLD_GPIO` (GPIO 4) HIGH during early startup.
 * We latch GPIO 4 right inside @ref hal_board_init before MicroPython even boots!
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "hal_board.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_stickc_p2_desc = {
    .board_id = "m5stack_stickc_plus2",
    .board_name = "M5Stack StickC Plus2",
    .chip_name = "esp32",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_BATTERY | HAL_CAP_IMU | HAL_CAP_RTC |
                    HAL_CAP_AUDIO | HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = STICKC_P2_LCD_WIDTH,
    .display_height = STICKC_P2_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
};

esp_err_t hal_board_init(void) {
    /* Latch battery power-hold pin HIGH so the StickC Plus2 stays powered off-USB. */
    gpio_reset_pin(STICKC_P2_POWER_HOLD_GPIO);
    gpio_set_direction(STICKC_P2_POWER_HOLD_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(STICKC_P2_POWER_HOLD_GPIO, 1);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_stickc_p2_desc;
}
