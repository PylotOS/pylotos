#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack Core2"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32"
#endif

#define PYLOTOS_BOARD_ID "m5stack_core2"

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
