/**
 * @file board_config.h
 * @brief Hardware pin definitions for Generic ESP32-C3 0.42" OLED (72x40 SSD1306, col_offset=28).
 */

#pragma once

#define C3_OLED042_I2C_PORT   (0)
#define C3_OLED042_SDA_GPIO   (5)
#define C3_OLED042_SCL_GPIO   (6)
#define C3_OLED042_I2C_ADDR   (0x3C)
#define C3_OLED042_WIDTH      (72)
#define C3_OLED042_HEIGHT     (40)
#define C3_OLED042_COL_OFFSET (28)

#define C3_OLED042_LED_GPIO   (8)
#define C3_OLED042_BTN_GPIO   (9)
