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

/* Use ESP32-S3 hardware USB-Serial/JTAG so bootloader, ESP-IDF logs, and
 * MicroPython/pylot> TTY all share one persistent COM port with zero switching. */
#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)

/* Default internal I2C0 pins (TCA8418 keyboard, BMI270 IMU, ES8311 codec, Grove) */
#define MICROPY_HW_I2C0_SDA (8)
#define MICROPY_HW_I2C0_SCL (9)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
