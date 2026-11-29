/**
 * @file board_init.c
 * @brief M5Stack CoreS3 C HAL wiring: `AXP2101` + `AW9523B`, `ILI9342C` 320x240 LCD,
 *        and `FT6336U` capacitive touch.
 */

#include "board_config.h"
#include "hal_audio.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "m5stack_cores3",
    .board_name = "M5Stack CoreS3",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_IMU | HAL_CAP_RTC | HAL_CAP_AUDIO | HAL_CAP_PSRAM |
                    HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = CORES3_LCD_WIDTH,
    .display_height = CORES3_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 1,
    .grove_sda_gpio = CORES3_GROVE_SDA_GPIO,
    .grove_scl_gpio = CORES3_GROVE_SCL_GPIO,
    .sd_spi_host = 1,
    .sd_cs_gpio = CORES3_SD_CS_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_AXP_AUTODETECT,
    .axp_variant = HAL_AXP_VAR_CORES3,
    .i2c_port = CORES3_I2C_PORT,
    .pmic_i2c_addr = CORES3_I2C_ADDR_PMIC,
    .ioexp_i2c_addr = CORES3_I2C_ADDR_IOEXP,
    .power_hold_gpio = -1,
    .backlight_gpio = -1,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ILI9342C,
    .spi_host = 1, /* SPI2_HOST */
    .sclk_gpio = CORES3_SPI_SCK_GPIO,
    .mosi_gpio = CORES3_SPI_MOSI_GPIO,
    .miso_gpio = -1, /* GPIO35 acts as LCD DC during display transfers */
    .cs_gpio = CORES3_LCD_CS_GPIO,
    .dc_gpio = CORES3_LCD_DC_GPIO,
    .rst_gpio = -1,
    .pclk_hz = 40000000,
    .width = CORES3_LCD_WIDTH,
    .height = CORES3_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 0,
    .madctl = 0x08,
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = CORES3_I2C_PORT,
    .touch_i2c_addr = CORES3_I2C_ADDR_TOUCH,
    .touch_irq_gpio = CORES3_TOUCH_INT_GPIO,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { -1, -1, -1 },
};

esp_err_t hal_board_init(void) {
    (void)hal_i2c_bus_init(CORES3_I2C_PORT, CORES3_I2C_SDA_GPIO, CORES3_I2C_SCL_GPIO,
                           CORES3_I2C_FREQ_HZ);
    s_desc.pmic = hal_power_bind(&s_pwr_cfg, &s_desc.hw_revision);
    hal_spi_preinit_cs(CORES3_SD_CS_GPIO);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "M5STACK CORES3", PYLOTOS_VERSION);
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
