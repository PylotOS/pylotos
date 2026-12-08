/**
 * @file hal_pin_guard.h
 * @brief Portable C11 GPIO reservation & collision guard for runtime `attach()` expansion modules.
 *
 * Prevents user-space runtime `attach()` calls from ever hijacking SPI Flash/PSRAM, USB D+/D-,
 * display SPI, PMIC, keyboard matrix, or `POWER_HOLD` GPIOs, and tracks app-owned pins per
 * slot so soft-reset / `stop_app()` deterministically releases them.
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HAL_PIN_GUARD_MAX_SLOTS      16
#define HAL_PIN_GUARD_MAX_GPIO       64

/* Non-overlapping slot partition across wireless dynamic pool & wired fixed slots:
 *   [0 .. HAL_PIN_GUARD_WIRELESS_SLOTS - 1] : dynamic wireless devices (RF/NFC/ESP-NOW/etc.)
 *   HAL_PIN_GUARD_CAN_SLOT                  : dedicated hal.can slot
 *   HAL_PIN_GUARD_RS485_SLOT                : dedicated hal.rs485 slot
 */
#define HAL_PIN_GUARD_WIRELESS_SLOTS 8
#define HAL_PIN_GUARD_DISPLAY_SLOT   (HAL_PIN_GUARD_MAX_SLOTS - 3)
#define HAL_PIN_GUARD_CAN_SLOT       (HAL_PIN_GUARD_MAX_SLOTS - 2)
#define HAL_PIN_GUARD_RS485_SLOT     (HAL_PIN_GUARD_MAX_SLOTS - 1)

#if defined(__STDC_VERSION__) && __STDC_VERSION__ >= 201112L
_Static_assert(HAL_PIN_GUARD_WIRELESS_SLOTS <= HAL_PIN_GUARD_DISPLAY_SLOT,
               "wireless pin-guard pool overlaps display slot");
_Static_assert(HAL_PIN_GUARD_DISPLAY_SLOT < HAL_PIN_GUARD_CAN_SLOT &&
                   HAL_PIN_GUARD_CAN_SLOT < HAL_PIN_GUARD_RS485_SLOT &&
                   HAL_PIN_GUARD_RS485_SLOT < HAL_PIN_GUARD_MAX_SLOTS,
               "wired/display pin-guard slots out of bounds");
#endif

/** @brief Bitmask helper for a single GPIO (`gpio < 0` or `>= 64` evaluates to `0`). */
static inline uint64_t hal_gpio_bit(int gpio) {
    if (gpio < 0 || gpio >= HAL_PIN_GUARD_MAX_GPIO) {
        return 0ULL;
    }
    return (1ULL << (unsigned)gpio);
}

/** @brief Tracks immutable system-reserved GPIOs and dynamic app-claimed GPIOs. */
typedef struct {
    uint64_t system_mask;                        /**< Board-reserved pins (cannot be claimed) */
    uint64_t allowed_exp_mask;                   /**< Union of pins declared in expansion_ports */
    uint64_t app_slot_masks[HAL_PIN_GUARD_MAX_SLOTS]; /**< Active runtime `attach` pins per slot */
} hal_pin_guard_t;

/** @brief Initialize pin guard with system-reserved and optional allowed-expansion pin masks. */
static inline void hal_pin_guard_init(
    hal_pin_guard_t *g, uint64_t system_mask, uint64_t allowed_exp_mask) {
    if (!g) {
        return;
    }
    memset(g, 0, sizeof(*g));
    g->system_mask = system_mask;
    g->allowed_exp_mask = allowed_exp_mask & ~system_mask;
}

/** @brief Mark additional GPIOs as permanently system-reserved (e.g. onboard display/PMIC/SD). */
static inline void hal_pin_guard_reserve_system(hal_pin_guard_t *g, uint64_t mask) {
    if (!g) {
        return;
    }
    g->system_mask |= mask;
    g->allowed_exp_mask &= ~mask;
}

/** @brief Register GPIOs belonging to a declared `board.json` expansion port. */
static inline void hal_pin_guard_allow_expansion(hal_pin_guard_t *g, uint64_t mask) {
    if (!g) {
        return;
    }
    g->allowed_exp_mask |= (mask & ~g->system_mask);
}

/** @brief Return union of all currently claimed app-level pins across every active slot. */
static inline uint64_t hal_pin_guard_app_mask(const hal_pin_guard_t *g) {
    if (!g) {
        return 0ULL;
    }
    uint64_t m = 0ULL;
    for (int i = 0; i < HAL_PIN_GUARD_MAX_SLOTS; ++i) {
        m |= g->app_slot_masks[i];
    }
    return m;
}

/**
 * @brief Attempt to claim `req_mask` for runtime slot `slot_id`.
 *
 * @param g            Pin guard instance.
 * @param slot_id      Registry slot index (`0 .. HAL_PIN_GUARD_MAX_SLOTS - 1`).
 * @param req_mask     Bitmask of requested GPIOs.
 * @param strict_ports When true, every requested pin must also be in `allowed_exp_mask`.
 * @return `true` if claim succeeded, `false` on any system/app collision (`EBUSY`).
 */
static inline bool hal_pin_guard_claim(
    hal_pin_guard_t *g, int slot_id, uint64_t req_mask, bool strict_ports) {
    if (!g || slot_id < 0 || slot_id >= HAL_PIN_GUARD_MAX_SLOTS) {
        return false;
    }
    if (req_mask == 0ULL) {
        return true;
    }
    if ((req_mask & g->system_mask) != 0ULL) {
        return false;
    }
    if (strict_ports && g->allowed_exp_mask != 0ULL && ((req_mask & ~g->allowed_exp_mask) != 0ULL)) {
        return false;
    }
    uint64_t other_app = hal_pin_guard_app_mask(g) & ~g->app_slot_masks[slot_id];
    if ((req_mask & other_app) != 0ULL) {
        return false;
    }
    g->app_slot_masks[slot_id] |= req_mask;
    return true;
}

/** @brief Release all pins claimed by a single runtime slot. */
static inline void hal_pin_guard_release(hal_pin_guard_t *g, int slot_id) {
    if (!g || slot_id < 0 || slot_id >= HAL_PIN_GUARD_MAX_SLOTS) {
        return;
    }
    g->app_slot_masks[slot_id] = 0ULL;
}

/** @brief Deterministically release every app-level pin claim (soft-reset / `stop_app`). */
static inline void hal_pin_guard_release_all_app(hal_pin_guard_t *g) {
    if (!g) {
        return;
    }
    memset(g->app_slot_masks, 0, sizeof(g->app_slot_masks));
}

#ifdef __cplusplus
}
#endif
