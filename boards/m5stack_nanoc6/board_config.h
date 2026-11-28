/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack NanoC6 (RISC-V ESP32-C6FH4).
 *
 * Hardware summary:
 * - SoC: ESP32-C6FH4 (RISC-V single-core 160 MHz, 4 MiB Flash, Wi-Fi 6 + BLE 5 + IEEE 802.15.4).
 * - Headless stick form factor (no onboard display).
 * - Peripherals: User/Boot button (GPIO 9), IR TX LED (GPIO 3), Blue status LED (GPIO 7),
 *   WS2812 RGB LED (GPIO 20, power enable GPIO 19), Grove Port.A (SDA=2, SCL=1).
 */

#pragma once

#include "driver/gpio.h"

#define NANOC6_BTN_GPIO       GPIO_NUM_9  /**< Active-low user / boot button */
#define NANOC6_IR_TX_GPIO     GPIO_NUM_3  /**< Infrared emitter LED */
#define NANOC6_LED_BLUE_GPIO  GPIO_NUM_7  /**< Status blue LED */
#define NANOC6_RGB_PWR_GPIO   GPIO_NUM_19 /**< Power switch for WS2812 RGB LED */
#define NANOC6_RGB_DATA_GPIO  GPIO_NUM_20 /**< WS2812 RGB LED data pin */

/* External Grove Port.A I2C */
#define NANOC6_GROVE_SDA_GPIO GPIO_NUM_2
#define NANOC6_GROVE_SCL_GPIO GPIO_NUM_1
