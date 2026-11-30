/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for LilyGO T-Embed.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS LilyGO T-Embed"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "lilygo_t_embed"

#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)

#define MICROPY_HW_I2C0_SDA (18)
#define MICROPY_HW_I2C0_SCL (8)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
