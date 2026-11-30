/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Waveshare ESP32-C6-LCD-1.47.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS Waveshare C6 LCD 1.47"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-C6"
#endif

#define PYLOTOS_BOARD_ID "waveshare_esp32c6_lcd_147"

#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)
#define MICROPY_HW_ENABLE_UART_REPL    (1)
#define MICROPY_PY_BLUETOOTH           (0)

#define MICROPY_HW_I2C0_SDA (2)
#define MICROPY_HW_I2C0_SCL (3)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
