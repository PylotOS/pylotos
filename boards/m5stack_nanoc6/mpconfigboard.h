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

#define MICROPY_HW_I2C0_SDA (2)
#define MICROPY_HW_I2C0_SCL (1)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
