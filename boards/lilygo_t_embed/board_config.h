/**
 * @file board_config.h
 * @brief Hardware pin definitions for LilyGO T-Embed (ESP32-S3, 320x170 ST7789V2, Encoder).
 */

#pragma once

#define TEMBED_POWER_ON_GPIO  (46) /* Must drive HIGH on boot to keep battery latched */

#define TEMBED_LCD_HOST       (1)  /* SPI2_HOST */
#define TEMBED_LCD_SCLK_GPIO  (12)
#define TEMBED_LCD_MOSI_GPIO  (11)
#define TEMBED_LCD_CS_GPIO    (10)
#define TEMBED_LCD_DC_GPIO    (13)
#define TEMBED_LCD_RST_GPIO   (9)
#define TEMBED_LCD_BL_GPIO    (15)
#define TEMBED_LCD_WIDTH      (320)
#define TEMBED_LCD_HEIGHT     (170)

#define TEMBED_SD_HOST        (2)  /* SPI3_HOST */
#define TEMBED_SD_CS_GPIO     (39)
#define TEMBED_SD_SCLK_GPIO   (40)
#define TEMBED_SD_MOSI_GPIO   (41)
#define TEMBED_SD_MISO_GPIO   (38)

#define TEMBED_ENC_A_GPIO     (2)
#define TEMBED_ENC_B_GPIO     (1)
#define TEMBED_ENC_BTN_GPIO   (0)

#define TEMBED_I2C0_SDA_GPIO  (18)
#define TEMBED_I2C0_SCL_GPIO  (8)
#define TEMBED_BAT_ADC_GPIO   (4)
