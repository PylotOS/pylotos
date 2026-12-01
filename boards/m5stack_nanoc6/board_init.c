/**
 * @file board_init.c
 * @brief M5Stack NanoC6 (RISC-V ESP32-C6) C HAL wiring: status blue LED, Grove I2C0, button.
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"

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
    .grove_i2c_port = 0,
    .grove_sda_gpio = NANOC6_GROVE_SDA_GPIO,
    .grove_scl_gpio = NANOC6_GROVE_SCL_GPIO,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { NANOC6_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    /* Light the onboard blue status LED on boot so headless NanoC6 signals power/life. */
    gpio_reset_pin(NANOC6_LED_BLUE_GPIO);
    gpio_set_direction(NANOC6_LED_BLUE_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(NANOC6_LED_BLUE_GPIO, 1);

    (void)hal_input_init(&s_in_cfg);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_nanoc6_desc;
}
