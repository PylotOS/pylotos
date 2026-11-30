/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Adafruit Feather ESP32-S3 TFT.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS Feather ESP32-S3 TFT"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "adafruit_feather_esp32s3_tft"

#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)

#define MICROPY_HW_I2C0_SDA (42)
#define MICROPY_HW_I2C0_SCL (41)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
