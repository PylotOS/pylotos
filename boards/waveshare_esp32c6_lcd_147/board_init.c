/**
 * @file board_init.c
 * @brief Waveshare ESP32-C6-LCD-1.47 C HAL wiring: ST7789V2 320x172 display, shared SD CS,
 *        LEDC backlight, instant 2B-2 boot splash, and single-button navigation.
 */

#include "board_config.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "waveshare_esp32c6_lcd_147",
    .board_name = "Waveshare ESP32-C6-LCD-1.47",
    .chip_name = "esp32c6",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_SDCARD | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = WS_C6_LCD_WIDTH,
    .display_height = WS_C6_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 0,
    .grove_sda_gpio = WS_C6_I2C0_SDA_GPIO,
    .grove_scl_gpio = WS_C6_I2C0_SCL_GPIO,
    .sd_spi_host = WS_C6_SD_HOST,
    .sd_cs_gpio = WS_C6_SD_CS_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = -1,
    .backlight_gpio = WS_C6_LCD_BL_GPIO,
    .backlight_active_low = false,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ST7789V2,
    .spi_host = WS_C6_LCD_HOST,
    .sclk_gpio = WS_C6_LCD_SCLK_GPIO,
    .mosi_gpio = WS_C6_LCD_MOSI_GPIO,
    .miso_gpio = WS_C6_LCD_MISO_GPIO,
    .cs_gpio = WS_C6_LCD_CS_GPIO,
    .dc_gpio = WS_C6_LCD_DC_GPIO,
    .rst_gpio = WS_C6_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = WS_C6_LCD_WIDTH,
    .height = WS_C6_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 34,
    .madctl = 0x68, /* Landscape 320x172 (MX | MV | BGR) */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { WS_C6_BOOT_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    hal_spi_preinit_cs(WS_C6_SD_CS_GPIO);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "WAVESHARE C6 1.47", PYLOTOS_VERSION);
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
