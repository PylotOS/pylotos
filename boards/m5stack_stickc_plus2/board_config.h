/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack StickC Plus2.
 *
 * Hardware summary:
 * - SoC: ESP32-PICO-V3-02 (8 MiB Flash, 2 MiB Quad PSRAM).
 * - Power: Unlike the older StickC Plus (AXP192), Plus2 uses a discrete **GPIO 4
 *   power-hold** circuit (must be driven HIGH early in boot when running on battery!)
 *   and an ADC battery divider on GPIO 38.
 * - Display: 1.14" 135x240 **ST7789V2** SPI TFT (backlight on GPIO 27).
 * - Peripherals: MPU6886 IMU (`0x68`), BM8563 RTC (`0x51`), passive buzzer (GPIO 2),
 *   IR LED (GPIO 19), 3 physical buttons (A=37, B=39, C/PWR=35).
 */

#pragma once

#include "driver/gpio.h"

/* Power Hold & Battery ADC (GPIO 4 MUST stay HIGH to remain powered on battery) */
#define STICKC_P2_POWER_HOLD_GPIO GPIO_NUM_4
#define STICKC_P2_BAT_ADC_GPIO    GPIO_NUM_38

/* Display SPI Bus: ST7789V2 135x240 */
#define STICKC_P2_LCD_SCK_GPIO    GPIO_NUM_13
#define STICKC_P2_LCD_MOSI_GPIO   GPIO_NUM_15
#define STICKC_P2_LCD_CS_GPIO     GPIO_NUM_5
#define STICKC_P2_LCD_DC_GPIO     GPIO_NUM_14
#define STICKC_P2_LCD_RST_GPIO    GPIO_NUM_12
#define STICKC_P2_LCD_BL_GPIO     GPIO_NUM_27
#define STICKC_P2_LCD_WIDTH       135
#define STICKC_P2_LCD_HEIGHT      240

/* Internal I2C Bus (MPU6886 IMU + BM8563 RTC) */
#define STICKC_P2_I2C_PORT        0
#define STICKC_P2_I2C_SDA_GPIO    GPIO_NUM_21
#define STICKC_P2_I2C_SCL_GPIO    GPIO_NUM_22
#define STICKC_P2_I2C_FREQ_HZ     400000
#define STICKC_P2_I2C_ADDR_RTC    0x51
#define STICKC_P2_I2C_ADDR_IMU    0x68

/* Physical Buttons (active-low) */
#define STICKC_P2_BTN_A_GPIO      GPIO_NUM_37
#define STICKC_P2_BTN_B_GPIO      GPIO_NUM_39
#define STICKC_P2_BTN_C_GPIO      GPIO_NUM_35

/* Buzzer, IR LED, and PDM Microphone */
#define STICKC_P2_BUZZER_GPIO     GPIO_NUM_2
#define STICKC_P2_IR_TX_GPIO      GPIO_NUM_19
#define STICKC_P2_MIC_CLK_GPIO    GPIO_NUM_0
#define STICKC_P2_MIC_DATA_GPIO   GPIO_NUM_34
