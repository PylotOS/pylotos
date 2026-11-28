/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack Core Basic (v2.6 / v2.7).
 *
 * Hardware summary:
 * - SoC: ESP32-D0WDQ6-V3 (16 MiB Flash, no PSRAM).
 * - Power: IP5306 battery charger IC on internal I2C (`0x75`).
 * - Display: 2.0" 320x240 **ILI9342C** SPI TFT (direct GPIO RST=33, BL=32).
 * - Storage: microSD card shares VSPI (SCK=18, MOSI=23, MISO=19) with the display!
 * - Input & Audio: 3 physical buttons (A=39, B=38, C=37), speaker DAC on GPIO 25.
 */

#pragma once

#include "driver/gpio.h"

/* Shared VSPI Bus: ILI9342C Display + microSD Card */
#define CORE_BASIC_SPI_SCK_GPIO   GPIO_NUM_18
#define CORE_BASIC_SPI_MOSI_GPIO  GPIO_NUM_23
#define CORE_BASIC_SPI_MISO_GPIO  GPIO_NUM_19

#define CORE_BASIC_LCD_CS_GPIO    GPIO_NUM_14
#define CORE_BASIC_LCD_DC_GPIO    GPIO_NUM_27
#define CORE_BASIC_LCD_RST_GPIO   GPIO_NUM_33
#define CORE_BASIC_LCD_BL_GPIO    GPIO_NUM_32
#define CORE_BASIC_LCD_WIDTH      320
#define CORE_BASIC_LCD_HEIGHT     240
#define CORE_BASIC_SD_CS_GPIO     GPIO_NUM_4

/* Internal I2C Bus (IP5306 PMIC + Grove Port.A) */
#define CORE_BASIC_I2C_PORT       0
#define CORE_BASIC_I2C_SDA_GPIO   GPIO_NUM_21
#define CORE_BASIC_I2C_SCL_GPIO   GPIO_NUM_22
#define CORE_BASIC_I2C_FREQ_HZ    400000
#define CORE_BASIC_I2C_ADDR_PMIC  0x75 /**< IP5306 charger IC */

/* Physical Buttons (active-low) & Speaker DAC */
#define CORE_BASIC_BTN_A_GPIO     GPIO_NUM_39
#define CORE_BASIC_BTN_B_GPIO     GPIO_NUM_38
#define CORE_BASIC_BTN_C_GPIO     GPIO_NUM_37
#define CORE_BASIC_SPEAKER_GPIO   GPIO_NUM_25
