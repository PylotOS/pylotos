/**
 * @file board_init.c
 * @brief M5Stack Dial board descriptor and early power-hold latch.
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "hal_board.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_dial_desc = {
    .board_id = "m5stack_dial",
    .board_name = "M5Stack Dial",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_RTC | HAL_CAP_AUDIO |
                    HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = DIAL_LCD_WIDTH,
    .display_height = DIAL_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
};

esp_err_t hal_board_init(void) {
    /* Latch power-hold pin HIGH so the Dial stays powered after wake-on-button. */
    gpio_reset_pin(DIAL_POWER_HOLD_GPIO);
    gpio_set_direction(DIAL_POWER_HOLD_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(DIAL_POWER_HOLD_GPIO, 1);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_dial_desc;
}
