/**
 * @file mpconfigboard.h
 * @brief MicroPython compile-time board configuration for Heltec WiFi LoRa 32 V3.
 */

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "PylotOS Heltec WiFi LoRa 32 V3"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-S3"
#endif

#define PYLOTOS_BOARD_ID "heltec_wifi_lora_32_v3"

/* Heltec V3 uses CP2102 on UART0; keep USB-Serial/JTAG also enabled for flexibility */
#define MICROPY_HW_ENABLE_USBDEV       (0)
#define MICROPY_HW_USB_CDC             (0)
#define MICROPY_HW_ESP_USB_SERIAL_JTAG (1)
#define MICROPY_HW_ENABLE_UART_REPL    (1)

#define MICROPY_HW_I2C0_SDA (17)
#define MICROPY_HW_I2C0_SCL (18)

void pylotos_board_startup(void);
#define MICROPY_BOARD_STARTUP pylotos_board_startup
