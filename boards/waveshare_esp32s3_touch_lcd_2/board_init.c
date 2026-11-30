/**
 * @file board_init.c
 * @brief Waveshare ESP32-S3-Touch-LCD-2 C HAL wiring: 320x240 ST7789T3 IPS display,
 *        CST816D I2C capacitive touch (`0x15`), shared microSD CS guard, and battery ADC.
 */

#include "board_config.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "waveshare_esp32s3_touch_lcd_2",
    .board_name = "Waveshare ESP32-S3-Touch-LCD-2",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_IMU | HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = WS_TLCD2_LCD_WIDTH,
    .display_height = WS_TLCD2_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = WS_TLCD2_I2C_PORT,
    .grove_sda_gpio = WS_TLCD2_I2C_SDA_GPIO,
    .grove_scl_gpio = WS_TLCD2_I2C_SCL_GPIO,
    .sd_spi_host = WS_TLCD2_SD_HOST,
    .sd_cs_gpio = WS_TLCD2_SD_CS_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = -1,
    .backlight_gpio = WS_TLCD2_LCD_BL_GPIO,
    .backlight_active_low = false,
    .bat_adc_gpio = WS_TLCD2_BAT_ADC_GPIO,
    .bat_divider_num = 3,
    .bat_divider_den = 1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ST7789V2,
    .spi_host = WS_TLCD2_LCD_HOST,
    .sclk_gpio = WS_TLCD2_LCD_SCLK_GPIO,
    .mosi_gpio = WS_TLCD2_LCD_MOSI_GPIO,
    .miso_gpio = WS_TLCD2_LCD_MISO_GPIO,
    .cs_gpio = WS_TLCD2_LCD_CS_GPIO,
    .dc_gpio = WS_TLCD2_LCD_DC_GPIO,
    .rst_gpio = WS_TLCD2_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = WS_TLCD2_LCD_WIDTH,
    .height = WS_TLCD2_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 0,
    .madctl = 0x68, /* Landscape 320x240 (MX | MV | BGR) */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = WS_TLCD2_I2C_PORT,
    .touch_kind = HAL_TOUCH_CST816,
    .touch_i2c_addr = WS_TLCD2_TOUCH_ADDR,
    .touch_irq_gpio = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { WS_TLCD2_BOOT_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    hal_spi_preinit_cs(WS_TLCD2_SD_CS_GPIO);
    (void)hal_i2c_bus_init(WS_TLCD2_I2C_PORT, WS_TLCD2_I2C_SDA_GPIO, WS_TLCD2_I2C_SCL_GPIO, 400000);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "WAVESHARE LCD 2", PYLOTOS_VERSION);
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
