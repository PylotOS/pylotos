/**
 * @file board_config.h
 * @brief Hardware pin definitions for Adafruit Feather ESP32-S3 TFT (240x135 ST7789V2).
 */

#pragma once

#define FEATHER_TFT_PWR_GPIO    (21) /* Must be driven HIGH to power TFT + STEMMA QT I2C */
#define FEATHER_TFT_HOST        (1)  /* SPI2_HOST */
#define FEATHER_TFT_SCLK_GPIO   (36)
#define FEATHER_TFT_MOSI_GPIO   (35)
#define FEATHER_TFT_MISO_GPIO   (37)
#define FEATHER_TFT_CS_GPIO     (7)
#define FEATHER_TFT_DC_GPIO     (39)
#define FEATHER_TFT_RST_GPIO    (40)
#define FEATHER_TFT_BL_GPIO     (45)
#define FEATHER_TFT_WIDTH       (240)
#define FEATHER_TFT_HEIGHT      (135)

#define FEATHER_I2C0_SDA_GPIO   (42)
#define FEATHER_I2C0_SCL_GPIO   (41)
#define FEATHER_BOOT_BTN_GPIO   (0)
