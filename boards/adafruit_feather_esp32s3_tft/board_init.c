/**
 * @file board_init.c
 * @brief Adafruit Feather ESP32-S3 TFT C HAL wiring: TFT/I2C power rail (GPIO21),
 *        240x135 ST7789V2 display, instant 2B-2 boot logo, and STEMMA QT I2C0.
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
    .board_id = "adafruit_feather_esp32s3_tft",
    .board_name = "Adafruit Feather ESP32-S3 TFT",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = FEATHER_TFT_WIDTH,
    .display_height = FEATHER_TFT_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 0,
    .grove_sda_gpio = FEATHER_I2C0_SDA_GPIO,
    .grove_scl_gpio = FEATHER_I2C0_SCL_GPIO,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = FEATHER_TFT_PWR_GPIO,
    .backlight_gpio = FEATHER_TFT_BL_GPIO,
    .backlight_active_low = false,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ST7789V2,
    .spi_host = FEATHER_TFT_HOST,
    .sclk_gpio = FEATHER_TFT_SCLK_GPIO,
    .mosi_gpio = FEATHER_TFT_MOSI_GPIO,
    .miso_gpio = FEATHER_TFT_MISO_GPIO,
    .cs_gpio = FEATHER_TFT_CS_GPIO,
    .dc_gpio = FEATHER_TFT_DC_GPIO,
    .rst_gpio = FEATHER_TFT_RST_GPIO,
    .pclk_hz = 40000000,
    .width = FEATHER_TFT_WIDTH,
    .height = FEATHER_TFT_HEIGHT,
    .col_offset = 40,
    .row_offset = 53,
    .madctl = 0x68, /* Landscape 240x135 (MX | MV | BGR) */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { FEATHER_BOOT_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

esp_err_t hal_board_init(void) {
    /* Power up the onboard TFT and STEMMA QT I2C rail before panel init */
    gpio_reset_pin(FEATHER_TFT_PWR_GPIO);
    gpio_set_direction(FEATHER_TFT_PWR_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(FEATHER_TFT_PWR_GPIO, 1);

    (void)hal_i2c_bus_init(0, FEATHER_I2C0_SDA_GPIO, FEATHER_I2C0_SCL_GPIO, 400000);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "FEATHER S3 TFT", PYLOTOS_VERSION);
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
