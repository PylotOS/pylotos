/**
 * @file board_init.c
 * @brief LilyGO T-Embed C HAL wiring: GPIO46 power-hold latch, 320x170 ST7789V2 LCD,
 *        quadrature rotary encoder + center button, battery ADC, and shared microSD CS guard.
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "lilygo_t_embed",
    .board_name = "LilyGO T-Embed",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = TEMBED_LCD_WIDTH,
    .display_height = TEMBED_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 0,
    .grove_sda_gpio = TEMBED_I2C0_SDA_GPIO,
    .grove_scl_gpio = TEMBED_I2C0_SCL_GPIO,
    .sd_spi_host = TEMBED_SD_HOST,
    .sd_cs_gpio = TEMBED_SD_CS_GPIO,
    .sd_sck_gpio = TEMBED_SD_SCLK_GPIO,
    .sd_mosi_gpio = TEMBED_SD_MOSI_GPIO,
    .sd_miso_gpio = TEMBED_SD_MISO_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = TEMBED_POWER_ON_GPIO,
    .backlight_gpio = TEMBED_LCD_BL_GPIO,
    .backlight_active_low = false,
    .bat_adc_gpio = TEMBED_BAT_ADC_GPIO,
    .bat_divider_num = 2,
    .bat_divider_den = 1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ST7789V2,
    .spi_host = TEMBED_LCD_HOST,
    .sclk_gpio = TEMBED_LCD_SCLK_GPIO,
    .mosi_gpio = TEMBED_LCD_MOSI_GPIO,
    .miso_gpio = -1,
    .cs_gpio = TEMBED_LCD_CS_GPIO,
    .dc_gpio = TEMBED_LCD_DC_GPIO,
    .rst_gpio = TEMBED_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = TEMBED_LCD_WIDTH,
    .height = TEMBED_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 35,
    .madctl = 0x68, /* Landscape 320x170 (MX | MV | BGR) */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = TEMBED_ENC_A_GPIO,
    .enc_b_gpio = TEMBED_ENC_B_GPIO,
    .btn_gpios = { TEMBED_ENC_BTN_GPIO, -1, -1 },
    .single_btn_nav = false,
};

esp_err_t hal_board_init(void) {
    /* Latch battery power rail HIGH immediately on wake */
    gpio_reset_pin(TEMBED_POWER_ON_GPIO);
    gpio_set_direction(TEMBED_POWER_ON_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(TEMBED_POWER_ON_GPIO, 1);

    hal_spi_preinit_cs(TEMBED_SD_CS_GPIO);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "LILYGO T-EMBED", PYLOTOS_VERSION);
    s_desc.pmic = hal_power_bind(&s_pwr_cfg, NULL);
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
