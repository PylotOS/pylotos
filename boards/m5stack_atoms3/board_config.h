/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack AtomS3 (ESP32-S3FN8).
 *
 * Hardware summary:
 * - SoC: ESP32-S3FN8 (8 MiB Flash, no PSRAM, native USB-C).
 * - Display: 0.85" 128x128 **GC9107** IPS LCD (entire display is a push-button on GPIO 41).
 * - Sensors: **MPU6886** 6-axis IMU (`0x68`) on internal I2C (SDA=38, SCL=39).
 * - Peripherals: IR emitter (GPIO 4), Grove Port.A (SDA=2, SCL=1).
 */

#pragma once

#include "driver/gpio.h"

/* Display SPI Bus: GC9107 128x128 IPS LCD */
#define ATOMS3_LCD_MOSI_GPIO  GPIO_NUM_21
#define ATOMS3_LCD_SCK_GPIO   GPIO_NUM_17
#define ATOMS3_LCD_CS_GPIO    GPIO_NUM_15
#define ATOMS3_LCD_DC_GPIO    GPIO_NUM_33
#define ATOMS3_LCD_RST_GPIO   GPIO_NUM_34
#define ATOMS3_LCD_BL_GPIO    GPIO_NUM_16
#define ATOMS3_LCD_WIDTH      128
#define ATOMS3_LCD_HEIGHT     128

/* Internal I2C Bus (MPU6886 IMU) */
#define ATOMS3_I2C_PORT       0
#define ATOMS3_I2C_SDA_GPIO   GPIO_NUM_38
#define ATOMS3_I2C_SCL_GPIO   GPIO_NUM_39
#define ATOMS3_I2C_FREQ_HZ    400000
#define ATOMS3_I2C_ADDR_IMU   0x68

/* Screen Push-Button, Infrared TX, and Grove Port.A */
#define ATOMS3_BTN_GPIO       GPIO_NUM_41
#define ATOMS3_IR_TX_GPIO     GPIO_NUM_4
#define ATOMS3_GROVE_SDA_GPIO GPIO_NUM_2
#define ATOMS3_GROVE_SCL_GPIO GPIO_NUM_1
