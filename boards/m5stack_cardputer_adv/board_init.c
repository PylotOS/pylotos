/**
 * @file board_init.c
 * @brief M5Stack Cardputer ADV C HAL wiring: I2C0 (`TCA8418` + `BMI270` + `ES8311`),
 *        `ST7789V2` 240x135 SPI2 display, ADC battery gauge, and instant 2B-2 Boot Logo.
 */

#include "board_config.h"
#include "esp_log.h"
#include "hal_audio.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"
#include "hal_wireless.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "m5stack_cardputer_adv",
    .board_name = "M5Stack Cardputer ADV",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_KEYBOARD | HAL_CAP_SDCARD | HAL_CAP_BATTERY |
                    HAL_CAP_IMU | HAL_CAP_AUDIO | HAL_CAP_WIFI | HAL_CAP_BLE |
                    HAL_CAP_IR | HAL_CAP_USB_OTG,
    .display_width = CARDPUTER_ADV_LCD_WIDTH,
    .display_height = CARDPUTER_ADV_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = CARDPUTER_ADV_GROVE_PORT,
    .grove_sda_gpio = CARDPUTER_ADV_GROVE_SDA_GPIO,
    .grove_scl_gpio = CARDPUTER_ADV_GROVE_SCL_GPIO,
    .sd_spi_host = CARDPUTER_ADV_SD_HOST,
    .sd_cs_gpio = CARDPUTER_ADV_SD_CS_GPIO,
    .sd_sck_gpio = CARDPUTER_ADV_SD_SCLK_GPIO,
    .sd_mosi_gpio = CARDPUTER_ADV_SD_MOSI_GPIO,
    .sd_miso_gpio = CARDPUTER_ADV_SD_MISO_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = -1,
    .backlight_gpio = CARDPUTER_ADV_LCD_BL_GPIO,
    .backlight_active_low = false,
    .bat_adc_gpio = CARDPUTER_ADV_BAT_ADC_GPIO,
    .bat_divider_num = 2,
    .bat_divider_den = 1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ST7789V2,
    .spi_host = CARDPUTER_ADV_LCD_HOST,
    .sclk_gpio = CARDPUTER_ADV_LCD_SCLK_GPIO,
    .mosi_gpio = CARDPUTER_ADV_LCD_MOSI_GPIO,
    .miso_gpio = -1,
    .cs_gpio = CARDPUTER_ADV_LCD_CS_GPIO,
    .dc_gpio = CARDPUTER_ADV_LCD_DC_GPIO,
    .rst_gpio = CARDPUTER_ADV_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = CARDPUTER_ADV_LCD_WIDTH,
    .height = CARDPUTER_ADV_LCD_HEIGHT,
    .col_offset = 40,
    .row_offset = 53,
    .madctl = 0x68, /* Landscape 240x135 (MX | MV | BGR) */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_TCA8418,
    .i2c_port = CARDPUTER_ADV_I2C_PORT,
    .kbd_i2c_addr = CARDPUTER_ADV_I2C_ADDR_KBD,
    .kbd_irq_gpio = CARDPUTER_ADV_KBD_INT_GPIO,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { CARDPUTER_ADV_BTN_G0_GPIO, -1, -1 },
    .single_btn_nav = false,
};

static const hal_audio_cfg_t s_audio_cfg = {
    .kind = HAL_AUDIO_I2S_ES8311,
    .i2c_port = CARDPUTER_ADV_I2C_PORT,
    .codec_i2c_addr = CARDPUTER_ADV_I2C_ADDR_AUDIO,
    .i2s_bclk_gpio = CARDPUTER_ADV_I2S_BCLK_GPIO,
    .i2s_ws_gpio = CARDPUTER_ADV_I2S_WS_GPIO,
    .i2s_dout_gpio = CARDPUTER_ADV_I2S_DOUT_GPIO,
    .buzzer_gpio = -1,
    .i2s_din_gpio = CARDPUTER_ADV_I2S_DIN_GPIO,
    .i2s_mclk_gpio = -1,
};

static const hal_ir_hw_cfg_t s_ir_cfg = {
    .tx_gpio = CARDPUTER_ADV_IR_TX_GPIO,
    .rx_gpio = -1,
    .carrier_hz = 38000,
};

static const hal_exp_port_t s_exp_ports[] = {
    {
        .name = "grove_a",
        .modes = "i2c,uart,gpio,rmt",
        .i2c_port = CARDPUTER_ADV_GROVE_PORT,
        .spi_host = -1,
        .uart_port = 1,
        .pins = { CARDPUTER_ADV_GROVE_SDA_GPIO, CARDPUTER_ADV_GROVE_SCL_GPIO, -1, -1, -1, -1 },
        .rf_sw_i2c_port = -1,
    },
    {
        .name = "ext_cap",
        .modes = "spi,uart,i2c",
        .i2c_port = CARDPUTER_ADV_I2C_PORT,
        .spi_host = CARDPUTER_ADV_SD_HOST, /* SPI3 shared with SD on EXT header */
        .uart_port = 2,
        .pins = { 5, 3, 6, 4, 15, 13 }, /* CS=5, RST=3, BUSY=6, DIO1=4, GNSS TX/RX=13/15 */
        .rf_sw_i2c_port = CARDPUTER_ADV_I2C_PORT,
        .rf_sw_i2c_addr = 0x43, /* PI4IOE5V6408 Cap LoRa-1262 RF switch */
        .rf_sw_pin = 0,         /* P0 switches antenna path before TX PA */
    },
};

esp_err_t hal_board_init(void) {
    ESP_LOGW("pylotos", "Booting %s (%s)...", s_desc.board_name, PYLOTOS_VERSION);
    hal_spi_preinit_cs(CARDPUTER_ADV_SD_CS_GPIO);
    esp_err_t i2c_err = hal_i2c_bus_init(
        CARDPUTER_ADV_I2C_PORT, CARDPUTER_ADV_I2C_SDA_GPIO,
        CARDPUTER_ADV_I2C_SCL_GPIO, CARDPUTER_ADV_I2C_FREQ_HZ);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "CARDPUTER ADV", PYLOTOS_VERSION);
    s_desc.pmic = hal_power_bind(&s_pwr_cfg, NULL);
    (void)hal_input_init(&s_in_cfg);
    (void)hal_audio_init(&s_audio_cfg);

    static hal_wireless_board_cfg_t s_wcfg;
    s_wcfg.reserved_pin_mask =
        hal_gpio_bit(CARDPUTER_ADV_LCD_MOSI_GPIO) | hal_gpio_bit(CARDPUTER_ADV_LCD_SCLK_GPIO) |
        hal_gpio_bit(CARDPUTER_ADV_LCD_CS_GPIO) | hal_gpio_bit(CARDPUTER_ADV_LCD_DC_GPIO) |
        hal_gpio_bit(CARDPUTER_ADV_LCD_RST_GPIO) | hal_gpio_bit(CARDPUTER_ADV_LCD_BL_GPIO) |
        hal_gpio_bit(CARDPUTER_ADV_I2C_SDA_GPIO) | hal_gpio_bit(CARDPUTER_ADV_I2C_SCL_GPIO) |
        hal_gpio_bit(CARDPUTER_ADV_SD_CS_GPIO) | hal_gpio_bit(19) | hal_gpio_bit(20);
    s_wcfg.onboard_ir = &s_ir_cfg;
    s_wcfg.exp_ports = s_exp_ports;
    s_wcfg.exp_port_count = sizeof(s_exp_ports) / sizeof(s_exp_ports[0]);
    hal_wireless_register_board(&s_wcfg);

    ESP_LOGW("pylotos", "Early HAL init done (i2c=%d, disp=%s, bl_gpio=%d)",
             (int)i2c_err, s_desc.display ? s_desc.display->name : "NULL",
             (int)CARDPUTER_ADV_LCD_BL_GPIO);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_desc;
}
