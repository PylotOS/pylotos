/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Waveshare ESP32-S3-Zero.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS Waveshare ESP32-S3-Zero"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "waveshare_esp32s3_zero"

#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)

#define MICROPY_HW_I2C0_SDA (1)
#define MICROPY_HW_I2C0_SCL (2)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
