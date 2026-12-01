/**
 * @file board_init.c
 * @brief LilyGO T-Deck / T-Deck Plus C HAL wiring: GPIO10 peripheral power enable,
 *        shared SPI2 CS pre-init (LCD + microSD + LoRa), 320x240 ST7789V2 display,
 *        I2C QWERTY keyboard (`0x55`), GT911 touch (`0x5D`), 5-way trackball, and battery ADC.
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_power_cfg.h"
#include "hal_wireless.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "lilygo_t_deck",
    .board_name = "LilyGO T-Deck / Plus",
    .chip_name = "esp32s3",
    .hw_revision = "v1.0",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_TOUCH | HAL_CAP_KEYBOARD | HAL_CAP_SDCARD |
                    HAL_CAP_BATTERY | HAL_CAP_PSRAM | HAL_CAP_WIFI | HAL_CAP_BLE |
                    HAL_CAP_LORA | HAL_CAP_USB_OTG,
    .display_width = TDECK_LCD_WIDTH,
    .display_height = TDECK_LCD_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = TDECK_I2C_PORT,
    .grove_sda_gpio = TDECK_I2C_SDA_GPIO,
    .grove_scl_gpio = TDECK_I2C_SCL_GPIO,
    .sd_spi_host = TDECK_SPI_HOST,
    .sd_cs_gpio = TDECK_SD_CS_GPIO,
};

static const hal_power_cfg_t s_pwr_cfg = {
    .kind = HAL_PWR_GPIO_ADC,
    .i2c_port = -1,
    .power_hold_gpio = TDECK_POWER_ON_GPIO,
    .backlight_gpio = TDECK_LCD_BL_GPIO,
    .backlight_active_low = false,
    .bat_adc_gpio = TDECK_BAT_ADC_GPIO,
    .bat_divider_num = 2,
    .bat_divider_den = 1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_ST7789V2,
    .spi_host = TDECK_SPI_HOST,
    .sclk_gpio = TDECK_SPI_SCLK_GPIO,
    .mosi_gpio = TDECK_SPI_MOSI_GPIO,
    .miso_gpio = TDECK_SPI_MISO_GPIO,
    .cs_gpio = TDECK_LCD_CS_GPIO,
    .dc_gpio = TDECK_LCD_DC_GPIO,
    .rst_gpio = TDECK_LCD_RST_GPIO,
    .pclk_hz = 40000000,
    .width = TDECK_LCD_WIDTH,
    .height = TDECK_LCD_HEIGHT,
    .col_offset = 0,
    .row_offset = 0,
    .madctl = 0x68, /* Landscape 320x240 (MX | MV | BGR) */
    .invert_colors = true,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_TDECK_I2C,
    .i2c_port = TDECK_I2C_PORT,
    .kbd_i2c_addr = TDECK_KBD_I2C_ADDR,
    .kbd_irq_gpio = -1,
    .touch_kind = HAL_TOUCH_GT911,
    .touch_i2c_addr = TDECK_TOUCH_I2C_ADDR,
    .touch_irq_gpio = TDECK_TOUCH_INT_GPIO,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .trackball_enabled = true,
    .tb_up_gpio = TDECK_TB_UP_GPIO,
    .tb_down_gpio = TDECK_TB_DOWN_GPIO,
    .tb_left_gpio = TDECK_TB_LEFT_GPIO,
    .tb_right_gpio = TDECK_TB_RIGHT_GPIO,
    .btn_gpios = { TDECK_TB_CLICK_GPIO, -1, -1 },
    .single_btn_nav = false,
};

static const hal_rf_hw_cfg_t s_lora_cfg = {
    .driver_name = "sx1262",
    .spi_host = TDECK_SPI_HOST, /* Shares SPI2 mutex cleanly with LCD + microSD */
    .sck_gpio = TDECK_SPI_SCLK_GPIO,
    .mosi_gpio = TDECK_SPI_MOSI_GPIO,
    .miso_gpio = TDECK_SPI_MISO_GPIO,
    .cs_gpio = TDECK_LORA_CS_GPIO,
    .rst_gpio = 17,
    .busy_gpio = 13,
    .irq_gpio = 45,
    .rf_sw_i2c_port = -1,
    .dio2_rf_switch = true,
    .dio3_tcxo = true,
};

static const hal_gnss_hw_cfg_t s_gnss_cfg = {
    .uart_port = 1,
    .tx_gpio = 43,
    .rx_gpio = 44,
    .baudrate = 38400,
};

esp_err_t hal_board_init(void) {
    /* Power up T-Deck peripheral rail (Display, Keyboard, Touch, SD, LoRa) */
    gpio_reset_pin(TDECK_POWER_ON_GPIO);
    gpio_set_direction(TDECK_POWER_ON_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(TDECK_POWER_ON_GPIO, 1);

    /* Pull all shared SPI2 CS lines HIGH before SPI init to prevent bus contention */
    hal_spi_preinit_cs(TDECK_LCD_CS_GPIO);
    hal_spi_preinit_cs(TDECK_SD_CS_GPIO);
    hal_spi_preinit_cs(TDECK_LORA_CS_GPIO);
    vTaskDelay(pdMS_TO_TICKS(50));

    (void)hal_i2c_bus_init(TDECK_I2C_PORT, TDECK_I2C_SDA_GPIO, TDECK_I2C_SCL_GPIO, 400000);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "LILYGO T-DECK", PYLOTOS_VERSION);
    s_desc.pmic = hal_power_bind(&s_pwr_cfg, NULL);
    (void)hal_input_init(&s_in_cfg);

    static hal_wireless_board_cfg_t s_wcfg;
    s_wcfg.reserved_pin_mask =
        hal_gpio_bit(TDECK_POWER_ON_GPIO) | hal_gpio_bit(TDECK_LCD_CS_GPIO) |
        hal_gpio_bit(TDECK_LCD_DC_GPIO) | hal_gpio_bit(TDECK_LCD_BL_GPIO) |
        hal_gpio_bit(TDECK_SD_CS_GPIO) | hal_gpio_bit(19) | hal_gpio_bit(20);
    s_wcfg.onboard_rf = &s_lora_cfg;
    s_wcfg.onboard_gnss = &s_gnss_cfg;
    hal_wireless_register_board(&s_wcfg);
    return ESP_OK;
}

void pylotos_board_startup(void) {
    boardctrl_startup();
    (void)hal_board_init();
}

const hal_board_desc_t *hal_board_get_desc(void) {
    return &s_desc;
}
