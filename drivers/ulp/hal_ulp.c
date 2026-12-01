/**
 * @file hal_ulp.c
 * @brief ULP-RISC-V (ESP32-S3) & ULP LP-Core (ESP32-C6) coprocessor loader and RTC shared memory bridge.
 */

#include "hal_ulp.h"

#include <string.h>
#include "esp_attr.h"
#include "esp_sleep.h"
#include "sdkconfig.h"

#if PYLOTOS_ENABLE_ULP
#if CONFIG_IDF_TARGET_ESP32S3 && CONFIG_ULP_COPROC_TYPE_RISCV && __has_include("ulp_riscv.h")
#include "ulp_riscv.h"
#define PYLOTOS_HAS_ULP_RISCV 1
#elif CONFIG_IDF_TARGET_ESP32C6 && CONFIG_ULP_COPROC_TYPE_LP_CORE && __has_include("ulp_lp_core.h")
#include "ulp_lp_core.h"
#define PYLOTOS_HAS_LP_CORE 1
#endif
#endif

static RTC_DATA_ATTR uint32_t s_ulp_shared[HAL_ULP_SHARED_WORDS];
static size_t s_loaded_bytes = 0;
static uint32_t s_period_us = 0;
static bool s_ulp_running = false;

void hal_ulp_get_info(hal_ulp_info_t *out) {
    if (!out) {
        return;
    }
    memset(out, 0, sizeof(*out));
#if CONFIG_IDF_TARGET_ESP32S3
    out->supported = true;
    out->arch = "ulp_riscv";
#elif CONFIG_IDF_TARGET_ESP32C6
    out->supported = true;
    out->arch = "lp_core";
#else
    out->supported = false;
    out->arch = "none";
#endif
#if PYLOTOS_HAS_ULP_RISCV || PYLOTOS_HAS_LP_CORE
    out->enabled = true;
#else
    out->enabled = false;
#endif
    out->running = s_ulp_running;
    out->loaded_bytes = s_loaded_bytes;
    out->period_us = s_period_us;
}

esp_err_t hal_ulp_load(const uint8_t *bin, size_t len) {
    if (!bin || len == 0) {
        return ESP_ERR_INVALID_ARG;
    }
#if PYLOTOS_HAS_ULP_RISCV
    esp_err_t err = ulp_riscv_load_binary(bin, len);
    if (err == ESP_OK) {
        s_loaded_bytes = len;
    }
    return err;
#elif PYLOTOS_HAS_LP_CORE
    esp_err_t err = ulp_lp_core_load_binary(bin, len);
    if (err == ESP_OK) {
        s_loaded_bytes = len;
    }
    return err;
#else
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_ulp_run(uint32_t period_us, bool enable_deep_sleep_wake) {
    if (s_loaded_bytes == 0) {
        return ESP_ERR_INVALID_STATE;
    }
#if PYLOTOS_HAS_ULP_RISCV
    if (period_us > 0) {
        (void)ulp_set_wakeup_period(0, period_us);
    }
    if (enable_deep_sleep_wake) {
        (void)esp_sleep_enable_ulp_wakeup();
    }
    esp_err_t err = ulp_riscv_run();
    if (err == ESP_OK) {
        s_period_us = period_us;
        s_ulp_running = true;
    }
    return err;
#elif PYLOTOS_HAS_LP_CORE
    ulp_lp_core_cfg_t cfg = {
        .wakeup_source = ULP_LP_CORE_WAKEUP_SOURCE_LP_TIMER,
        .lp_timer_sleep_duration_us = (period_us > 0) ? period_us : 1000000u,
    };
    if (enable_deep_sleep_wake) {
        (void)esp_sleep_enable_ulp_wakeup();
    }
    esp_err_t err = ulp_lp_core_run(&cfg);
    if (err == ESP_OK) {
        s_period_us = cfg.lp_timer_sleep_duration_us;
        s_ulp_running = true;
    }
    return err;
#else
    (void)period_us;
    (void)enable_deep_sleep_wake;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_ulp_stop(void) {
#if PYLOTOS_HAS_ULP_RISCV
    ulp_riscv_timer_stop();
    ulp_riscv_halt();
#elif PYLOTOS_HAS_LP_CORE
    ulp_lp_core_stop();
#endif
    s_ulp_running = false;
    return ESP_OK;
}

esp_err_t hal_ulp_write_shared(uint32_t index, uint32_t value) {
    if (index >= HAL_ULP_SHARED_WORDS) {
        return ESP_ERR_INVALID_ARG;
    }
    s_ulp_shared[index] = value;
    return ESP_OK;
}

esp_err_t hal_ulp_read_shared(uint32_t index, uint32_t *out_value) {
    if (index >= HAL_ULP_SHARED_WORDS || !out_value) {
        return ESP_ERR_INVALID_ARG;
    }
    *out_value = s_ulp_shared[index];
    return ESP_OK;
}
