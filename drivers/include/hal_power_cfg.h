/**
 * @file hal_power_cfg.h
 * @brief Declarative configuration for PylotOS reusable PMIC and GPIO/ADC power drivers.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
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

/** Board-specific AXP2101 LDO wiring layout. */
typedef enum {
    HAL_AXP_VAR_CORE2 = 0,     /**< M5Stack Core2 v1.1 (`BLDO1`=backlight, `DLDO1`=vibration) */
    HAL_AXP_VAR_CORES3 = 1,    /**< M5Stack CoreS3 (`ALDO1`=1.8V, `DLDO1`=backlight + AW9523B) */
} hal_axp_variant_t;

/** Board-supplied wiring parameters for @ref hal_power_bind. */
typedef struct {
    hal_power_kind_t kind;
    hal_axp_variant_t axp_variant;
    int i2c_port;              /**< I2C port for AXP192/AXP2101 or I2C backlight (`-1` if unused) */
    uint8_t pmic_i2c_addr;     /**< Typically `0x34` for AXP192/AXP2101 (`0` if unused) */
    uint8_t ioexp_i2c_addr;    /**< Optional AW9523B I/O expander `0x58` on CoreS3 (`0` if unused) */
    uint8_t ina_i2c_addr;      /**< Optional INA3221 current monitor `0x40` on Core2 v1.1 */
    uint8_t bl_i2c_addr;       /**< Optional I2C backlight controller (`0x30` on AtomS3R) */
    int power_hold_gpio;       /**< Latch HIGH to stay powered on battery (`-1` if unused) */
    int backlight_gpio;        /**< Direct LEDC PWM backlight GPIO (`-1` if PMIC/I2C controlled) */
    bool backlight_active_low; /**< True if driving LOW brightens the backlight */
    int bat_adc_gpio;          /**< Battery divider sense GPIO (`-1` if absent) */
    uint16_t bat_divider_num;  /**< Voltage divider numerator (e.g., `2` for 1:1 divider) */
    uint16_t bat_divider_den;  /**< Voltage divider denominator (e.g., `1`) */
} hal_power_cfg_t;

#ifndef PYLOTOS_HAS_AXP_PMIC
#define PYLOTOS_HAS_AXP_PMIC 1
#endif
#ifndef PYLOTOS_HAS_AXP192
#define PYLOTOS_HAS_AXP192 PYLOTOS_HAS_AXP_PMIC
#endif
#ifndef PYLOTOS_HAS_AXP2101
#define PYLOTOS_HAS_AXP2101 PYLOTOS_HAS_AXP_PMIC
#endif
#ifndef PYLOTOS_HAS_POWER_DRIVER
#define PYLOTOS_HAS_POWER_DRIVER 1
#endif

#if PYLOTOS_HAS_AXP_PMIC && PYLOTOS_HAS_AXP192
/** Probe whether an `AXP192` PMIC responds at `addr` (`(reg[0x03] & 0xCF) == 0x03`). */
bool hal_axp192_probe(int i2c_port, uint8_t addr);

/** Bind the `AXP192` driver (`drivers/pmic/axp192.c`). */
const hal_pmic_ops_t *hal_axp192_bind(const hal_power_cfg_t *cfg);
#else
static inline bool hal_axp192_probe(int i2c_port, uint8_t addr) {
    (void)i2c_port;
    (void)addr;
    return false;
}
static inline const hal_pmic_ops_t *hal_axp192_bind(const hal_power_cfg_t *cfg) {
    (void)cfg;
    return NULL;
}
#endif

#if PYLOTOS_HAS_AXP_PMIC && PYLOTOS_HAS_AXP2101
/** Probe whether an `AXP2101` PMIC responds at `addr` (`(reg[0x03] & 0xCF) == 0x4A`). */
bool hal_axp2101_probe(int i2c_port, uint8_t addr);

/** Bind the `AXP2101` driver (`drivers/pmic/axp2101.c`). */
const hal_pmic_ops_t *hal_axp2101_bind(const hal_power_cfg_t *cfg);
#else
static inline bool hal_axp2101_probe(int i2c_port, uint8_t addr) {
    (void)i2c_port;
    (void)addr;
    return false;
}
static inline const hal_pmic_ops_t *hal_axp2101_bind(const hal_power_cfg_t *cfg) {
    (void)cfg;
    return NULL;
}
#endif

#if PYLOTOS_HAS_POWER_DRIVER
/**
 * @brief Configure, initialize, and return the active @ref hal_pmic_ops_t vtable.
 *
 * On `HAL_PWR_AXP_AUTODETECT` boards (such as M5Stack Core2), also writes `"v1.0"`
 * (`AXP192`) or `"v1.1"` (`AXP2101`) into `out_hw_rev` when non-NULL.
 */
const hal_pmic_ops_t *hal_power_bind(const hal_power_cfg_t *cfg, const char **out_hw_rev);
#else
static inline const hal_pmic_ops_t *hal_power_bind(const hal_power_cfg_t *cfg,
                                                   const char **out_hw_rev) {
    (void)cfg;
    (void)out_hw_rev;
    return NULL;
}
#endif

#ifdef __cplusplus
}
#endif
