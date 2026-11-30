/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Seeed Studio XIAO ESP32S3.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS XIAO ESP32S3"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "seeed_xiao_esp32s3"

#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)

#define MICROPY_HW_I2C0_SDA (5)
#define MICROPY_HW_I2C0_SCL (6)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
