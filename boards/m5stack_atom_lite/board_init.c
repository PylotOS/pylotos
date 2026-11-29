/**
 * @file board_init.c
 * @brief M5Stack Atom Lite C HAL wiring: Grove Port.A I2C0 and top button (`GPIO39`).
 */

#include "board_config.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_atom_lite_desc = {
    .board_id = "m5stack_atom_lite",
    .board_name = "M5Stack Atom Lite",
    .chip_name = "esp32",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = 0,
    .display_height = 0,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 0,
    .grove_sda_gpio = ATOM_LITE_GROVE_SDA_GPIO,
    .grove_scl_gpio = ATOM_LITE_GROVE_SCL_GPIO,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { ATOM_LITE_BTN_GPIO, -1, -1 },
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
    return &s_atom_lite_desc;
}
