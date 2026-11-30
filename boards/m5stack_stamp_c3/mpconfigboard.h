/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack Stamp C3 / C3U.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack Stamp C3"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-C3"
#endif

#define PYLOTOS_BOARD_ID "m5stack_stamp_c3"

/* Works on both Stamp-C3 (CH9102 UART0) and Stamp-C3U (native USB-Serial/JTAG) */
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)
#define MICROPY_HW_ENABLE_UART_REPL    (1)

#define MICROPY_HW_I2C0_SDA (1)
#define MICROPY_HW_I2C0_SCL (0)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
