/**
 * @file hal_pmic.h
 * @brief Unified Power Management IC (PMIC) driver interface for PylotOS.
 *
 * PylotOS supports ESP32 boards with wildly different power architectures:
 * - Full I2C PMICs such as AXP192 (M5Stack Core2 v1.0) and AXP2101 (Core2 v1.1, CoreS3).
 * - Simple power-hold GPIO + ADC circuits (M5Stack StickC Plus2, Cardputer).
 * - Pure USB-powered boards with no battery (M5Stack AtomS3, Generic ESP32).
 *
 * Each chip driver populates a static @ref hal_pmic_ops_t vtable so upper C modules
 * (and Python code via `hal.power`) never depend on a specific PMIC register map.
 * Optional functions (such as vibration motor control) may be set to `NULL` if the
 * hardware does not support them; callers must check for `NULL` before invoking.
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Virtual function table (vtable) implemented by every PMIC/power driver.
 */
typedef struct {
    /** Human-readable chip/driver identifier (e.g., "AXP192", "AXP2101", "GPIO_HOLD"). */
    const char *name;

    /**
     * @brief Initialize power rails required for safe boot and peripherals.
     * @return ESP_OK on success, or an ESP-IDF error code if I2C/hardware init fails.
     */
    esp_err_t (*init)(void);

    /**
     * @brief Enable or disable the display panel supply rail.
     * @param on True to power on the LCD rail, false to power it down.
     * @return ESP_OK on success, ESP_ERR_NOT_SUPPORTED if LCD rail is hardwired.
     */
    esp_err_t (*set_lcd_power)(bool on);

    /**
     * @brief Set display backlight brightness.
     * @param pct Brightness percentage in the range 0..100 (0 turns backlight off).
     * @return ESP_OK on success, or an ESP-IDF error code.
     */
    esp_err_t (*set_backlight)(uint8_t pct);

    /**
     * @brief Assert or de-assert the display hardware reset signal (when routed via PMIC).
     * @param active True to hold LCD in reset, false to release reset.
     * @return ESP_OK on success, or ESP_ERR_NOT_SUPPORTED if reset uses a regular GPIO.
     */
    esp_err_t (*set_lcd_reset)(bool active);

    /**
     * @brief Control the haptic vibration motor (optional; may be NULL).
     * @param pct Intensity in the range 0..100 (0 disables vibration).
     * @return ESP_OK on success, or an ESP-IDF error code.
     */
    esp_err_t (*set_vibration)(uint8_t pct);

    /**
     * @brief Read current battery terminal voltage in millivolts.
     * @param[out] mv Destination pointer receiving voltage in mV (e.g., 3700..4200).
     * @return ESP_OK on success, ESP_ERR_NOT_SUPPORTED if no battery gauge exists.
     */
    esp_err_t (*get_battery_mv)(uint16_t *mv);

    /**
     * @brief Read estimated battery state-of-charge percentage (0..100).
     * @param[out] pct Destination pointer receiving percentage 0..100.
     * @return ESP_OK on success, ESP_ERR_NOT_SUPPORTED if no battery gauge exists.
     */
    esp_err_t (*get_battery_pct)(uint8_t *pct);

    /**
     * @brief Query whether the battery is currently charging from USB/external power.
     * @param[out] charging Destination pointer receiving true if charging.
     * @return ESP_OK on success, or an ESP-IDF error code.
     */
    esp_err_t (*is_charging)(bool *charging);

    /**
     * @brief Cut system power cleanly via the PMIC or power-hold pin.
     * @return Does not return on success; returns an error code if shutdown fails.
     */
    esp_err_t (*power_off)(void);
} hal_pmic_ops_t;

#ifdef __cplusplus
}
#endif
