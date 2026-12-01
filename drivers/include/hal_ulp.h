/**
 * @file hal_ulp.h
 * @brief ULP-RISC-V (ESP32-S3) & ULP LP-Core (ESP32-C6) coprocessor loader and RTC shared RAM API.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

#define HAL_ULP_SHARED_WORDS 16

typedef struct {
    bool supported;      /**< True on targets with ULP-RISC-V (S3) or LP-Core (C6) */
    bool enabled;        /**< True when compiled with `PYLOTOS_ENABLE_ULP=1` */
    bool running;        /**< True after `hal_ulp_run()` succeeded */
    const char *arch;    /**< "ulp_riscv", "lp_core", or "none" */
    size_t loaded_bytes; /**< Size of last loaded coprocessor binary */
    uint32_t period_us;  /**< Configured wakeup timer period in microseconds */
} hal_ulp_info_t;

void hal_ulp_get_info(hal_ulp_info_t *out);
esp_err_t hal_ulp_load(const uint8_t *bin, size_t len);
esp_err_t hal_ulp_run(uint32_t period_us, bool enable_deep_sleep_wake);
esp_err_t hal_ulp_stop(void);
esp_err_t hal_ulp_write_shared(uint32_t index, uint32_t value);
esp_err_t hal_ulp_read_shared(uint32_t index, uint32_t *out_value);

#ifdef __cplusplus
}
#endif
