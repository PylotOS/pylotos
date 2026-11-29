/**
 * @file board_config.h
 * @brief Pinout, bus topology, and I2C address map for M5Stack Cardputer ADV.
 *
 * Hardware summary:
 * - SoC: M5Stamp-S3A module (ESP32-S3FN8, 8 MiB QSPI Flash, no PSRAM, native USB-C).
 * - Display: 1.14" 240x135 ST7789V2 IPS TFT on SPI2_HOST.
 * - Keyboard: Dedicated I2C **TCA8418** matrix controller (replaces the 74HC138
 *   decoder used in the original Cardputer, freeing multiple GPIOs).
 * - IMU: Onboard **BMI270** 6-axis IMU on the shared internal I2C0 bus.
 * - Audio: **ES8311** I2S audio codec + NS4150B amplifier + 3.5 mm audio jack + MEMS mic.
 * - Storage: Dedicated microSD slot on SPI3_HOST (separate from display SPI2_HOST!).
 */

#pragma once

#include "driver/gpio.h"

/* --------------------------------------------------------------------------
 * Display SPI Bus (SPI2_HOST): ST7789V2 240x135 IPS TFT
 * -------------------------------------------------------------------------- */
#define CARDPUTER_ADV_LCD_HOST       1 /* SPI2_HOST */
#define CARDPUTER_ADV_LCD_MOSI_GPIO  GPIO_NUM_35
#define CARDPUTER_ADV_LCD_SCLK_GPIO  GPIO_NUM_36
#define CARDPUTER_ADV_LCD_CS_GPIO    GPIO_NUM_37
#define CARDPUTER_ADV_LCD_DC_GPIO    GPIO_NUM_34
#define CARDPUTER_ADV_LCD_RST_GPIO   GPIO_NUM_33
#define CARDPUTER_ADV_LCD_BL_GPIO    GPIO_NUM_38
#define CARDPUTER_ADV_LCD_WIDTH      240
#define CARDPUTER_ADV_LCD_HEIGHT     135

/* --------------------------------------------------------------------------
 * Shared Internal I2C Bus (I2C_NUM_0)
 * Connects TCA8418 keyboard, BMI270 IMU, ES8311 audio codec, and Grove Port.A.
 * -------------------------------------------------------------------------- */
#define CARDPUTER_ADV_I2C_PORT       0
#define CARDPUTER_ADV_I2C_SDA_GPIO   GPIO_NUM_8
#define CARDPUTER_ADV_I2C_SCL_GPIO   GPIO_NUM_9
#define CARDPUTER_ADV_I2C_FREQ_HZ    400000

#define CARDPUTER_ADV_I2C_ADDR_KBD   0x34 /**< TCA8418 I2C keyboard controller */
#define CARDPUTER_ADV_I2C_ADDR_AUDIO 0x18 /**< ES8311 I2S audio codec */
#define CARDPUTER_ADV_I2C_ADDR_IMU   0x68 /**< BMI270 6-axis IMU (alt 0x69) */

#define CARDPUTER_ADV_KBD_INT_GPIO   GPIO_NUM_11 /**< TCA8418 active-low IRQ */

/* --------------------------------------------------------------------------
 * microSD Card SPI Bus (SPI3_HOST — independent of display SPI2_HOST)
 * -------------------------------------------------------------------------- */
#define CARDPUTER_ADV_SD_HOST        2 /* SPI3_HOST */
#define CARDPUTER_ADV_SD_CS_GPIO     GPIO_NUM_12
#define CARDPUTER_ADV_SD_MOSI_GPIO   GPIO_NUM_14
#define CARDPUTER_ADV_SD_SCLK_GPIO   GPIO_NUM_40
#define CARDPUTER_ADV_SD_MISO_GPIO   GPIO_NUM_39

/* --------------------------------------------------------------------------
 * Audio I2S Interface (ES8311 Codec + Microphone)
 * -------------------------------------------------------------------------- */
#define CARDPUTER_ADV_I2S_BCLK_GPIO  GPIO_NUM_41
#define CARDPUTER_ADV_I2S_WS_GPIO    GPIO_NUM_43
#define CARDPUTER_ADV_I2S_DOUT_GPIO  GPIO_NUM_42
#define CARDPUTER_ADV_I2S_DIN_GPIO   GPIO_NUM_46

/* --------------------------------------------------------------------------
 * External HY2.0-4P Grove Port.A (on-demand I2C1 / GPIO / UART)
 * -------------------------------------------------------------------------- */
#define CARDPUTER_ADV_GROVE_PORT     1
#define CARDPUTER_ADV_GROVE_SDA_GPIO GPIO_NUM_2
#define CARDPUTER_ADV_GROVE_SCL_GPIO GPIO_NUM_1

/* --------------------------------------------------------------------------
 * Battery Voltage Sense, Infrared TX, and User Button
 * -------------------------------------------------------------------------- */
#define CARDPUTER_ADV_BAT_ADC_GPIO   GPIO_NUM_10 /**< Voltage divider -> ADC1_CH9 */
#define CARDPUTER_ADV_IR_TX_GPIO     GPIO_NUM_44 /**< Infrared emitter LED */
#define CARDPUTER_ADV_BTN_G0_GPIO    GPIO_NUM_0  /**< Boot / user button (active-low) */
