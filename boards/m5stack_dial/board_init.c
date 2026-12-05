/**
 * @file board_init.c
 * @brief M5Stack Dial C HAL wiring: GPIO46 power-hold latch, `GC9A01` 240x240 circular LCD,
 *        `FT3267` touch, quadrature rotary encoder, bezel button, and PWM buzzer.
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "hal_audio.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"
#include "hal_wireless.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_dial_desc = {
    .board_id = "m5stack_dial",
    .board_name = "M5Stack Dial",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_RTC | HAL_CAP_AUDIO |
                    HAL_CAP_WIFI | HAL_CAP_BLE | HAL_CAP_NFC | HAL_CAP_USB_OTG,
    .display_width = DIAL_LCD_WIDTH,
    .display_height = DIAL_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = 1,
    .grove_sda_gpio = GPIO_NUM_13,
    .grove_scl_gpio = GPIO_NUM_15,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = DIAL_POWER_HOLD_GPIO,
    .backlight_gpio = DIAL_LCD_BL_GPIO,
    .bat_adc_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_GC9A01,
    .spi_host = 1, /* SPI2_HOST */
    .sclk_gpio = DIAL_LCD_SCK_GPIO,
    .mosi_gpio = DIAL_LCD_MOSI_GPIO,
    .miso_gpio = -1,
    .cs_gpio = DIAL_LCD_CS_GPIO,
    .dc_gpio = DIAL_LCD_DC_GPIO,
    .rst_gpio = DIAL_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = DIAL_LCD_WIDTH,
    .height = DIAL_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 0,
    .madctl = 0x08, /* BGR */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = DIAL_I2C_PORT,
    .touch_i2c_addr = DIAL_I2C_ADDR_TOUCH,
    .touch_irq_gpio = DIAL_TOUCH_INT_GPIO,
    .enc_a_gpio = DIAL_ENC_A_GPIO,
    .enc_b_gpio = DIAL_ENC_B_GPIO,
    .btn_gpios = { DIAL_BTN_GPIO, -1, -1 },
};

static const hal_audio_cfg_t s_audio_cfg = {
    .kind = HAL_AUDIO_PWM_BUZZER,
    .i2c_port = -1,
    .i2s_bclk_gpio = -1,
    .i2s_ws_gpio = -1,
    .i2s_dout_gpio = -1,
    .buzzer_gpio = DIAL_BUZZER_GPIO,
    .i2s_din_gpio = -1,
    .i2s_mclk_gpio = -1,
};

static const hal_nfc_hw_cfg_t s_nfc_cfg = {
    .driver_name = "ws1850s",
    .use_spi = false,
    .bus_port = DIAL_I2C_PORT,
    .i2c_addr = DIAL_I2C_ADDR_RFID,
    .cs_gpio = -1,
    .rst_gpio = -1,
    .irq_gpio = -1,
};

static const hal_exp_port_t s_exp_ports[] = {
    {
        .name = "port_a",
        .modes = "i2c,uart,gpio",
        .i2c_port = 1,
        .spi_host = -1,
        .uart_port = 1,
        .pins = { 13, 15, -1, -1, -1, -1 },
        .rf_sw_i2c_port = -1,
    },
    {
        .name = "port_b",
        .modes = "gpio,rmt,uart",
        .i2c_port = -1,
        .spi_host = -1,
        .uart_port = 2,
        .pins = { 1, 2, -1, -1, -1, -1 },
        .rf_sw_i2c_port = -1,
    },
};

esp_err_t hal_board_init(void) {
    /* Latch power-hold pin HIGH immediately so the Dial stays powered after wake-on-button. */
    gpio_reset_pin(DIAL_POWER_HOLD_GPIO);
    gpio_set_direction(DIAL_POWER_HOLD_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(DIAL_POWER_HOLD_GPIO, 1);

    (void)hal_i2c_bus_init(DIAL_I2C_PORT, DIAL_I2C_SDA_GPIO, DIAL_I2C_SCL_GPIO, DIAL_I2C_FREQ_HZ);
    s_dial_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_dial_desc.display, "M5STACK DIAL", PYLOTOS_VERSION);
    s_dial_desc.pmic = hal_power_bind(&s_pwr_cfg, NULL);
    (void)hal_input_init(&s_in_cfg);
    (void)hal_audio_init(&s_audio_cfg);

    static hal_wireless_board_cfg_t s_wcfg;
    s_wcfg.reserved_pin_mask =
        hal_gpio_bit(DIAL_POWER_HOLD_GPIO) | hal_gpio_bit(DIAL_LCD_CS_GPIO) |
        hal_gpio_bit(DIAL_LCD_DC_GPIO) | hal_gpio_bit(DIAL_LCD_SCK_GPIO) |
        hal_gpio_bit(DIAL_LCD_MOSI_GPIO) | hal_gpio_bit(19) | hal_gpio_bit(20);
    s_wcfg.onboard_nfc = &s_nfc_cfg;
    s_wcfg.exp_ports = s_exp_ports;
    s_wcfg.exp_port_count = sizeof(s_exp_ports) / sizeof(s_exp_ports[0]);
    hal_wireless_register_board(&s_wcfg);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_dial_desc;
}
