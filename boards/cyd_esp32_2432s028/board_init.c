/**
 * @file board_init.c
 * @brief Sunton CYD 2.8" (ESP32-2432S028R) C HAL wiring: ILI9341 320x240 TFT,
 *        XPT2046 resistive touch, LEDC backlight, microSD CS guard, and instant 2B-2 splash.
 */

#include "board_config.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "cyd_esp32_2432s028",
    .board_name = "Sunton CYD 2.8\"",
    .chip_name = "esp32",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_SDCARD | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = CYD_LCD_WIDTH,
    .display_height = CYD_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 0,
    .grove_sda_gpio = CYD_I2C0_SDA_GPIO,
    .grove_scl_gpio = CYD_I2C0_SCL_GPIO,
    .sd_spi_host = CYD_SD_HOST,
    .sd_cs_gpio = CYD_SD_CS_GPIO,
    .sd_sck_gpio = CYD_SD_SCLK_GPIO,
    .sd_mosi_gpio = CYD_SD_MOSI_GPIO,
    .sd_miso_gpio = CYD_SD_MISO_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = -1,
    .backlight_gpio = CYD_LCD_BL_GPIO,
    .backlight_active_low = false,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ILI9341,
    .spi_host = CYD_LCD_HOST,
    .sclk_gpio = CYD_LCD_SCLK_GPIO,
    .mosi_gpio = CYD_LCD_MOSI_GPIO,
    .miso_gpio = CYD_LCD_MISO_GPIO,
    .cs_gpio = CYD_LCD_CS_GPIO,
    .dc_gpio = CYD_LCD_DC_GPIO,
    .rst_gpio = CYD_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = CYD_LCD_WIDTH,
    .height = CYD_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 0,
    .madctl = 0x28, /* Landscape 320x240 (MV | BGR) */
    .invert_colors = false,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .touch_kind = HAL_TOUCH_XPT2046,
    .touch_irq_gpio = CYD_XPT_IRQ_GPIO,
    .touch_width = CYD_LCD_WIDTH,
    .touch_height = CYD_LCD_HEIGHT,
    .xpt_sclk_gpio = CYD_XPT_SCLK_GPIO,
    .xpt_mosi_gpio = CYD_XPT_MOSI_GPIO,
    .xpt_miso_gpio = CYD_XPT_MISO_GPIO,
    .xpt_cs_gpio = CYD_XPT_CS_GPIO,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { CYD_BOOT_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    hal_spi_preinit_cs(CYD_SD_CS_GPIO);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "CYD 2.8 TFT", PYLOTOS_VERSION);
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
