/**
 * @file mod_hal.c
 * @brief MicroPython C module (`import hal`) bridging Python to PylotOS's C HAL.
 *
 * Exposes a uniform, board-independent Python API across all supported ESP32 targets:
 * - `hal.board_info()` -> Static & runtime-probed board metadata dictionary.
 * - `hal.has_cap(name)` -> Fast capability check (e.g., `hal.has_cap("display")`).
 * - `hal.describe()` -> Full machine-readable snapshot (board, memory, PSRAM, OTA slot)
 *   used by IDEs, remote dev bridges, and AI coding agents.
 *
 * Note on MicroPython QSTRs:
 * All `MP_QSTR_*` identifiers referenced below are automatically extracted by
 * MicroPython's build-time QSTR scanner (`py/mkrules.cmake`) from `USER_C_MODULES`.
 */

#include <string.h>

#include "esp_ota_ops.h"
#include "esp_system.h"
#include "sdkconfig.h"
#if CONFIG_SPIRAM
#include "esp_psram.h"
#endif

#include "hal_board.h"
#include "py/obj.h"
#include "py/runtime.h"

#ifndef PYLOTOS_VERSION
#define PYLOTOS_VERSION "0.1.0-dev"
#endif

/** Mapping entry between a C capability bitmask flag and its Python string name. */
typedef struct {
    hal_cap_flags_t flag;
    const char *name;
} cap_entry_t;

static const cap_entry_t s_cap_table[] = {
    { HAL_CAP_DISPLAY,  "display"  },
    { HAL_CAP_TOUCH,    "touch"    },
    { HAL_CAP_KEYBOARD, "keyboard" },
    { HAL_CAP_SDCARD,   "sdcard"   },
    { HAL_CAP_BATTERY,  "battery"  },
    { HAL_CAP_IMU,      "imu"      },
    { HAL_CAP_RTC,      "rtc"      },
    { HAL_CAP_AUDIO,    "audio"    },
    { HAL_CAP_PSRAM,    "psram"    },
    { HAL_CAP_WIFI,     "wifi"     },
    { HAL_CAP_BLE,      "ble"      },
};

/**
 * @brief Convert a @ref hal_cap_flags_t bitmask into a Python `list[str]`.
 * @param caps Bitmask from @ref hal_board_desc_t::capabilities.
 * @return Newly allocated MicroPython list of capability names.
 */
static mp_obj_t caps_to_py_list(uint32_t caps) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (size_t i = 0; i < sizeof(s_cap_table) / sizeof(s_cap_table[0]); ++i) {
        if ((caps & s_cap_table[i].flag) != 0) {
            mp_obj_list_append(
                list, mp_obj_new_str(s_cap_table[i].name, strlen(s_cap_table[i].name)));
        }
    }
    return list;
}

/**
 * @brief Python binding: `hal.board_info() -> dict`
 *
 * Returns a dictionary with `board_id`, `board_name`, `chip`, `hw_revision`,
 * `kernel_version`, and `caps`.
 */
static mp_obj_t hal_py_board_info(void) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    mp_obj_t d = mp_obj_new_dict(6);
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_board_id),
        mp_obj_new_str(desc->board_id, strlen(desc->board_id)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_board_name),
        mp_obj_new_str(desc->board_name, strlen(desc->board_name)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_chip),
        mp_obj_new_str(desc->chip_name, strlen(desc->chip_name)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_hw_revision),
        mp_obj_new_str(desc->hw_revision, strlen(desc->hw_revision)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_kernel_version),
        mp_obj_new_str(PYLOTOS_VERSION, strlen(PYLOTOS_VERSION)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_caps), caps_to_py_list(desc->capabilities));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_board_info_obj, hal_py_board_info);

/**
 * @brief Python binding: `hal.has_cap(name: str) -> bool`
 *
 * Checks whether the active board advertises the requested hardware capability.
 */
static mp_obj_t hal_py_has_cap(mp_obj_t cap_obj) {
    const char *cap_name = mp_obj_str_get_str(cap_obj);
    const hal_board_desc_t *desc = hal_board_get_desc();
    for (size_t i = 0; i < sizeof(s_cap_table) / sizeof(s_cap_table[0]); ++i) {
        if (strcmp(cap_name, s_cap_table[i].name) == 0) {
            return mp_obj_new_bool((desc->capabilities & s_cap_table[i].flag) != 0);
        }
    }
    return mp_const_false;
}
static MP_DEFINE_CONST_FUN_OBJ_1(hal_py_has_cap_obj, hal_py_has_cap);

/**
 * @brief Python binding: `hal.describe() -> dict`
 *
 * Produces a structured, JSON-serializable snapshot of the running board, live
 * memory counters (heap + PSRAM), and active OTA slot/rollback state.
 */
static mp_obj_t hal_py_describe(void) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t ota_state = ESP_OTA_IMG_UNDEFINED;
    bool rollback_pending = false;

    /* If we booted into a freshly flashed OTA slot for the first time, ESP-IDF
     * marks it PENDING_VERIFY until `sys_ota.confirm_boot()` is called. */
    if (running != NULL && esp_ota_get_state_partition(running, &ota_state) == ESP_OK) {
        rollback_pending = (ota_state == ESP_OTA_IMG_PENDING_VERIFY);
    }

    mp_obj_t root = mp_obj_new_dict(8);
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_kernel_version),
        mp_obj_new_str(PYLOTOS_VERSION, strlen(PYLOTOS_VERSION)));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_api_version), MP_OBJ_NEW_SMALL_INT(1));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_board_id),
        mp_obj_new_str(desc->board_id, strlen(desc->board_id)));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_hw_revision),
        mp_obj_new_str(desc->hw_revision, strlen(desc->hw_revision)));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_chip),
        mp_obj_new_str(desc->chip_name, strlen(desc->chip_name)));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_caps), caps_to_py_list(desc->capabilities));

    /* Live memory telemetry (ESP-IDF heap + external PSRAM when present). */
    mp_obj_t mem = mp_obj_new_dict(2);
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_heap_free_bytes),
        mp_obj_new_int_from_uint(esp_get_free_heap_size()));
    size_t psram_bytes = 0;
#if CONFIG_SPIRAM
    if (esp_psram_is_initialized()) {
        psram_bytes = esp_psram_get_size();
    }
#endif
    mp_obj_dict_store(mem, MP_OBJ_NEW_QSTR(MP_QSTR_psram_bytes),
        mp_obj_new_int_from_uint((mp_uint_t)psram_bytes));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_memory), mem);

    /* Active OTA partition summary. */
    mp_obj_t ota = mp_obj_new_dict(2);
    const char *slot = (running != NULL) ? running->label : "unknown";
    mp_obj_dict_store(ota, MP_OBJ_NEW_QSTR(MP_QSTR_running_slot),
        mp_obj_new_str(slot, strlen(slot)));
    mp_obj_dict_store(ota, MP_OBJ_NEW_QSTR(MP_QSTR_rollback_pending),
        mp_obj_new_bool(rollback_pending));
    mp_obj_dict_store(root, MP_OBJ_NEW_QSTR(MP_QSTR_ota), ota);

    return root;
}
static MP_DEFINE_CONST_FUN_OBJ_0(hal_py_describe_obj, hal_py_describe);

/* Module symbol table exposed to `import hal`. */
static const mp_rom_map_elem_t hal_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),   MP_ROM_QSTR(MP_QSTR_hal) },
    { MP_ROM_QSTR(MP_QSTR_board_info), MP_ROM_PTR(&hal_py_board_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_has_cap),    MP_ROM_PTR(&hal_py_has_cap_obj) },
    { MP_ROM_QSTR(MP_QSTR_describe),   MP_ROM_PTR(&hal_py_describe_obj) },
};
static MP_DEFINE_CONST_DICT(hal_module_globals, hal_module_globals_table);

const mp_obj_module_t mp_module_hal = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_module_globals,
};

/* Register `hal` as a built-in MicroPython module. */
MP_REGISTER_MODULE(MP_QSTR_hal, mp_module_hal);
