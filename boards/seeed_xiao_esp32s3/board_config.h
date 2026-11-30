/**
 * @file board_config.h
 * @brief Hardware pin definitions for Seeed Studio XIAO ESP32S3 (8 MiB Flash, 8 MiB OPI PSRAM).
 */

#pragma once

#define XIAO_S3_BOOT_BTN_GPIO  (0)
#define XIAO_S3_USER_LED_GPIO  (21) /* Active-low orange status LED */
#define XIAO_S3_I2C0_SDA_GPIO  (5)  /* D4 */
#define XIAO_S3_I2C0_SCL_GPIO  (6)  /* D5 */
#define XIAO_S3_SPI_SCK_GPIO   (7)  /* D8 */
#define XIAO_S3_SPI_MISO_GPIO  (8)  /* D9 */
#define XIAO_S3_SPI_MOSI_GPIO  (9)  /* D10 */
