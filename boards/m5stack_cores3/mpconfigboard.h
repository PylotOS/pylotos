/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for M5Stack CoreS3.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS M5Stack CoreS3"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "m5stack_cores3"

#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)

/* Internal I2C0 pins (AXP2101, AW9523B, FT6336U, BMI270, BMM150, BM8563) */
#define MICROPY_HW_I2C0_SDA (12)
#define MICROPY_HW_I2C0_SCL (11)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
