/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack Cardputer ADV.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack Cardputer ADV"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "m5stack_cardputer_adv"

#define MICROPY_HW_USB_MANUFACTURER_STRING "PylotOS"
#define MICROPY_HW_USB_PRODUCT_FS_STRING   "PylotOS Cardputer ADV"

/* Default internal I2C0 pins (TCA8418 keyboard, BMI270 IMU, ES8311 codec, Grove) */
#define MICROPY_HW_I2C0_SDA (8)
#define MICROPY_HW_I2C0_SCL (9)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
