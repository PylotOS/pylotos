/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Seeed Studio XIAO ESP32C3.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS XIAO ESP32C3"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-C3"
#endif

#define PYLOTOS_BOARD_ID "seeed_xiao_esp32c3"

#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)
#define MICROPY_HW_ENABLE_UART_REPL    (1)

#define MICROPY_HW_I2C0_SDA (6)
#define MICROPY_HW_I2C0_SCL (7)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
