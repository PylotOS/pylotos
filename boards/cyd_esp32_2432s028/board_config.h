/**
 * @file board_config.h
 * @brief Hardware pin definitions for Sunton CYD 2.8" ("Cheap Yellow Display", ESP32-2432S028R).
 */

#pragma once

#define CYD_LCD_HOST         (1)  /* SPI2_HOST (HSPI) */
#define CYD_LCD_SCLK_GPIO    (14)
#define CYD_LCD_MOSI_GPIO    (13)
#define CYD_LCD_MISO_GPIO    (12)
#define CYD_LCD_CS_GPIO      (15)
#define CYD_LCD_DC_GPIO      (2)
#define CYD_LCD_RST_GPIO     (-1)
#define CYD_LCD_BL_GPIO      (21)
#define CYD_LCD_WIDTH        (320)
#define CYD_LCD_HEIGHT       (240)

/* Dedicated resistive XPT2046 touch pins (independent of LCD SPI) */
#define CYD_XPT_SCLK_GPIO    (25)
#define CYD_XPT_MOSI_GPIO    (32)
#define CYD_XPT_MISO_GPIO    (39)
#define CYD_XPT_CS_GPIO      (33)
#define CYD_XPT_IRQ_GPIO     (36)

#define CYD_SD_HOST          (2)  /* SPI3_HOST (VSPI) */
#define CYD_SD_CS_GPIO       (5)
#define CYD_SD_SCLK_GPIO     (18)
#define CYD_SD_MOSI_GPIO     (23)
#define CYD_SD_MISO_GPIO     (19)

#define CYD_I2C0_SDA_GPIO    (27)
#define CYD_I2C0_SCL_GPIO    (22)
#define CYD_BOOT_BTN_GPIO    (0)
