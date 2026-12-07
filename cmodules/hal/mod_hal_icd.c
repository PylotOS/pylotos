/**
 * @file mod_hal_icd.c
 * @brief Pure-C Remote In-Circuit Debugging (ICD) hardware primitives (`hal.gpio_*`, `hal.adc_read_mv`, `hal.tasks_info`).
 *
 * Provides non-intrusive, microsecond-latency physical hardware state inspection and
 * pin-guard-protected GPIO/ADC control across ESP32, ESP32-S3, ESP32-C3, and ESP32-C6:
 * - `hal.gpio_snapshot()`: Reads live input level, output latch, output-enable direction,
 *   and `hal_pin_guard` ownership (`system`, `expansion`, `app`, `free`) for every valid
 *   SoC GPIO without detaching SPI/I2C/LCD peripheral signals.
 * - `hal.gpio_mode(pin, mode, pull)`: Configures a non-system GPIO as input/output/open-drain.
 * - `hal.gpio_write(pin, level)`: Drives a non-system output GPIO high or low.
 * - `hal.adc_read_mv(pin)`: Reads calibrated millivolts from a non-system ADC-capable GPIO.
 * - `hal.tasks_info()`: Returns FreeRTOS task states, cores, priorities, and stack watermarks.
 */

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "driver/gpio.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal/gpio_ll.h"
#include "sdkconfig.h"
#include "soc/gpio_struct.h"
#include "soc/soc_caps.h"

#if defined(__has_include)
#if __has_include("esp_adc/adc_oneshot.h")
#include "esp_adc/adc_oneshot.h"
#define PYLOTOS_ICD_HAS_ADC 1
#endif
#if __has_include("esp_adc/adc_cali.h") && __has_include("esp_adc/adc_cali_scheme.h")
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#define PYLOTOS_ICD_HAS_ADC_CALI 1
#endif
#endif

#include "hal_board.h"
#include "hal_pin_guard.h"
#include "hal_wireless.h"
#include "py/mperrno.h"
#include "py/obj.h"
#include "py/runtime.h"

extern mp_obj_t hal_str(const char *s);
extern void hal_dict_put_cstr(mp_obj_t d, const char *key, mp_obj_t val);

/**
 * @brief Read raw 64-bit GPIO input, output-latch, and output-enable bitmasks non-intrusively.
 */
static void icd_read_gpio_masks(uint64_t *in_mask, uint64_t *out_mask, uint64_t *oe_mask) {
    uint64_t in_m = 0ULL;
    uint64_t out_m = 0ULL;
    uint64_t oe_m = 0ULL;

    int max_pin = SOC_GPIO_PIN_COUNT;
    if (max_pin > 64) {
        max_pin = 64;
    }

    for (int pin = 0; pin < max_pin; ++pin) {
        if (!GPIO_IS_VALID_GPIO((gpio_num_t)pin)) {
            continue;
        }
        uint64_t bit = 1ULL << (unsigned)pin;
        if (gpio_ll_get_level(&GPIO, (gpio_num_t)pin) != 0) {
            in_m |= bit;
        }
#if SOC_GPIO_PIN_COUNT > 32
        if (pin < 32) {
            if ((GPIO.out >> pin) & 1U) {
                out_m |= bit;
            }
            if ((GPIO.enable >> pin) & 1U) {
                oe_m |= bit;
            }
        } else {
            int hi = pin - 32;
            if ((GPIO.out1.val >> hi) & 1U) {
                out_m |= bit;
            }
            if ((GPIO.enable1.val >> hi) & 1U) {
                oe_m |= bit;
            }
        }
#else
        if ((GPIO.out.val >> pin) & 1U) {
            out_m |= bit;
        }
        if ((GPIO.enable.val >> pin) & 1U) {
            oe_m |= bit;
        }
#endif
    }

    *in_mask = in_m;
    *out_mask = out_m;
    *oe_mask = oe_m;
}

/**
 * @brief Validate that a GPIO number is valid and not permanently reserved by the OS HAL.
 */
static void icd_assert_writable_pin(int pin, bool require_output) {
    if (pin < 0 || pin >= SOC_GPIO_PIN_COUNT || !GPIO_IS_VALID_GPIO((gpio_num_t)pin)) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid GPIO number"));
    }
    if (require_output && !GPIO_IS_VALID_OUTPUT_GPIO((gpio_num_t)pin)) {
        mp_raise_ValueError(MP_ERROR_TEXT("GPIO is input-only on this SoC"));
    }
    hal_pin_guard_t *g = hal_wireless_pin_guard();
    if (g != NULL && (g->system_mask & hal_gpio_bit(pin)) != 0ULL) {
        mp_raise_ValueError(MP_ERROR_TEXT("GPIO is system-reserved by hal_pin_guard"));
    }
}

/**
 * @brief Return a full non-intrusive GPIO snapshot and `hal_pin_guard` ownership map.
 *
 * Python signature: `hal.gpio_snapshot() -> dict`
 */
static mp_obj_t hal_py_gpio_snapshot(void) {
    uint64_t in_m = 0ULL;
    uint64_t out_m = 0ULL;
    uint64_t oe_m = 0ULL;
    icd_read_gpio_masks(&in_m, &out_m, &oe_m);

    hal_pin_guard_t *g = hal_wireless_pin_guard();
    uint64_t sys_m = g ? g->system_mask : 0ULL;
    uint64_t exp_m = g ? g->allowed_exp_mask : 0ULL;
    uint64_t app_m = g ? hal_pin_guard_app_mask(g) : 0ULL;

    mp_obj_t d = mp_obj_new_dict(14);
    hal_dict_put_cstr(d, "max_gpio", mp_obj_new_int(SOC_GPIO_PIN_COUNT));
    hal_dict_put_cstr(d, "in_mask_lo", mp_obj_new_int_from_uint((uint32_t)(in_m & 0xFFFFFFFFULL)));
    hal_dict_put_cstr(d, "in_mask_hi", mp_obj_new_int_from_uint((uint32_t)(in_m >> 32)));
    hal_dict_put_cstr(d, "out_mask_lo", mp_obj_new_int_from_uint((uint32_t)(out_m & 0xFFFFFFFFULL)));
    hal_dict_put_cstr(d, "out_mask_hi", mp_obj_new_int_from_uint((uint32_t)(out_m >> 32)));
    hal_dict_put_cstr(d, "oe_mask_lo", mp_obj_new_int_from_uint((uint32_t)(oe_m & 0xFFFFFFFFULL)));
    hal_dict_put_cstr(d, "oe_mask_hi", mp_obj_new_int_from_uint((uint32_t)(oe_m >> 32)));
    hal_dict_put_cstr(d, "system_mask_lo", mp_obj_new_int_from_uint((uint32_t)(sys_m & 0xFFFFFFFFULL)));
    hal_dict_put_cstr(d, "system_mask_hi", mp_obj_new_int_from_uint((uint32_t)(sys_m >> 32)));
    hal_dict_put_cstr(d, "exp_mask_lo", mp_obj_new_int_from_uint((uint32_t)(exp_m & 0xFFFFFFFFULL)));
    hal_dict_put_cstr(d, "exp_mask_hi", mp_obj_new_int_from_uint((uint32_t)(exp_m >> 32)));
    hal_dict_put_cstr(d, "app_mask_lo", mp_obj_new_int_from_uint((uint32_t)(app_m & 0xFFFFFFFFULL)));
    hal_dict_put_cstr(d, "app_mask_hi", mp_obj_new_int_from_uint((uint32_t)(app_m >> 32)));

    mp_obj_t pins = mp_obj_new_list(0, NULL);
    int max_pin = SOC_GPIO_PIN_COUNT > 64 ? 64 : SOC_GPIO_PIN_COUNT;
    for (int pin = 0; pin < max_pin; ++pin) {
        if (!GPIO_IS_VALID_GPIO((gpio_num_t)pin)) {
            continue;
        }
        uint64_t bit = 1ULL << (unsigned)pin;
        const char *owner = "free";
        if (sys_m & bit) {
            owner = "system";
        } else if (app_m & bit) {
            owner = "app";
        } else if (exp_m & bit) {
            owner = "expansion";
        }

        mp_obj_t item = mp_obj_new_dict(6);
        hal_dict_put_cstr(item, "pin", mp_obj_new_int(pin));
        hal_dict_put_cstr(item, "level", mp_obj_new_int((in_m & bit) ? 1 : 0));
        hal_dict_put_cstr(item, "out", mp_obj_new_int((out_m & bit) ? 1 : 0));
        hal_dict_put_cstr(item, "dir", hal_str((oe_m & bit) ? "out" : "in"));
        hal_dict_put_cstr(item, "owner", hal_str(owner));
        hal_dict_put_cstr(item, "output_capable", mp_obj_new_bool(GPIO_IS_VALID_OUTPUT_GPIO((gpio_num_t)pin)));
        mp_obj_list_append(pins, item);
    }
    hal_dict_put_cstr(d, "pins", pins);
    return d;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_gpio_snapshot_obj, hal_py_gpio_snapshot);

/**
 * @brief Configure direction and pull resistors on a non-system GPIO pin.
 *
 * Python signature: `hal.gpio_mode(pin, mode="in", pull="none") -> bool`
 */
static mp_obj_t hal_py_gpio_mode(size_t n_args, const mp_obj_t *args) {
    int pin = mp_obj_get_int(args[0]);
    const char *mode_s = (n_args >= 2) ? mp_obj_str_get_str(args[1]) : "in";
    const char *pull_s = (n_args >= 3) ? mp_obj_str_get_str(args[2]) : "none";

    gpio_mode_t mode = GPIO_MODE_INPUT;
    bool need_out = false;
    if (strcmp(mode_s, "out") == 0) {
        mode = GPIO_MODE_INPUT_OUTPUT;
        need_out = true;
    } else if (strcmp(mode_s, "od") == 0 || strcmp(mode_s, "open_drain") == 0) {
        mode = GPIO_MODE_INPUT_OUTPUT_OD;
        need_out = true;
    } else if (strcmp(mode_s, "in") != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("mode must be 'in', 'out', or 'od'"));
    }

    icd_assert_writable_pin(pin, need_out);

    gpio_config_t cfg = {
        .pin_bit_mask = 1ULL << (unsigned)pin,
        .mode = mode,
        .pull_up_en = (strcmp(pull_s, "up") == 0) ? GPIO_PULLUP_ENABLE : GPIO_PULLUP_DISABLE,
        .pull_down_en = (strcmp(pull_s, "down") == 0) ? GPIO_PULLDOWN_ENABLE : GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    esp_err_t err = gpio_config(&cfg);
    return mp_obj_new_bool(err == ESP_OK);
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_gpio_mode_obj, 1, 3, hal_py_gpio_mode);

/**
 * @brief Drive a non-system output GPIO pin high or low.
 *
 * Python signature: `hal.gpio_write(pin, level) -> bool`
 */
static mp_obj_t hal_py_gpio_write(mp_obj_t pin_obj, mp_obj_t level_obj) {
    int pin = mp_obj_get_int(pin_obj);
    int level = mp_obj_is_true(level_obj) ? 1 : 0;
    icd_assert_writable_pin(pin, true);
    esp_err_t err = gpio_set_level((gpio_num_t)pin, (uint32_t)level);
    return mp_obj_new_bool(err == ESP_OK);
}
MP_DEFINE_CONST_FUN_OBJ_2(hal_py_gpio_write_obj, hal_py_gpio_write);

/**
 * @brief Perform a one-shot calibrated ADC reading (in millivolts) on a non-system GPIO.
 *
 * Python signature: `hal.adc_read_mv(pin) -> int`
 */
static mp_obj_t hal_py_adc_read_mv(mp_obj_t pin_obj) {
    int pin = mp_obj_get_int(pin_obj);
    icd_assert_writable_pin(pin, false);
#if defined(PYLOTOS_ICD_HAS_ADC)
    adc_unit_t unit = ADC_UNIT_1;
    adc_channel_t chan = ADC_CHANNEL_0;
    if (adc_oneshot_io_to_channel(pin, &unit, &chan) != ESP_OK) {
        mp_raise_ValueError(MP_ERROR_TEXT("GPIO is not ADC-capable"));
    }

    adc_oneshot_unit_handle_t handle = NULL;
    adc_oneshot_unit_init_cfg_t unit_cfg = {
        .unit_id = unit,
        .ulp_mode = ADC_ULP_MODE_DISABLE,
    };
    if (adc_oneshot_new_unit(&unit_cfg, &handle) != ESP_OK) {
        mp_raise_OSError(MP_EBUSY);
    }

    adc_oneshot_chan_cfg_t chan_cfg = {
        .atten = ADC_ATTEN_DB_12,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    int raw = 0;
    esp_err_t err = adc_oneshot_config_channel(handle, chan, &chan_cfg);
    if (err == ESP_OK) {
        err = adc_oneshot_read(handle, chan, &raw);
    }
    adc_oneshot_del_unit(handle);
    if (err != ESP_OK) {
        mp_raise_OSError(MP_EIO);
    }

    int mv = (raw * 3300) / 4095;
#if defined(PYLOTOS_ICD_HAS_ADC_CALI)
    adc_cali_handle_t cali = NULL;
    bool calibrated = false;
#if ADC_CALI_SCHEME_CURVE_FITTING_SUPPORTED
    adc_cali_curve_fitting_config_t cali_cfg = {
        .unit_id = unit,
        .chan = chan,
        .atten = ADC_ATTEN_DB_12,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    if (adc_cali_create_scheme_curve_fitting(&cali_cfg, &cali) == ESP_OK) {
        calibrated = true;
    }
#elif ADC_CALI_SCHEME_LINE_FITTING_SUPPORTED
    adc_cali_line_fitting_config_t cali_cfg = {
        .unit_id = unit,
        .atten = ADC_ATTEN_DB_12,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    if (adc_cali_create_scheme_line_fitting(&cali_cfg, &cali) == ESP_OK) {
        calibrated = true;
    }
#endif
    if (calibrated && cali != NULL) {
        int cali_mv = 0;
        if (adc_cali_raw_to_voltage(cali, raw, &cali_mv) == ESP_OK) {
            mv = cali_mv;
        }
#if ADC_CALI_SCHEME_CURVE_FITTING_SUPPORTED
        adc_cali_delete_scheme_curve_fitting(cali);
#elif ADC_CALI_SCHEME_LINE_FITTING_SUPPORTED
        adc_cali_delete_scheme_line_fitting(cali);
#endif
    }
#endif
    return mp_obj_new_int(mv);
#else
    mp_raise_OSError(MP_ENODEV);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_1(hal_py_adc_read_mv_obj, hal_py_adc_read_mv);

/**
 * @brief Return FreeRTOS task diagnostics (name, core, priority, state, stack watermark).
 *
 * Python signature: `hal.tasks_info() -> list[dict]`
 */
static mp_obj_t hal_py_tasks_info(void) {
    mp_obj_t out = mp_obj_new_list(0, NULL);
#if defined(configUSE_TRACE_FACILITY) && (configUSE_TRACE_FACILITY == 1)
    UBaseType_t n_tasks = uxTaskGetNumberOfTasks();
    if (n_tasks > 32) {
        n_tasks = 32;
    }
    TaskStatus_t *statuses = (TaskStatus_t *)m_new(TaskStatus_t, n_tasks);
    uint32_t total_runtime = 0;
    UBaseType_t got = uxTaskGetSystemState(statuses, n_tasks, &total_runtime);
    for (UBaseType_t i = 0; i < got; ++i) {
        const TaskStatus_t *t = &statuses[i];
        const char *st_s = "unknown";
        switch (t->eCurrentState) {
            case eRunning:   st_s = "running"; break;
            case eReady:     st_s = "ready"; break;
            case eBlocked:   st_s = "blocked"; break;
            case eSuspended: st_s = "suspended"; break;
            case eDeleted:   st_s = "deleted"; break;
            default:         break;
        }
        mp_obj_t item = mp_obj_new_dict(6);
        hal_dict_put_cstr(item, "name", hal_str(t->pcTaskName ? t->pcTaskName : ""));
        hal_dict_put_cstr(item, "state", hal_str(st_s));
        hal_dict_put_cstr(item, "prio", mp_obj_new_int((mp_int_t)t->uxCurrentPriority));
        hal_dict_put_cstr(item, "stack_hwm_bytes", mp_obj_new_int((mp_int_t)(t->usStackHighWaterMark * sizeof(StackType_t))));
#if defined(configTASKLIST_INCLUDE_COREID) && (configTASKLIST_INCLUDE_COREID == 1)
        hal_dict_put_cstr(item, "core", mp_obj_new_int((mp_int_t)t->xCoreID));
#else
        hal_dict_put_cstr(item, "core", mp_obj_new_int(-1));
#endif
        hal_dict_put_cstr(item, "runtime", mp_obj_new_int_from_uint(t->ulRunTimeCounter));
        mp_obj_list_append(out, item);
    }
    m_del(TaskStatus_t, statuses, n_tasks);
#else
    TaskHandle_t cur = xTaskGetCurrentTaskHandle();
    mp_obj_t item = mp_obj_new_dict(6);
    hal_dict_put_cstr(item, "name", hal_str(cur ? pcTaskGetName(cur) : "mp_task"));
    hal_dict_put_cstr(item, "state", hal_str("running"));
    hal_dict_put_cstr(item, "prio", mp_obj_new_int(cur ? (mp_int_t)uxTaskPriorityGet(cur) : 1));
    hal_dict_put_cstr(item, "stack_hwm_bytes", mp_obj_new_int(cur ? (mp_int_t)(uxTaskGetStackHighWaterMark(cur) * sizeof(StackType_t)) : 0));
    hal_dict_put_cstr(item, "core", mp_obj_new_int((mp_int_t)xPortGetCoreID()));
    hal_dict_put_cstr(item, "runtime", mp_obj_new_int(0));
    mp_obj_list_append(out, item);
#endif
    return out;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_tasks_info_obj, hal_py_tasks_info);
