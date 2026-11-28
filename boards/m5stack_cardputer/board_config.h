/**
 * @file board_config.h
 * @brief Pinout and peripheral map for the original M5Stack Cardputer (v1.0 / v1.1).
 *
 * Hardware summary:
 * - SoC: M5Stamp-S3 (ESP32-S3FN8, 8 MiB Flash, no PSRAM, native USB-C).
 * - Display: 1.14" 240x135 ST7789V2 IPS TFT on SPI2_HOST.
 * - Keyboard: 56-key matrix scanned via a **74HC138** 3-to-8 decoder (A0=G8, A1=G9,
 *   A2=G11) and 7 column sense GPIOs (G13, G15, G3, G4, G5, G6, G7).
 * - Audio: NS4168 I2S speaker amplifier + SPM1423 PDM microphone.
 * - Storage: microSD card on SPI3_HOST.
 */

#pragma once

#include "driver/gpio.h"

/* Display SPI Bus (SPI2_HOST): ST7789V2 240x135 */
#define CARDPUTER_LCD_HOST       1 /* SPI2_HOST */
#define CARDPUTER_LCD_MOSI_GPIO  GPIO_NUM_35
#define CARDPUTER_LCD_SCLK_GPIO  GPIO_NUM_36
#define CARDPUTER_LCD_CS_GPIO    GPIO_NUM_37
#define CARDPUTER_LCD_DC_GPIO    GPIO_NUM_34
#define CARDPUTER_LCD_RST_GPIO   GPIO_NUM_33
#define CARDPUTER_LCD_BL_GPIO    GPIO_NUM_38
#define CARDPUTER_LCD_WIDTH      240
#define CARDPUTER_LCD_HEIGHT     135

/* 74HC138 Keyboard Matrix Decoder (3 row-select outputs + 7 column inputs) */
#define CARDPUTER_KBD_A0_GPIO    GPIO_NUM_8
#define CARDPUTER_KBD_A1_GPIO    GPIO_NUM_9
#define CARDPUTER_KBD_A2_GPIO    GPIO_NUM_11
#define CARDPUTER_KBD_COL0_GPIO  GPIO_NUM_13
#define CARDPUTER_KBD_COL1_GPIO  GPIO_NUM_15
#define CARDPUTER_KBD_COL2_GPIO  GPIO_NUM_3
#define CARDPUTER_KBD_COL3_GPIO  GPIO_NUM_4
#define CARDPUTER_KBD_COL4_GPIO  GPIO_NUM_5
#define CARDPUTER_KBD_COL5_GPIO  GPIO_NUM_6
#define CARDPUTER_KBD_COL6_GPIO  GPIO_NUM_7

/* microSD Card SPI Bus (SPI3_HOST) */
#define CARDPUTER_SD_HOST        2 /* SPI3_HOST */
#define CARDPUTER_SD_CS_GPIO     GPIO_NUM_12
#define CARDPUTER_SD_MOSI_GPIO   GPIO_NUM_14
#define CARDPUTER_SD_SCLK_GPIO   GPIO_NUM_40
#define CARDPUTER_SD_MISO_GPIO   GPIO_NUM_39

/* Audio (NS4168 I2S Speaker + SPM1423 PDM Mic) */
#define CARDPUTER_I2S_BCLK_GPIO  GPIO_NUM_41
#define CARDPUTER_I2S_WS_GPIO    GPIO_NUM_43
#define CARDPUTER_I2S_DOUT_GPIO  GPIO_NUM_42
#define CARDPUTER_MIC_CLK_GPIO   GPIO_NUM_43
#define CARDPUTER_MIC_DATA_GPIO  GPIO_NUM_46

/* Grove Port.A I2C, Battery ADC, Infrared TX, User Button */
#define CARDPUTER_GROVE_SDA_GPIO GPIO_NUM_2
#define CARDPUTER_GROVE_SCL_GPIO GPIO_NUM_1
#define CARDPUTER_BAT_ADC_GPIO   GPIO_NUM_10
#define CARDPUTER_IR_TX_GPIO     GPIO_NUM_44
#define CARDPUTER_BTN_G0_GPIO    GPIO_NUM_0
