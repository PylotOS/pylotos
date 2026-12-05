/**
 * @file board_init.c
 * @brief M5Stack Core2 (v1.0 & v1.1) C HAL wiring: runtime AXP192/AXP2101 auto-detect,
 *        `ILI9342C` 320x240 IPS display, `FT6336U` touch, and I2S audio.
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
    .board_id = "m5stack_core2",
    .board_name = "M5Stack Core2",
    .chip_name = "esp32",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_IMU | HAL_CAP_RTC | HAL_CAP_AUDIO | HAL_CAP_PSRAM |
                    HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = CORE2_LCD_WIDTH,
    .display_height = CORE2_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = CORE2_GROVE_PORT,
    .grove_sda_gpio = CORE2_GROVE_SDA_GPIO,
    .grove_scl_gpio = CORE2_GROVE_SCL_GPIO,
    .sd_spi_host = 2,
    .sd_cs_gpio = CORE2_SD_CS_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_AXP_AUTODETECT,
    .axp_variant = HAL_AXP_VAR_CORE2,
    .i2c_port = CORE2_I2C_PORT,
    .pmic_i2c_addr = CORE2_I2C_ADDR_PMIC,
    .ina_i2c_addr = CORE2_I2C_ADDR_INA,
    .power_hold_gpio = -1,
    .backlight_gpio = -1,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ILI9342C,
    .spi_host = 2, /* SPI3_HOST (VSPI) */
    .sclk_gpio = CORE2_SPI_SCK_GPIO,
    .mosi_gpio = CORE2_SPI_MOSI_GPIO,
    .miso_gpio = CORE2_SPI_MISO_GPIO,
    .cs_gpio = CORE2_LCD_CS_GPIO,
    .dc_gpio = CORE2_LCD_DC_GPIO,
    .rst_gpio = -1, /* Driven by AXP192 / AXP2101 */
    .pclk_hz = 40000000,
    .width = CORE2_LCD_WIDTH,
    .height = CORE2_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 0,
    .madctl = 0x08, /* BGR */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = CORE2_I2C_PORT,
    .touch_i2c_addr = CORE2_I2C_ADDR_TOUCH,
    .touch_irq_gpio = CORE2_TOUCH_INT_GPIO,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { -1, -1, -1 },
};

static const hal_audio_cfg_t s_audio_cfg = {
    .kind = HAL_AUDIO_I2S_SIMPLE,
    .i2c_port = -1,
    .i2s_bclk_gpio = CORE2_I2S_BCLK_GPIO,
    .i2s_ws_gpio = CORE2_I2S_LRCK_GPIO,
    .i2s_dout_gpio = CORE2_I2S_DOUT_GPIO,
    .buzzer_gpio = -1,
    .i2s_din_gpio = -1,
    .i2s_mclk_gpio = -1,
};

esp_err_t hal_board_init(void) {
    (void)hal_i2c_bus_init(CORE2_I2C_PORT, CORE2_I2C_SDA_GPIO, CORE2_I2C_SCL_GPIO,
                           CORE2_I2C_FREQ_HZ);
    /* Bind PMIC first on Core2 so LCD power & reset rails come up before SPI init */
    s_desc.pmic = hal_power_bind(&s_pwr_cfg, &s_desc.hw_revision);
    hal_spi_preinit_cs(CORE2_SD_CS_GPIO);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "M5STACK CORE2", PYLOTOS_VERSION);
    (void)hal_input_init(&s_in_cfg);
    (void)hal_audio_init(&s_audio_cfg);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_desc;
}
