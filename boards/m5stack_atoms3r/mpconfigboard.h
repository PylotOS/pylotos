/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack AtomS3R.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack AtomS3R"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "m5stack_atoms3r"

#define MICROPY_HW_USB_MANUFACTURER_STRING "PylotOS"
#define MICROPY_HW_USB_PRODUCT_FS_STRING   "PylotOS AtomS3R"

#define MICROPY_HW_I2C0_SDA (45)
#define MICROPY_HW_I2C0_SCL (0)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
