/**
 * @file board_init.c
 * @brief M5Stack AtomS3R C HAL wiring: `GC9107` 128x128 IPS LCD, I2C `0x30` backlight,
 *        `BMI270` + `BMM150`, 8 MiB Octal PSRAM, and screen button.
 */

#include "board_config.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_atoms3r_desc = {
    .board_id = "m5stack_atoms3r",
    .board_name = "M5Stack AtomS3R",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_IMU | HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = ATOMS3R_LCD_WIDTH,
    .display_height = ATOMS3R_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 1,
    .grove_sda_gpio = ATOMS3R_GROVE_SDA_GPIO,
    .grove_scl_gpio = ATOMS3R_GROVE_SCL_GPIO,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = ATOMS3R_I2C_PORT,
    .bl_i2c_addr = ATOMS3R_I2C_ADDR_BL,
    .power_hold_gpio = -1,
    .backlight_gpio = -1,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_GC9107,
    .spi_host = 1, /* SPI2_HOST */
    .sclk_gpio = ATOMS3R_LCD_SCK_GPIO,
    .mosi_gpio = ATOMS3R_LCD_MOSI_GPIO,
    .miso_gpio = -1,
    .cs_gpio = ATOMS3R_LCD_CS_GPIO,
    .dc_gpio = ATOMS3R_LCD_DC_GPIO,
    .rst_gpio = ATOMS3R_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = ATOMS3R_LCD_WIDTH,
    .height = ATOMS3R_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 32,
    .madctl = 0x08,
    .invert_colors = false,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { ATOMS3R_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    (void)hal_i2c_bus_init(ATOMS3R_I2C_PORT, ATOMS3R_I2C_SDA_GPIO, ATOMS3R_I2C_SCL_GPIO,
                           ATOMS3R_I2C_FREQ_HZ);
    s_atoms3r_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_atoms3r_desc.display, "ATOMS3R", PYLOTOS_VERSION);
    s_atoms3r_desc.pmic = hal_power_bind(&s_pwr_cfg, NULL);
    (void)hal_input_init(&s_in_cfg);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_atoms3r_desc;
}
