/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Generic ESP32-C3 0.42" OLED.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS ESP32-C3 0.42 OLED"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-C3"
#endif

#define PYLOTOS_BOARD_ID "generic_esp32c3_oled_042"

#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)
#define MICROPY_HW_ENABLE_UART_REPL    (1)

#define MICROPY_HW_I2C0_SDA (5)
#define MICROPY_HW_I2C0_SCL (6)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
