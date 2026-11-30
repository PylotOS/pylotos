/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Sunton CYD 2.8" (ESP32-2432S028).
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS CYD 2.8"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32"
#endif

#define PYLOTOS_BOARD_ID "cyd_esp32_2432s028"

#define MICROPY_HW_I2C0_SDA (27)
#define MICROPY_HW_I2C0_SCL (22)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
