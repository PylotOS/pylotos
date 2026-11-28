/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack Core Basic.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack Core Basic"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32"
#endif

#define PYLOTOS_BOARD_ID "m5stack_core_basic"

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
