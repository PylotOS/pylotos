/**
 * @file board_config.h
 * @brief Pinout and peripheral map for M5Stack Atom Lite (and Atom Matrix).
 *
 * Hardware summary:
 * - SoC: ESP32-PICO-D4 (4 MiB Flash, no PSRAM, ultra-compact 24x24 mm form factor).
 * - Headless design: single SK6812 RGB LED (or 5x5 matrix on Atom Matrix) on GPIO 27,
 *   button on GPIO 39, IR emitter on GPIO 12, Grove Port.A (SDA=26, SCL=32).
 */

#pragma once

#include "driver/gpio.h"

#define ATOM_LITE_BTN_GPIO       GPIO_NUM_39 /**< Active-low push button */
#define ATOM_LITE_RGB_LED_GPIO   GPIO_NUM_27 /**< SK6812 RGB LED (1x Lite / 25x Matrix) */
#define ATOM_LITE_IR_TX_GPIO     GPIO_NUM_12 /**< Infrared emitter LED */

/* External Grove Port.A I2C */
#define ATOM_LITE_GROVE_SDA_GPIO GPIO_NUM_26
#define ATOM_LITE_GROVE_SCL_GPIO GPIO_NUM_32
