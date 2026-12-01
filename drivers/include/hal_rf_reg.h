/**
 * @file hal_rf_reg.h
 * @brief Portable C11 regional ISM band, TX power, LoRa Time-on-Air, and 1% duty-cycle enforcer.
 *
 * Enforces regulatory constraints inside the C HAL `hal.rf` vtable entry points:
 * - Band limits (`EU868`, `US915`, `AU915`, `AS923`, `EU433`).
 * - Maximum conducted TX power (e.g. `+14 dBm` EU868 general, `+27 dBm` on 869.4-869.65 MHz).
 * - Sliding 1-hour airtime budget (`1%` = 36,000 ms/hr on EU868 general, `10%` on EU868 g3/EU433).
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    HAL_RF_REGION_EU868 = 0,
    HAL_RF_REGION_US915 = 1,
    HAL_RF_REGION_AU915 = 2,
    HAL_RF_REGION_AS923 = 3,
    HAL_RF_REGION_EU433 = 4,
} hal_rf_region_t;

#define HAL_RF_DUTY_WINDOW_MS   (3600000UL) /* 1 hour rolling window */
#define HAL_RF_DUTY_SLOTS       (64)

typedef struct {
    uint32_t ts_ms;
    uint32_t toa_ms;
} hal_rf_tx_record_t;

typedef struct {
    hal_rf_region_t region;
    bool enforce_duty;
    hal_rf_tx_record_t history[HAL_RF_DUTY_SLOTS];
    uint16_t hist_head;
    uint16_t hist_count;
} hal_rf_reg_state_t;

/** @brief Parse region name string into @ref hal_rf_region_t. */
static inline bool hal_rf_region_from_str(const char *name, hal_rf_region_t *out) {
    if (!name || !out) {
        return false;
    }
    if (strcmp(name, "EU868") == 0 || strcmp(name, "eu868") == 0) {
        *out = HAL_RF_REGION_EU868;
        return true;
    }
    if (strcmp(name, "US915") == 0 || strcmp(name, "us915") == 0) {
        *out = HAL_RF_REGION_US915;
        return true;
    }
    if (strcmp(name, "AU915") == 0 || strcmp(name, "au915") == 0) {
        *out = HAL_RF_REGION_AU915;
        return true;
    }
    if (strcmp(name, "AS923") == 0 || strcmp(name, "as923") == 0) {
        *out = HAL_RF_REGION_AS923;
        return true;
    }
    if (strcmp(name, "EU433") == 0 || strcmp(name, "eu433") == 0) {
        *out = HAL_RF_REGION_EU433;
        return true;
    }
    return false;
}

/** @brief Canonical region name string. */
static inline const char *hal_rf_region_to_str(hal_rf_region_t r) {
    switch (r) {
        case HAL_RF_REGION_US915: return "US915";
        case HAL_RF_REGION_AU915: return "AU915";
        case HAL_RF_REGION_AS923: return "AS923";
        case HAL_RF_REGION_EU433: return "EU433";
        case HAL_RF_REGION_EU868:
        default:                  return "EU868";
    }
}

/** @brief Initialize regulatory state (defaults to `EU868` with duty enforcement enabled). */
static inline void hal_rf_reg_init(hal_rf_reg_state_t *st, hal_rf_region_t region) {
    if (!st) {
        return;
    }
    memset(st, 0, sizeof(*st));
    st->region = region;
    st->enforce_duty = true;
}

/** @brief Check whether `freq_hz` lies inside an allowed ISM sub-band for `region`. */
static inline bool hal_rf_reg_freq_allowed(hal_rf_region_t region, uint32_t freq_hz) {
    switch (region) {
        case HAL_RF_REGION_EU868:
            return (freq_hz >= 863000000UL && freq_hz <= 870000000UL);
        case HAL_RF_REGION_US915:
            return (freq_hz >= 902000000UL && freq_hz <= 928000000UL);
        case HAL_RF_REGION_AU915:
            return (freq_hz >= 915000000UL && freq_hz <= 928000000UL);
        case HAL_RF_REGION_AS923:
            return (freq_hz >= 920000000UL && freq_hz <= 925000000UL);
        case HAL_RF_REGION_EU433:
            return (freq_hz >= 433050000UL && freq_hz <= 434790000UL);
        default:
            return false;
    }
}

/** @brief Return maximum legal TX power (dBm) for `region` and `freq_hz`. */
static inline int8_t hal_rf_reg_max_dbm(hal_rf_region_t region, uint32_t freq_hz) {
    switch (region) {
        case HAL_RF_REGION_EU868:
            if (freq_hz >= 869400000UL && freq_hz <= 869650000UL) {
                return 27; /* ETSI g3 high-power sub-band (500 mW ERP, 10% duty) */
            }
            return 14;
        case HAL_RF_REGION_US915:
        case HAL_RF_REGION_AU915:
            return 30;
        case HAL_RF_REGION_AS923:
            return 16;
        case HAL_RF_REGION_EU433:
            return 10;
        default:
            return 14;
    }
}

/** @brief Return allowed hourly airtime budget in milliseconds (`0` = no hourly duty cap). */
static inline uint32_t hal_rf_reg_hourly_budget_ms(hal_rf_region_t region, uint32_t freq_hz) {
    switch (region) {
        case HAL_RF_REGION_EU868:
            if (freq_hz >= 869400000UL && freq_hz <= 869650000UL) {
                return 360000UL; /* 10% */
            }
            return 36000UL; /* 1% = 36 s / hour */
        case HAL_RF_REGION_EU433:
            return 360000UL; /* 10% */
        case HAL_RF_REGION_US915:
        case HAL_RF_REGION_AU915:
        case HAL_RF_REGION_AS923:
        default:
            return 0UL; /* Dwell-time regulated rather than 1% hourly cap */
    }
}

/**
 * @brief Compute conservative integer LoRa Time-on-Air in milliseconds (Semtech SX126x formula).
 *
 * @param payload_len Payload bytes (`1..255`).
 * @param sf          Spreading factor (`5..12`).
 * @param bw_hz       Bandwidth in Hz (e.g. `125000`, `250000`, `500000`).
 * @param cr          Coding rate denominator offset (`1`=4/5 .. `4`=4/8).
 * @param preamble    Preamble symbols (typically `8`).
 * @param crc_on      True when payload CRC is enabled.
 */
static inline uint32_t hal_rf_lora_toa_ms(
    uint16_t payload_len, uint8_t sf, uint32_t bw_hz, uint8_t cr, uint16_t preamble, bool crc_on) {
    if (sf < 5) {
        sf = 5;
    }
    if (sf > 12) {
        sf = 12;
    }
    if (bw_hz < 7800UL) {
        bw_hz = 125000UL;
    }
    if (cr < 1 || cr > 4) {
        cr = 1;
    }
    /* Symbol duration in microseconds: (2^SF * 1e6) / BW */
    uint64_t t_sym_us = ((1ULL << sf) * 1000000ULL) / (uint64_t)bw_hz;
    bool ldro = (t_sym_us >= 16000ULL);
    uint32_t sf_eff = (uint32_t)sf - (ldro ? 2u : 0u);
    int32_t num = 8 * (int32_t)payload_len - 4 * (int32_t)sf + 28 + (crc_on ? 16 : 0);
    int32_t den = 4 * (int32_t)sf_eff;
    int32_t blk = 0;
    if (num > 0 && den > 0) {
        blk = (num + den - 1) / den;
    }
    uint32_t payload_syms = 8u + (uint32_t)blk * (uint32_t)(cr + 4u);
    /* Preamble + 4.25 sync symbols -> use (preamble * 4 + 17) / 4 */
    uint64_t total_us = ((uint64_t)(preamble * 4u + 17u) * t_sym_us) / 4ULL +
                        (uint64_t)payload_syms * t_sym_us;
    uint32_t ms = (uint32_t)((total_us + 999ULL) / 1000ULL);
    return (ms == 0u) ? 1u : ms;
}

/** @brief Sum airtime used in the sliding 1-hour window ending at `now_ms`. */
static inline uint32_t hal_rf_reg_used_airtime_ms(const hal_rf_reg_state_t *st, uint32_t now_ms) {
    if (!st) {
        return 0;
    }
    uint32_t total = 0;
    for (uint16_t i = 0; i < st->hist_count; ++i) {
        uint32_t age = now_ms - st->history[i].ts_ms;
        if (age < HAL_RF_DUTY_WINDOW_MS) {
            total += st->history[i].toa_ms;
        }
    }
    return total;
}

/**
 * @brief Validate a proposed TX against regional band, power, and sliding duty-cycle limits.
 *
 * When approved, callers should follow up with @ref hal_rf_reg_record_tx once transmission starts.
 */
static inline bool hal_rf_reg_check_tx(
    const hal_rf_reg_state_t *st,
    uint32_t now_ms,
    uint32_t freq_hz,
    int8_t dbm,
    uint32_t toa_ms,
    uint32_t *out_cooldown_ms) {
    if (out_cooldown_ms) {
        *out_cooldown_ms = 0;
    }
    if (!st) {
        return false;
    }
    if (!hal_rf_reg_freq_allowed(st->region, freq_hz)) {
        return false;
    }
    if (dbm > hal_rf_reg_max_dbm(st->region, freq_hz)) {
        return false;
    }
    if (!st->enforce_duty) {
        return true;
    }
    /* US915/AU915 max single-packet dwell time 400 ms */
    if ((st->region == HAL_RF_REGION_US915 || st->region == HAL_RF_REGION_AU915) && toa_ms > 400UL) {
        return false;
    }
    uint32_t budget = hal_rf_reg_hourly_budget_ms(st->region, freq_hz);
    if (budget == 0UL) {
        return true;
    }
    uint32_t used = hal_rf_reg_used_airtime_ms(st, now_ms);
    if (used + toa_ms <= budget) {
        return true;
    }
    /* Estimate cooldown until oldest active record exits the 1-hour sliding window */
    if (out_cooldown_ms) {
        uint32_t oldest_age = 0;
        for (uint16_t i = 0; i < st->hist_count; ++i) {
            uint32_t age = now_ms - st->history[i].ts_ms;
            if (age < HAL_RF_DUTY_WINDOW_MS && age > oldest_age) {
                oldest_age = age;
            }
        }
        *out_cooldown_ms = (oldest_age < HAL_RF_DUTY_WINDOW_MS)
                               ? (HAL_RF_DUTY_WINDOW_MS - oldest_age)
                               : 1000UL;
    }
    return false;
}

/** @brief Record a started transmission's airtime into the sliding duty-cycle history. */
static inline void hal_rf_reg_record_tx(
    hal_rf_reg_state_t *st, uint32_t now_ms, uint32_t toa_ms) {
    if (!st || toa_ms == 0) {
        return;
    }
    st->history[st->hist_head].ts_ms = now_ms;
    st->history[st->hist_head].toa_ms = toa_ms;
    st->hist_head = (uint16_t)((st->hist_head + 1u) % HAL_RF_DUTY_SLOTS);
    if (st->hist_count < HAL_RF_DUTY_SLOTS) {
        st->hist_count++;
    }
}

#ifdef __cplusplus
}
#endif
