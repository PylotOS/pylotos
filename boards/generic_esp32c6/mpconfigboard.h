/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Generic ESP32-C6.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS Generic ESP32-C6"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-C6"
#endif

#define PYLOTOS_BOARD_ID "generic_esp32c6"

/* Support both native USB-Serial/JTAG and external UART0 bridge ports */
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)
#define MICROPY_HW_ENABLE_UART_REPL    (1)

/* Disabled on 4 MiB Dual-OTA C6 so Wi-Fi 6 + HTTPS OTA + 256 KiB VFS fit cleanly */
#define MICROPY_PY_BLUETOOTH           (0)

#define MICROPY_HW_I2C0_SDA (6)
#define MICROPY_HW_I2C0_SCL (7)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
