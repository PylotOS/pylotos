/**
 * @file board_config.h
 * @brief Hardware pin definitions for Heltec WiFi LoRa 32 V3 (ESP32-S3FN8, 128x64 OLED, SX1262).
 */

#pragma once

#define HELTEC_V3_VEXT_GPIO      (36) /* Active-LOW: drive LOW to power OLED & external sensors */
#define HELTEC_V3_OLED_I2C_PORT  (0)
#define HELTEC_V3_OLED_SDA_GPIO  (17)
#define HELTEC_V3_OLED_SCL_GPIO  (18)
#define HELTEC_V3_OLED_RST_GPIO  (21)
#define HELTEC_V3_OLED_I2C_ADDR  (0x3C)
#define HELTEC_V3_OLED_WIDTH     (128)
#define HELTEC_V3_OLED_HEIGHT    (64)

#define HELTEC_V3_LORA_CS_GPIO   (8)  /* SX1262 chip select (held HIGH when idle) */
#define HELTEC_V3_USER_LED_GPIO  (35)
#define HELTEC_V3_PRG_BTN_GPIO   (0)
