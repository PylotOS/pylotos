/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack AtomS3R (ESP32-S3-PICO-1-N8R8).
 *
 * Hardware summary:
 * - SoC: ESP32-S3-PICO-1-N8R8 (8 MiB Flash, **8 MiB Octal-SPI PSRAM**, native USB-C).
 * - Display: 0.85" 128x128 GC9107 IPS LCD (pressable screen button on GPIO 41).
 * - Sensors: Upgraded **BMI270** 6-axis IMU (`0x68`) + **BMM150** 3-axis magnetometer
 *   (`0x10`) on internal I2C (SDA=45, SCL=0).
 * - Backlight: Controlled via I2C LED driver (`0x30`) on AtomS3R.
 */

#pragma once

#include "driver/gpio.h"

/* Display SPI Bus: GC9107 128x128 */
#define ATOMS3R_LCD_MOSI_GPIO  GPIO_NUM_21
#define ATOMS3R_LCD_SCK_GPIO   GPIO_NUM_15
#define ATOMS3R_LCD_CS_GPIO    GPIO_NUM_14
#define ATOMS3R_LCD_DC_GPIO    GPIO_NUM_42
#define ATOMS3R_LCD_RST_GPIO   GPIO_NUM_48
#define ATOMS3R_LCD_WIDTH      128
#define ATOMS3R_LCD_HEIGHT     128

/* Internal I2C Bus (BMI270 IMU + BMM150 Magnetometer + Backlight IC) */
#define ATOMS3R_I2C_PORT       0
#define ATOMS3R_I2C_SDA_GPIO   GPIO_NUM_45
#define ATOMS3R_I2C_SCL_GPIO   GPIO_NUM_0
#define ATOMS3R_I2C_FREQ_HZ    400000
#define ATOMS3R_I2C_ADDR_IMU   0x68
#define ATOMS3R_I2C_ADDR_MAG   0x10
#define ATOMS3R_I2C_ADDR_BL    0x30

/* Screen Push-Button, Infrared TX, and Grove Port.A */
#define ATOMS3R_BTN_GPIO       GPIO_NUM_41
#define ATOMS3R_IR_TX_GPIO     GPIO_NUM_47
#define ATOMS3R_GROVE_SDA_GPIO GPIO_NUM_2
#define ATOMS3R_GROVE_SCL_GPIO GPIO_NUM_1
