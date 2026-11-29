/**
 * @file hal_pmic.h
 * @brief Unified Power Management IC (PMIC) driver interface for PylotOS.
 *
 * PylotOS supports ESP32 boards with wildly different power architectures:
 * - Full I2C PMICs such as AXP192 (M5Stack Core2 v1.0) and AXP2101 (Core2 v1.1, CoreS3).
 * - Simple power-hold GPIO + ADC circuits (M5Stack StickC Plus2, Cardputer, Cardputer ADV).
 * - Pure USB-powered boards with no battery (M5Stack AtomS3, AtomS3R, Atom Lite, NanoC6).
 *
 * Each chip driver populates a static @ref hal_pmic_ops_t vtable so upper C modules
 * (and Python code via `hal.power_status()`) never depend on a specific PMIC register map.
 */

#pragma once

#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Sentinel for `temp_c_x10` when internal PMIC die temperature is unavailable. */
#define HAL_PMIC_TEMP_UNAVAILABLE INT16_MIN

/** Unified battery, USB VBUS, current, and temperature telemetry snapshot. */
typedef struct {
    bool battery_present;
    bool vbus_present;
    bool charging;
    uint16_t battery_mv;
    uint16_t vbus_mv;
    int16_t current_ma;   /**< +mA charging, -mA discharging (`0` if unmeasured) */
    int16_t temp_c_x10;   /**< PMIC die temp in `0.1 C` units (`HAL_PMIC_TEMP_UNAVAILABLE` if none) */
    uint8_t battery_pct;
} hal_power_telemetry_t;

/** Estimate single-cell LiPo state-of-charge (`0..100%`) from terminal millivolts. */
static inline uint8_t hal_pmic_lipo_mv_to_pct(uint16_t mv) {
    if (mv >= 4180) {
        return 100;
    }
    if (mv <= 3300) {
        return 0;
    }
    if (mv >= 3700) {
        return (uint8_t)(40u + ((uint32_t)(mv - 3700u) * 60u) / (4180u - 3700u));
    }
    return (uint8_t)(((uint32_t)(mv - 3300u) * 40u) / (3700u - 3300u));
}

/**
 * @brief Virtual function table (vtable) implemented by every PMIC/power driver.
 */
typedef struct {
    /** Human-readable chip/driver identifier (e.g., "AXP192", "AXP2101", "GPIO_ADC"). */
    const char *name;

    /** Initialize power rails required for safe boot and peripherals. */
    esp_err_t (*init)(void);

    /** Enable or disable the display panel supply rail (optional; may be NULL). */
    esp_err_t (*set_lcd_power)(bool on);

    /** Set display backlight brightness (`0..100%`). */
    esp_err_t (*set_backlight)(uint8_t pct);

    /** Assert or de-assert the display hardware reset signal (optional; may be NULL). */
    esp_err_t (*set_lcd_reset)(bool active);

    /** Control the haptic vibration motor `0..100%` (optional; may be NULL). */
    esp_err_t (*set_vibration)(uint8_t pct);

    /** Read current battery terminal voltage in millivolts. */
    esp_err_t (*get_battery_mv)(uint16_t *mv);

    /** Read estimated battery state-of-charge percentage (`0..100`). */
    esp_err_t (*get_battery_pct)(uint8_t *pct);

    /** Query whether the battery is currently charging from USB/external power. */
    esp_err_t (*is_charging)(bool *charging);

    /** Cut system power cleanly via the PMIC or power-hold pin. */
    esp_err_t (*power_off)(void);

    /** Populate extended telemetry snapshot (optional; may be NULL). */
    esp_err_t (*get_telemetry)(hal_power_telemetry_t *out);

    /** Configure maximum battery charge current in mA (optional; may be NULL). */
    esp_err_t (*set_charge_ma)(uint16_t ma);
} hal_pmic_ops_t;

#ifdef __cplusplus
}
#endif
