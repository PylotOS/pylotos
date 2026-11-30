/**
 * @file board_config.h
 * @brief Hardware pin definitions for LilyGO T-Deck / T-Deck Plus (ESP32-S3, ST7789V2, QWERTY, Trackball).
 */

#pragma once

#define TDECK_POWER_ON_GPIO    (10) /* Must drive HIGH on boot to power peripherals */

/* Shared SPI2 bus: LCD + microSD + SX1262 LoRa radio */
#define TDECK_SPI_HOST         (1)  /* SPI2_HOST */
#define TDECK_SPI_SCLK_GPIO    (40)
#define TDECK_SPI_MOSI_GPIO    (41)
#define TDECK_SPI_MISO_GPIO    (38)
#define TDECK_LCD_CS_GPIO      (12)
#define TDECK_LCD_DC_GPIO      (11)
#define TDECK_LCD_RST_GPIO     (-1)
#define TDECK_LCD_BL_GPIO      (42)
#define TDECK_LCD_WIDTH        (320)
#define TDECK_LCD_HEIGHT       (240)

#define TDECK_SD_CS_GPIO       (39)
#define TDECK_LORA_CS_GPIO     (9)

/* I2C0 bus: ESP32-C3 QWERTY keyboard (0x55) + GT911 capacitive touch (0x5D) */
#define TDECK_I2C_PORT         (0)
#define TDECK_I2C_SDA_GPIO     (18)
#define TDECK_I2C_SCL_GPIO     (8)
#define TDECK_KBD_I2C_ADDR     (0x55)
#define TDECK_TOUCH_I2C_ADDR   (0x5D)
#define TDECK_TOUCH_INT_GPIO   (16)

/* 5-way Hall-effect trackball */
#define TDECK_TB_UP_GPIO       (3)
#define TDECK_TB_DOWN_GPIO     (15)
#define TDECK_TB_LEFT_GPIO     (1)
#define TDECK_TB_RIGHT_GPIO    (2)
#define TDECK_TB_CLICK_GPIO    (0)

#define TDECK_BAT_ADC_GPIO     (4)
