/**
 * @file board_config.h
 * @brief Hardware pin definitions for Waveshare ESP32-S3-Touch-LCD-2 (320x240 ST7789 + CST816D).
 */

#pragma once

#define WS_TLCD2_LCD_HOST       (1) /* SPI2_HOST */
#define WS_TLCD2_LCD_SCLK_GPIO  (39)
#define WS_TLCD2_LCD_MOSI_GPIO  (38)
#define WS_TLCD2_LCD_MISO_GPIO  (40)
#define WS_TLCD2_LCD_CS_GPIO    (45)
#define WS_TLCD2_LCD_DC_GPIO    (42)
#define WS_TLCD2_LCD_RST_GPIO   (-1)
#define WS_TLCD2_LCD_BL_GPIO    (1)
#define WS_TLCD2_LCD_WIDTH      (320)
#define WS_TLCD2_LCD_HEIGHT     (240)

#define WS_TLCD2_SD_HOST        (1) /* Shared SPI2_HOST */
#define WS_TLCD2_SD_CS_GPIO     (41)

#define WS_TLCD2_I2C_PORT       (0)
#define WS_TLCD2_I2C_SDA_GPIO   (48)
#define WS_TLCD2_I2C_SCL_GPIO   (47)
#define WS_TLCD2_TOUCH_ADDR     (0x15) /* CST816D */
#define WS_TLCD2_BAT_ADC_GPIO   (5)
#define WS_TLCD2_BOOT_BTN_GPIO  (0)
