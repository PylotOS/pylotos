/**
 * @file hal_board.h
 * @brief Core board descriptor and hardware capability registry for PylotOS.
 *
 * Every supported board provides exactly one implementation of @ref hal_board_init
 * and @ref hal_board_get_desc under `boards/<board_id>/board_init.c`.
 *
 * Design rule:
 * - Chip drivers under `drivers/` MUST remain board-agnostic.
 * - Board profiles under `boards/` bind pins, probe runtime hardware revisions
 *   (e.g., M5Stack Core2 v1.0 vs. v1.1 PMIC), and expose the active driver vtables
 *   through @ref hal_board_desc_t.
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"
#include "hal_display.h"
#include "hal_pmic.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Bitmask flags advertising which hardware subsystems exist on the board.
 *
 * Python apps query these flags via `hal.has_cap("display")` or `hal.describe()`
 * so a single Python script can adapt gracefully across displays, headless boards,
 * touchscreens, keyboards, and battery/USB-only devices.
 */
typedef enum {
    HAL_CAP_DISPLAY  = (1u << 0),  /**< Onboard graphical display */
    HAL_CAP_TOUCH    = (1u << 1),  /**< Capacitive or resistive touchscreen */
    HAL_CAP_KEYBOARD = (1u << 2),  /**< Physical keyboard (e.g., Cardputer) */
    HAL_CAP_SDCARD   = (1u << 3),  /**< microSD card slot */
    HAL_CAP_BATTERY  = (1u << 4),  /**< Battery / PMIC voltage & charge reporting */
    HAL_CAP_IMU      = (1u << 5),  /**< Accelerometer / gyroscope IMU */
    HAL_CAP_RTC      = (1u << 6),  /**< Dedicated hardware real-time clock IC */
    HAL_CAP_AUDIO    = (1u << 7),  /**< Speaker amplifier and/or microphone */
    HAL_CAP_PSRAM    = (1u << 8),  /**< External SPI PSRAM available */
    HAL_CAP_WIFI       = (1u << 9),  /**< Wi-Fi radio */
    HAL_CAP_BLE        = (1u << 10), /**< Bluetooth Low Energy radio */
    HAL_CAP_LORA       = (1u << 11), /**< Sub-GHz / LoRa radio (e.g., SX1262) */
    HAL_CAP_NFC        = (1u << 12), /**< 13.56 MHz NFC/RFID reader (e.g., WS1850S) */
    HAL_CAP_IR         = (1u << 13), /**< Hardware RMT infrared TX/RX */
    HAL_CAP_IEEE802154 = (1u << 14), /**< Native IEEE 802.15.4 (ESP32-C6 Thread/Zigbee) */
    HAL_CAP_USB_OTG    = (1u << 15), /**< Native USB OTG Device/Host (ESP32-S3) */
    HAL_CAP_CAN        = (1u << 16), /**< TWAI / CAN 2.0 transceiver interface */
    HAL_CAP_CAMERA     = (1u << 17), /**< Onboard or attached DVP/CSI camera sensor */
} hal_cap_flags_t;

/**
 * @brief Immutable-after-init description of the active board and its C drivers.
 */
typedef struct {
    /** Canonical board ID matching the GitHub Release manifest key (e.g., "m5stack_core2"). */
    const char *board_id;
    /** Human-readable board model name (e.g., "M5Stack Core2"). */
    const char *board_name;
    /** Espressif SoC target matching ESP-IDF IDF_TARGET (e.g., "esp32", "esp32s3"). */
    const char *chip_name;
    /** Runtime-probed hardware revision string (e.g., "v1.0", "v1.1", or "unprobed"). */
    const char *hw_revision;
    /** Bitwise OR of @ref hal_cap_flags_t values supported by this board. */
    uint32_t capabilities;
    /** Display horizontal resolution in pixels (0 if headless). */
    uint16_t display_width;
    /** Display vertical resolution in pixels (0 if headless). */
    uint16_t display_height;
    /** Active PMIC / power-management driver vtable (NULL until bound/if absent). */
    const hal_pmic_ops_t *pmic;
    /** Active display panel driver vtable (NULL until bound/if headless). */
    const hal_display_ops_t *display;
    /** External HY2.0-4P Grove Port.A I2C controller (`0` or `1`) for on-demand init. */
    int8_t grove_i2c_port;
    /** External Grove Port.A SDA GPIO (`-1` or equal to `grove_scl_gpio` if absent). */
    int8_t grove_sda_gpio;
    /** External Grove Port.A SCL GPIO (`-1` or equal to `grove_sda_gpio` if absent). */
    int8_t grove_scl_gpio;
    /** SPI host (`1`=SPI2, `2`=SPI3, `0`=none) wired to the microSD slot. */
    int8_t sd_spi_host;
    /** Active-low CS GPIO wired to the microSD slot (`-1` if absent). */
    int8_t sd_cs_gpio;
    /** Optional dedicated SD SPI pins (all `0` / `-1` when sharing the LCD SPI host). */
    int8_t sd_sck_gpio;
    int8_t sd_mosi_gpio;
    int8_t sd_miso_gpio;
} hal_board_desc_t;

/**
 * @brief Initialize board-level buses, probe runtime hardware revision, and bind drivers.
 *
 * Called automatically during ESP-IDF startup via MicroPython's `MICROPY_BOARD_STARTUP`
 * hook, right after NVS initialization and before the MicroPython VM starts.
 *
 * @return ESP_OK on success, or an ESP-IDF error code if critical init failed.
 */
esp_err_t hal_board_init(void);

/**
 * @brief Return a pointer to the singleton board descriptor for the running firmware.
 * @return Non-NULL pointer to the board's @ref hal_board_desc_t.
 */
const hal_board_desc_t *hal_board_get_desc(void);

#ifdef __cplusplus
}
#endif
