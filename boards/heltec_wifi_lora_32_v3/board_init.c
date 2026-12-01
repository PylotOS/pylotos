/**
 * @file board_init.c
 * @brief Heltec WiFi LoRa 32 V3 C HAL wiring: active-LOW Vext OLED power (`GPIO36=0`),
 *        128x64 SSD1306 I2C OLED (`0x3C`), SX1262 LoRa CS guard (`GPIO8`), and PRG button.
 */

#include "board_config.h"
#include "driver/gpio.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "hal_input.h"
#include "hal_panel_cfg.h"
#include "hal_wireless.h"

extern void boardctrl_startup(void);

static hal_board_desc_t s_desc = {
    .board_id = "heltec_wifi_lora_32_v3",
    .board_name = "Heltec WiFi LoRa 32 V3",
    .chip_name = "esp32s3",
    .hw_revision = "v3",
    .capabilities = HAL_CAP_DISPLAY | HAL_CAP_WIFI | HAL_CAP_BLE | HAL_CAP_LORA | HAL_CAP_USB_OTG,
    .display_width = HELTEC_V3_OLED_WIDTH,
    .display_height = HELTEC_V3_OLED_HEIGHT,
    .pmic = NULL,
    .display = NULL,
    .grove_i2c_port = HELTEC_V3_OLED_I2C_PORT,
    .grove_sda_gpio = HELTEC_V3_OLED_SDA_GPIO,
    .grove_scl_gpio = HELTEC_V3_OLED_SCL_GPIO,
    .sd_spi_host = 0,
    .sd_cs_gpio = -1,
};

static const hal_panel_cfg_t s_panel_cfg = {
    .kind = HAL_PANEL_SSD1306_I2C,
    .rst_gpio = HELTEC_V3_OLED_RST_GPIO,
    .width = HELTEC_V3_OLED_WIDTH,
    .height = HELTEC_V3_OLED_HEIGHT,
    .col_offset = 0,
    .row_offset = 0,
    .i2c_port = HELTEC_V3_OLED_I2C_PORT,
    .i2c_addr = HELTEC_V3_OLED_I2C_ADDR,
};

static const hal_input_cfg_t s_in_cfg = {
    .kbd_kind = HAL_KBD_NONE,
    .i2c_port = -1,
    .enc_a_gpio = -1,
    .enc_b_gpio = -1,
    .btn_gpios = { HELTEC_V3_PRG_BTN_GPIO, -1, -1 },
    .single_btn_nav = true,
};

static const hal_rf_hw_cfg_t s_lora_cfg = {
    .driver_name = "sx1262",
    .spi_host = 1, /* SPI2_HOST */
    .sck_gpio = 9,
    .mosi_gpio = 10,
    .miso_gpio = 11,
    .cs_gpio = HELTEC_V3_LORA_CS_GPIO,
    .rst_gpio = 12,
    .busy_gpio = 13,
    .irq_gpio = 14,
    .rf_sw_i2c_port = -1,
    .dio2_rf_switch = true,
    .dio3_tcxo = true,
};

esp_err_t hal_board_init(void) {
    /* Power up Vext rail (active-LOW on Heltec V3) so the 0.96" OLED turns on */
    gpio_reset_pin(HELTEC_V3_VEXT_GPIO);
    gpio_set_direction(HELTEC_V3_VEXT_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(HELTEC_V3_VEXT_GPIO, 0);
    vTaskDelay(pdMS_TO_TICKS(30));

    /* Keep SX1262 LoRa chip select cleanly HIGH when unused */
    hal_spi_preinit_cs(HELTEC_V3_LORA_CS_GPIO);

    (void)hal_i2c_bus_init(HELTEC_V3_OLED_I2C_PORT, HELTEC_V3_OLED_SDA_GPIO,
                           HELTEC_V3_OLED_SCL_GPIO, 400000);
    s_desc.display = hal_panel_bind(&s_panel_cfg);
    hal_boot_splash_render(s_desc.display, "HELTEC V3", PYLOTOS_VERSION);
    (void)hal_input_init(&s_in_cfg);

    static hal_wireless_board_cfg_t s_wcfg;
    s_wcfg.reserved_pin_mask =
        hal_gpio_bit(HELTEC_V3_VEXT_GPIO) | hal_gpio_bit(HELTEC_V3_OLED_SDA_GPIO) |
        hal_gpio_bit(HELTEC_V3_OLED_SCL_GPIO) | hal_gpio_bit(HELTEC_V3_OLED_RST_GPIO) |
        hal_gpio_bit(19) | hal_gpio_bit(20);
    s_wcfg.onboard_rf = &s_lora_cfg;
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
