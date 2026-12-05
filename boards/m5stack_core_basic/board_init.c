/**
 * @file board_init.c
 * @brief M5Stack Core Basic C HAL wiring: `ILI9342C` 320x240 LCD, 3 buttons, speaker.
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
    .board_id = "m5stack_core_basic",
    .board_name = "M5Stack Core Basic",
    .chip_name = "esp32",
    .hw_revision = "v2.7",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_SDCARD | HAL_CAP_BATTERY | HAL_CAP_AUDIO |
                    HAL_CAP_WIFI | HAL_CAP_BLE,
    .display_width = CORE_BASIC_LCD_WIDTH,
    .display_height = CORE_BASIC_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = CORE_BASIC_I2C_PORT,
    .grove_sda_gpio = CORE_BASIC_I2C_SDA_GPIO,
    .grove_scl_gpio = CORE_BASIC_I2C_SCL_GPIO,
    .sd_spi_host = 2,
    .sd_cs_gpio = CORE_BASIC_SD_CS_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = -1,
    .backlight_gpio = CORE_BASIC_LCD_BL_GPIO,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ILI9342C,
    .spi_host = 2,
    .sclk_gpio = CORE_BASIC_SPI_SCK_GPIO,
    .mosi_gpio = CORE_BASIC_SPI_MOSI_GPIO,
    .miso_gpio = CORE_BASIC_SPI_MISO_GPIO,
    .cs_gpio = CORE_BASIC_LCD_CS_GPIO,
    .dc_gpio = CORE_BASIC_LCD_DC_GPIO,
    .rst_gpio = CORE_BASIC_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = CORE_BASIC_LCD_WIDTH,
    .height = CORE_BASIC_LCD_HEIGHT,
    .madctl = 0x08,
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { CORE_BASIC_BTN_B_GPIO, CORE_BASIC_BTN_C_GPIO, CORE_BASIC_BTN_A_GPIO },
};

static const hal_audio_cfg_t s_audio_cfg = {
    .kind = HAL_AUDIO_PWM_BUZZER,
    .i2c_port = -1,
    .i2s_bclk_gpio = -1,
    .i2s_ws_gpio = -1,
    .i2s_dout_gpio = -1,
    .buzzer_gpio = CORE_BASIC_SPEAKER_GPIO,
    .i2s_din_gpio = -1,
    .i2s_mclk_gpio = -1,
};

esp_err_t hal_board_init(void) {
    (void)hal_i2c_bus_init(CORE_BASIC_I2C_PORT, CORE_BASIC_I2C_SDA_GPIO, CORE_BASIC_I2C_SCL_GPIO,
                           CORE_BASIC_I2C_FREQ_HZ);
    hal_spi_preinit_cs(CORE_BASIC_SD_CS_GPIO);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "CORE BASIC", PYLOTOS_VERSION);
    s_desc.pmic = hal_power_bind(&s_pwr_cfg, NULL);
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
