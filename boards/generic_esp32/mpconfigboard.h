/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Generic ESP32.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS Generic ESP32"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32"
#endif

#define PYLOTOS_BOARD_ID "generic_esp32"

#define MICROPY_HW_I2C0_SDA (21)
#define MICROPY_HW_I2C0_SCL (22)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
