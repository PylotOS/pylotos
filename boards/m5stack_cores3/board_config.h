/**
 * @file board_config.h
 * @brief Pinout, bus topology, and I2C address map for M5Stack CoreS3 / CoreS3 SE.
 *
 * Hardware summary:
 * - SoC: ESP32-S3 (16 MiB Flash, 8 MiB Quad-SPI PSRAM, native USB-C).
 * - PMIC & Expander: **AXP2101** (`0x34`) paired with **AW9523B** (`0x58`) I2C GPIO
 *   expander (handles LCD/touch reset and peripheral power switches).
 * - Display & Touch: 2.0" 320x240 **ILI9342C** IPS LCD + **FT6336U** (`0x38`) touch.
 * - Shared SPI Bus: Display (CS=G3) and microSD (CS=G4) share SPI2_HOST (SCK=36,
 *   MOSI=37, MISO/DC=35) — requires the PylotOS shared SPI bus mutex!
 * - Sensors: BMI270 IMU (`0x69`), BMM150 magnetometer (`0x10`), BM8563 RTC (`0x51`).
 * - Audio: AW88298 speaker amp (`0x36`) + ES7210 dual-mic codec (`0x40`).
 */

#pragma once

#include "driver/gpio.h"

/* Internal I2C Bus (I2C_NUM_0) */
#define CORES3_I2C_PORT        0
#define CORES3_I2C_SDA_GPIO    GPIO_NUM_12
#define CORES3_I2C_SCL_GPIO    GPIO_NUM_11
#define CORES3_I2C_FREQ_HZ     400000

#define CORES3_I2C_ADDR_PMIC   0x34 /**< AXP2101 PMIC */
#define CORES3_I2C_ADDR_IOEXP  0x58 /**< AW9523B 16-bit I/O expander */
#define CORES3_I2C_ADDR_TOUCH  0x38 /**< FT6336U capacitive touch */
#define CORES3_I2C_ADDR_RTC    0x51 /**< BM8563 real-time clock */
#define CORES3_I2C_ADDR_IMU    0x69 /**< BMI270 6-axis IMU */
#define CORES3_I2C_ADDR_MAG    0x10 /**< BMM150 3-axis magnetometer */
#define CORES3_I2C_ADDR_SPK    0x36 /**< AW88298 I2S speaker amp */
#define CORES3_I2C_ADDR_MIC    0x40 /**< ES7210 mic ADC codec */

/* Shared SPI Bus (Display ILI9342C + microSD Card) */
#define CORES3_SPI_SCK_GPIO    GPIO_NUM_36
#define CORES3_SPI_MOSI_GPIO   GPIO_NUM_37
#define CORES3_SPI_MISO_GPIO   GPIO_NUM_35
#define CORES3_LCD_CS_GPIO     GPIO_NUM_3
#define CORES3_LCD_DC_GPIO     GPIO_NUM_35
#define CORES3_LCD_WIDTH       320
#define CORES3_LCD_HEIGHT      240
#define CORES3_SD_CS_GPIO      GPIO_NUM_4

/* Touch IRQ */
#define CORES3_TOUCH_INT_GPIO  GPIO_NUM_21

/* Audio I2S */
#define CORES3_I2S_MCLK_GPIO   GPIO_NUM_0
#define CORES3_I2S_BCLK_GPIO   GPIO_NUM_34
#define CORES3_I2S_WS_GPIO     GPIO_NUM_33
#define CORES3_I2S_DOUT_GPIO   GPIO_NUM_13
#define CORES3_I2S_DIN_GPIO    GPIO_NUM_14

/* External Grove Port.A */
#define CORES3_GROVE_SDA_GPIO  GPIO_NUM_2
#define CORES3_GROVE_SCL_GPIO  GPIO_NUM_1
