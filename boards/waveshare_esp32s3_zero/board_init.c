/**
 * @file board_init.c
 * @brief Waveshare ESP32-S3-Zero (4 MiB Flash, 2 MiB Quad PSRAM, Dual-OTA) C HAL wiring.
 */

#include "board_config.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "waveshare_esp32s3_zero",
    .board_name = "Waveshare ESP32-S3-Zero",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = 0,
    .display_height = 0,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 0,
    .grove_sda_gpio = WS_S3_ZERO_I2C0_SDA_GPIO,
    .grove_scl_gpio = WS_S3_ZERO_I2C0_SCL_GPIO,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { WS_S3_ZERO_BOOT_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    (void)hal_input_init(&s_in_cfg);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_desc;
}
