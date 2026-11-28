/**
 * @file hal_power_cfg.h
 * @brief Declarative configuration for PylotOS reusable PMIC and GPIO/ADC power drivers.
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "hal_pmic.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Power subsystem topology used by a board profile. */
typedef enum {
    HAL_PWR_NONE = 0,          /**< Pure USB-powered board without battery/backlight rail */
    HAL_PWR_GPIO_ADC,          /**< Discrete power-hold GPIO + LEDC backlight + ADC battery */
    HAL_PWR_AXP_AUTODETECT,    /**< Runtime I2C `0x34` probe between AXP192 and AXP2101 */
} hal_power_kind_t;

/** Board-supplied wiring parameters for @ref hal_power_bind. */
typedef struct {
    hal_power_kind_t kind;
    int i2c_port;              /**< I2C port for AXP192/AXP2101 or I2C backlight (`-1` if unused) */
    uint8_t pmic_i2c_addr;     /**< Typically `0x34` for AXP192/AXP2101 (`0` if unused) */
    uint8_t ioexp_i2c_addr;    /**< Optional AW9523B I/O expander `0x58` on CoreS3 (`0` if unused) */
    uint8_t bl_i2c_addr;       /**< Optional I2C backlight controller (`0x30` on AtomS3R, `0` otherwise) */
    int power_hold_gpio;       /**< Latch HIGH to stay powered on battery (`-1` if unused) */
    int backlight_gpio;        /**< Direct LEDC PWM backlight GPIO (`-1` if PMIC/I2C controlled) */
    bool backlight_active_low; /**< True if driving LOW brightens the backlight */
    int bat_adc_gpio;          /**< Battery divider sense GPIO (`-1` if absent) */
    uint16_t bat_divider_num;  /**< Voltage divider numerator (e.g., `2` for 1:1 divider) */
    uint16_t bat_divider_den;  /**< Voltage divider denominator (e.g., `1`) */
} hal_power_cfg_t;

/**
 * @brief Configure, initialize, and return the active @ref hal_pmic_ops_t vtable.
 *
 * On `HAL_PWR_AXP_AUTODETECT` boards (such as M5Stack Core2), also writes `"v1.0"`
 * (`AXP192`) or `"v1.1"` (`AXP2101`) into `out_hw_rev` when non-NULL.
 *
 * @param cfg Pointer to static board power configuration.
 * @param[out] out_hw_rev Optional pointer receiving a static revision string.
 * @return Pointer to initialized @ref hal_pmic_ops_t vtable.
 */
const hal_pmic_ops_t *hal_power_bind(const hal_power_cfg_t *cfg, const char **out_hw_rev);

#ifdef __cplusplus
}
#endif
