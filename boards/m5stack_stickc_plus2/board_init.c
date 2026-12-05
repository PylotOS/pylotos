/**
 * @file board_init.c
 * @brief M5Stack StickC Plus2 C HAL wiring: early GPIO4 battery power-hold latch,
 *        `ST7789V2` 135x240 LCD, `MPU6886` + `BM8563` I2C0, ADC battery, 3 buttons, buzzer.
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "hal_audio.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_stickc_p2_desc = {
    .board_id = "m5stack_stickc_plus2",
    .board_name = "M5Stack StickC Plus2",
    .chip_name = "esp32",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_BATTERY | HAL_CAP_IMU | HAL_CAP_RTC |
                    HAL_CAP_AUDIO | HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = STICKC_P2_LCD_WIDTH,
    .display_height = STICKC_P2_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 1,
    .grove_sda_gpio = GPIO_NUM_32,
    .grove_scl_gpio = GPIO_NUM_33,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = STICKC_P2_POWER_HOLD_GPIO,
    .backlight_gpio = STICKC_P2_LCD_BL_GPIO,
    .bat_adc_gpio = STICKC_P2_BAT_ADC_GPIO,
    .bat_divider_num = 2,
    .bat_divider_den = 1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ST7789V2,
    .spi_host = 1, /* SPI2_HOST (HSPI) */
    .sclk_gpio = STICKC_P2_LCD_SCK_GPIO,
    .mosi_gpio = STICKC_P2_LCD_MOSI_GPIO,
    .miso_gpio = -1,
    .cs_gpio = STICKC_P2_LCD_CS_GPIO,
    .dc_gpio = STICKC_P2_LCD_DC_GPIO,
    .rst_gpio = STICKC_P2_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = STICKC_P2_LCD_WIDTH,
    .height = STICKC_P2_LCD_HEIGHT,
    .col_offset = 52,
    .row_offset = 40,
    .madctl = 0x08,
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { STICKC_P2_BTN_A_GPIO, STICKC_P2_BTN_B_GPIO, STICKC_P2_BTN_C_GPIO },
};

static const hal_audio_cfg_t s_audio_cfg = {
    .kind = HAL_AUDIO_PWM_BUZZER,
    .i2c_port = -1,
    .i2s_bclk_gpio = -1,
    .i2s_ws_gpio = -1,
    .i2s_dout_gpio = -1,
    .buzzer_gpio = STICKC_P2_BUZZER_GPIO,
    .i2s_din_gpio = -1,
    .i2s_mclk_gpio = -1,
};

esp_err_t hal_board_init(void) {
    /* Latch battery power-hold pin HIGH immediately so StickC Plus2 stays powered off-USB. */
    gpio_reset_pin(STICKC_P2_POWER_HOLD_GPIO);
    gpio_set_direction(STICKC_P2_POWER_HOLD_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(STICKC_P2_POWER_HOLD_GPIO, 1);

    (void)hal_i2c_bus_init(STICKC_P2_I2C_PORT, STICKC_P2_I2C_SDA_GPIO, STICKC_P2_I2C_SCL_GPIO,
                           STICKC_P2_I2C_FREQ_HZ);
    s_stickc_p2_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_stickc_p2_desc.display, "STICKC PLUS2", PYLOTOS_VERSION);
    s_stickc_p2_desc.pmic = hal_power_bind(&s_pwr_cfg, NULL);
    (void)hal_input_init(&s_in_cfg);
    (void)hal_audio_init(&s_audio_cfg);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_stickc_p2_desc;
}
