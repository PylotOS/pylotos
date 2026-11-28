/**
 * @file board_init.c
 * @brief M5Stack Cardputer ADV board descriptor and early C startup integration.
 *
 * Connects the Cardputer ADV profile to MicroPython via `MICROPY_BOARD_STARTUP`
 * without modifying upstream MicroPython. Because the Cardputer ADV uses an
 * ESP32-S3FN8 without external PSRAM, `HAL_CAP_PSRAM` is intentionally omitted
 * so display drivers automatically fall back to low-RAM partial stripe buffers.
 */

#include "board_config.h"
#include "hal_board.h"

/** Upstream MicroPython default board startup (defined in ports/esp32/main.c). */
extern void boardctrl_startup(void);

static hal_board_desc_t s_cardputer_adv_desc = {
    .board_id = "m5stack_cardputer_adv",
    .board_name = "M5Stack Cardputer ADV",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_KEYBOARD | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_IMU | HAL_CAP_AUDIO | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = CARDPUTER_ADV_LCD_WIDTH,
    .display_height = CARDPUTER_ADV_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
};

esp_err_t hal_board_init(void) {
    /* Future phases will bind shared I2C0 (TCA8418 + BMI270 + ES8311),
     * ST7789V2 display on SPI2_HOST, microSD on SPI3_HOST, and ADC battery sense. */
    return ESP_OK;
}

/**
 * @brief Early ESP-IDF boot hook invoked by MicroPython before `mp_task` starts.
 */
void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_cardputer_adv_desc;
}
