/**
 * @file board_init.c
 * @brief M5Stack Core2 board descriptor and early C startup integration.
 *
 * This file connects the M5Stack Core2 hardware profile to MicroPython's startup
 * lifecycle without modifying any upstream MicroPython source files:
 *
 * 1. `mpconfigboard.h` redirects `MICROPY_BOARD_STARTUP` to @ref pylotos_board_startup.
 * 2. ESP-IDF enters `app_main()` (in MicroPython's `ports/esp32/main.c`), which calls
 *    @ref pylotos_board_startup before spawning the MicroPython FreeRTOS task.
 * 3. @ref pylotos_board_startup first calls MicroPython's default `boardctrl_startup()`
 *    (which initializes NVS flash and detects physical SPI flash size), and then invokes
 *    @ref hal_board_init so board power rails and drivers are ready before Python boots.
 */

#include "board_config.h"
#include "hal_board.h"

/** Upstream MicroPython default board startup (defined in ports/esp32/main.c). */
extern void boardctrl_startup(void);

/**
 * Singleton descriptor for the M5Stack Core2 board.
 *
 * In Phase 2, `hw_revision`, `pmic`, and `display` will be populated dynamically
 * during @ref hal_board_init after probing I2C address 0x34 (AXP192 vs. AXP2101).
 */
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
    /*
     * Phase 1 foundation: descriptor and boot hook are live.
     * Phase 2 will initialize shared I2C0/VSPI buses and read the PMIC chip ID
     * register at 0x34 to distinguish Core2 v1.0 (AXP192) vs. v1.1 (AXP2101).
     */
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
    return &s_core2_desc;
}
