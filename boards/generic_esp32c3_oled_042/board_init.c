/**
 * @file board_init.c
 * @brief Generic ESP32-C3 0.42" OLED (RISC-V, 72x40 SSD1306 I2C OLED, 4 MiB Dual-OTA).
 */

#include "board_config.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "generic_esp32c3_oled_042",
    .board_name = "Generic ESP32-C3 0.42\" OLED",
    .chip_name = "esp32c3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = C3_OLED042_WIDTH,
    .display_height = C3_OLED042_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = C3_OLED042_I2C_PORT,
    .grove_sda_gpio = C3_OLED042_SDA_GPIO,
    .grove_scl_gpio = C3_OLED042_SCL_GPIO,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_SSD1306_I2C,
    .rst_gpio = -1,
    .width = C3_OLED042_WIDTH,
    .height = C3_OLED042_HEIGHT,
    .col_offset = C3_OLED042_COL_OFFSET,
    .row_offset = 0,
    .i2c_port = C3_OLED042_I2C_PORT,
    .i2c_addr = C3_OLED042_I2C_ADDR,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { C3_OLED042_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    (void)hal_i2c_bus_init(C3_OLED042_I2C_PORT, C3_OLED042_SDA_GPIO,
                           C3_OLED042_SCL_GPIO, 400000);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "C3 OLED", PYLOTOS_VERSION);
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
