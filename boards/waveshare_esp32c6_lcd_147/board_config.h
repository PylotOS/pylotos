/**
 * @file board_config.h
 * @brief Hardware pin definitions for Waveshare ESP32-C6-LCD-1.47 (ST7789V2 320x172, microSD).
 */

#pragma once

#define WS_C6_LCD_HOST       (1) /* SPI2_HOST */
#define WS_C6_LCD_SCLK_GPIO  (7)
#define WS_C6_LCD_MOSI_GPIO  (6)
#define WS_C6_LCD_MISO_GPIO  (5) /* Shared with microSD */
#define WS_C6_LCD_CS_GPIO    (14)
#define WS_C6_LCD_DC_GPIO    (15)
#define WS_C6_LCD_RST_GPIO   (21)
#define WS_C6_LCD_BL_GPIO    (22)
#define WS_C6_LCD_WIDTH      (320)
#define WS_C6_LCD_HEIGHT     (172)

#define WS_C6_SD_HOST        (1) /* Shared SPI2_HOST */
#define WS_C6_SD_CS_GPIO     (4)

#define WS_C6_RGB_LED_GPIO   (8)
#define WS_C6_BOOT_BTN_GPIO  (9)
#define WS_C6_I2C0_SDA_GPIO  (2)
#define WS_C6_I2C0_SCL_GPIO  (3)
