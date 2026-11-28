/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack AtomS3.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack AtomS3"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "m5stack_atoms3"

#define MICROPY_HW_USB_MANUFACTURER_STRING "PylotOS"
#define MICROPY_HW_USB_PRODUCT_FS_STRING   "PylotOS AtomS3"

#define MICROPY_HW_I2C0_SDA (38)
#define MICROPY_HW_I2C0_SCL (39)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
