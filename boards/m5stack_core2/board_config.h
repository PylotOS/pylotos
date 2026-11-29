/**
 * @file board_config.h
 * @brief Pinout, bus topology, and I2C address map for M5Stack Core2 (v1.0 & v1.1).
 *
 * Hardware notes:
 * - Both v1.0 and v1.1 use the ESP32-D0WDQ6-V3 with 16 MiB QSPI Flash and 8 MiB PSRAM.
 * - Critical difference between revisions:
 *   - Core2 v1.0 (green power LED) uses the **AXP192** PMIC at I2C address `0x34`.
 *   - Core2 v1.1 (blue power LED) uses the **AXP2101** PMIC at I2C address `0x34`
 *     plus an **INA3221** triple-channel power monitor at `0x40` and a dedicated RTC cell.
 * - Both LCD (ILI9342C) and microSD share the **VSPI (SPI3_HOST)** bus, so all SPI
 *   transactions must use the shared bus mutex provided by `drivers/bus/hal_spi`.
 */

#pragma once

#include "driver/gpio.h"

/* --------------------------------------------------------------------------
 * Internal I2C Bus (I2C_NUM_0)
 * Shared by PMIC, capacitive touch, IMU, RTC, and INA3221 (v1.1 only).
 * -------------------------------------------------------------------------- */
#define CORE2_I2C_PORT        0
#define CORE2_I2C_SDA_GPIO    GPIO_NUM_21
#define CORE2_I2C_SCL_GPIO    GPIO_NUM_22
#define CORE2_I2C_FREQ_HZ     400000

#define CORE2_I2C_ADDR_PMIC   0x34 /**< AXP192 (v1.0) or AXP2101 (v1.1) PMIC */
#define CORE2_I2C_ADDR_TOUCH  0x38 /**< FocalTech FT6336U capacitive touch controller */
#define CORE2_I2C_ADDR_INA    0x40 /**< TI INA3221 current/voltage monitor (v1.1 only) */
#define CORE2_I2C_ADDR_RTC    0x51 /**< BM8563 real-time clock */
#define CORE2_I2C_ADDR_IMU    0x68 /**< MPU6886 (or BMI270 in later batches) 6-axis IMU */

/* --------------------------------------------------------------------------
 * Shared VSPI Bus (SPI3_HOST): ILI9342C IPS Display + microSD Card Slot
 * Note: Display power, backlight, and hardware reset are controlled via the
 * PMIC rather than direct ESP32 GPIOs.
 * -------------------------------------------------------------------------- */
#define CORE2_SPI_SCK_GPIO    GPIO_NUM_18
#define CORE2_SPI_MOSI_GPIO   GPIO_NUM_23
#define CORE2_SPI_MISO_GPIO   GPIO_NUM_38

#define CORE2_LCD_CS_GPIO     GPIO_NUM_5
#define CORE2_LCD_DC_GPIO     GPIO_NUM_15
#define CORE2_LCD_WIDTH       320
#define CORE2_LCD_HEIGHT      240

#define CORE2_SD_CS_GPIO      GPIO_NUM_4

/* External HY2.0-4P Grove Port.A (on-demand I2C1) */
#define CORE2_GROVE_PORT      1
#define CORE2_GROVE_SDA_GPIO  GPIO_NUM_32
#define CORE2_GROVE_SCL_GPIO  GPIO_NUM_33

/* --------------------------------------------------------------------------
 * Capacitive Touch Interrupt (Active-Low from FT6336U)
 * -------------------------------------------------------------------------- */
#define CORE2_TOUCH_INT_GPIO  GPIO_NUM_39

/* --------------------------------------------------------------------------
 * Audio Subsystem (NS4168 I2S Speaker Amplifier + SPM1423 PDM Microphone)
 * -------------------------------------------------------------------------- */
#define CORE2_I2S_BCLK_GPIO   GPIO_NUM_12
#define CORE2_I2S_LRCK_GPIO   GPIO_NUM_0
#define CORE2_I2S_DOUT_GPIO   GPIO_NUM_2
#define CORE2_MIC_DATA_GPIO   GPIO_NUM_34
