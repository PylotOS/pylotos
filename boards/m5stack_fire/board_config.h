/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack Fire (v2.6 / v2.7).
 *
 * Hardware summary:
 * - SoC: ESP32-D0WDQ6-V3 (16 MiB Flash, **8 MiB PSRAM**).
 * - Adds MPU6886 6-axis IMU (`0x68`), 10x SK6812 RGB LED bars (GPIO 15), and analog mic
 *   (GPIO 34) on top of the Core Basic pinout.
 */

#pragma once

#include "driver/gpio.h"

/* Shared VSPI Bus: ILI9342C Display + microSD Card */
#define FIRE_SPI_SCK_GPIO   GPIO_NUM_18
#define FIRE_SPI_MOSI_GPIO  GPIO_NUM_23
#define FIRE_SPI_MISO_GPIO  GPIO_NUM_19

#define FIRE_LCD_CS_GPIO    GPIO_NUM_14
#define FIRE_LCD_DC_GPIO    GPIO_NUM_27
#define FIRE_LCD_RST_GPIO   GPIO_NUM_33
#define FIRE_LCD_BL_GPIO    GPIO_NUM_32
#define FIRE_LCD_WIDTH      320
#define FIRE_LCD_HEIGHT     240
#define FIRE_SD_CS_GPIO     GPIO_NUM_4

/* Internal I2C Bus (IP5306 PMIC + MPU6886 IMU) */
#define FIRE_I2C_PORT       0
#define FIRE_I2C_SDA_GPIO   GPIO_NUM_21
#define FIRE_I2C_SCL_GPIO   GPIO_NUM_22
#define FIRE_I2C_FREQ_HZ    400000
#define FIRE_I2C_ADDR_PMIC  0x75 /**< IP5306 charger IC */
#define FIRE_I2C_ADDR_IMU   0x68 /**< MPU6886 6-axis IMU */

/* Physical Buttons, RGB LED Bars, Speaker DAC, and Analog Mic */
#define FIRE_BTN_A_GPIO     GPIO_NUM_39
#define FIRE_BTN_B_GPIO     GPIO_NUM_38
#define FIRE_BTN_C_GPIO     GPIO_NUM_37
#define FIRE_RGB_LED_GPIO   GPIO_NUM_15 /**< 10x SK6812 side LED bars */
#define FIRE_SPEAKER_GPIO   GPIO_NUM_25
#define FIRE_MIC_ADC_GPIO   GPIO_NUM_34
