/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack Atom Lite.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack Atom Lite"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32"
#endif

#define PYLOTOS_BOARD_ID "m5stack_atom_lite"

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
