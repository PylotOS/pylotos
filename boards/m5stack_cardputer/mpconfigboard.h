/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack Cardputer.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack Cardputer"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "m5stack_cardputer"

#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)

/* External Grove Port.A I2C pins (GPIO8/9 are used by the 74HC138 keyboard matrix) */
#define MICROPY_HW_I2C0_SDA (2)
#define MICROPY_HW_I2C0_SCL (1)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
