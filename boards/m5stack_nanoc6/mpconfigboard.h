/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack NanoC6 (ESP32-C6).
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack NanoC6"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-C6"
#endif

#define PYLOTOS_BOARD_ID "m5stack_nanoc6"

/* Disabled on 4 MiB Dual-OTA C6 so Wi-Fi 6 + HTTPS OTA + 256 KiB VFS fit cleanly */
#define MICROPY_PY_BLUETOOTH (0)

#define MICROPY_HW_I2C0_SDA (2)
#define MICROPY_HW_I2C0_SCL (1)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
