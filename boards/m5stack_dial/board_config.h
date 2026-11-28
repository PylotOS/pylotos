/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack Dial (ESP32-S3FN8).
 *
 * Hardware summary:
 * - SoC: M5Stamp-S3 (ESP32-S3FN8, 8 MiB Flash, no PSRAM, native USB-C).
 * - Display & Touch: 1.28" 240x240 circular **GC9A01** TFT + **FT3267** capacitive touch.
 * - Input: Quadrature rotary encoder (GPIO 40 / 41) + pressable screen bezel (GPIO 42).
 * - Power: Discrete power-hold latch on GPIO 46 (must be held HIGH on battery!).
 * - Peripherals: BM8563 RTC (`0x51`), WS1850S RFID reader (`0x28`), passive buzzer (GPIO 3).
 */

#pragma once

#include "driver/gpio.h"

/* Power Hold Pin (keep HIGH when running on external/battery wake) */
#define DIAL_POWER_HOLD_GPIO  GPIO_NUM_46

/* Circular Display SPI Bus: GC9A01 240x240 */
#define DIAL_LCD_MOSI_GPIO    GPIO_NUM_5
#define DIAL_LCD_SCK_GPIO     GPIO_NUM_6
#define DIAL_LCD_CS_GPIO      GPIO_NUM_7
#define DIAL_LCD_DC_GPIO      GPIO_NUM_4
#define DIAL_LCD_RST_GPIO     GPIO_NUM_8
#define DIAL_LCD_BL_GPIO      GPIO_NUM_9
#define DIAL_LCD_WIDTH        240
#define DIAL_LCD_HEIGHT       240

/* Internal I2C Bus (FT3267 Touch, BM8563 RTC, WS1850S RFID) */
#define DIAL_I2C_PORT         0
#define DIAL_I2C_SDA_GPIO     GPIO_NUM_11
#define DIAL_I2C_SCL_GPIO     GPIO_NUM_12
#define DIAL_I2C_FREQ_HZ      400000
#define DIAL_I2C_ADDR_TOUCH   0x38
#define DIAL_I2C_ADDR_RTC     0x51
#define DIAL_I2C_ADDR_RFID    0x28
#define DIAL_TOUCH_INT_GPIO   GPIO_NUM_14

/* Rotary Encoder, Bezel Button, and Buzzer */
#define DIAL_ENC_A_GPIO       GPIO_NUM_40
#define DIAL_ENC_B_GPIO       GPIO_NUM_41
#define DIAL_BTN_GPIO         GPIO_NUM_42
#define DIAL_BUZZER_GPIO      GPIO_NUM_3
