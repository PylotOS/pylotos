/**
 * @file mod_sys_ota.c
 * @brief Native C Over-The-Air (OTA) module (`import sys_ota`) built on ESP-IDF.
 *
 * Why implement OTA in C instead of pure Python?
 * - GitHub Releases asset URLs always respond with an HTTP 302 redirect to
 *   `objects.githubusercontent.com` (long pre-signed URLs). ESP-IDF's
 *   `esp_http_client` + `esp_https_ota` handles redirects and TLS chunking natively
 *   without fragmenting the MicroPython heap.
 * - `esp_crt_bundle` embeds Mozilla's full root CA bundle, so GitHub CA rotations
 *   never break devices deployed in the field.
 * - `esp_ota_ops` integrates directly with the ESP32 bootloader's hardware rollback
 *   mechanism (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y`).
 *
 * Phase 1 provides live partition inspection (`status`), boot confirmation
 * (`confirm_boot`), and manual rollback (`rollback`). Full streaming HTTPS + SHA-256
 * flashing (`flash_url`) lands in Phase 4.
 */

#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_https_ota.h"
#include "esp_ota_ops.h"

#include "py/obj.h"
#include "py/runtime.h"

/**
 * @brief Convert an ESP-IDF OTA image state enum into a stable Python string.
 * @param state Value returned by `esp_ota_get_state_partition()`.
 * @return Lowercase ASCII state label.
 */
static const char *ota_state_str(esp_ota_img_states_t state) {
    switch (state) {
        case ESP_OTA_IMG_NEW:
            return "new";
        case ESP_OTA_IMG_PENDING_VERIFY:
            return "pending_verify";
        case ESP_OTA_IMG_VALID:
            return "valid";
        case ESP_OTA_IMG_INVALID:
            return "invalid";
        case ESP_OTA_IMG_ABORTED:
            return "aborted";
        default:
            return "undefined";
    }
}

/**
 * @brief Python binding: `sys_ota.status() -> dict`
 *
 * Queries the ESP-IDF partition table and `otadata` slot state to report:
 * - `running_slot`: Partition currently executing (`ota_0` or `ota_1`).
 * - `boot_slot`: Partition selected for the next reboot.
 * - `next_slot`: Inactive OTA slot that will receive the next firmware write.
 * - `state`: Current image verification state string.
 * - `rollback_pending`: True if the bootloader expects `confirm_boot()` before reset.
 */
static mp_obj_t sys_ota_status(void) {
    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *boot = esp_ota_get_boot_partition();
    const esp_partition_t *next = esp_ota_get_next_update_partition(NULL);

    esp_ota_img_states_t state = ESP_OTA_IMG_UNDEFINED;
    if (running != NULL) {
        (void)esp_ota_get_state_partition(running, &state);
    }

    const char *run_lbl = (running != NULL) ? running->label : "none";
    const char *boot_lbl = (boot != NULL) ? boot->label : "none";
    const char *next_lbl = (next != NULL) ? next->label : "none";
    const char *st_str = ota_state_str(state);

    mp_obj_t d = mp_obj_new_dict(5);
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_running_slot),
        mp_obj_new_str(run_lbl, strlen(run_lbl)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_boot_slot),
        mp_obj_new_str(boot_lbl, strlen(boot_lbl)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_next_slot),
        mp_obj_new_str(next_lbl, strlen(next_lbl)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_state),
        mp_obj_new_str(st_str, strlen(st_str)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_rollback_pending),
        mp_obj_new_bool(state == ESP_OTA_IMG_PENDING_VERIFY));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_status_obj, sys_ota_status);

/**
 * @brief Python binding: `sys_ota.confirm_boot() -> bool`
 *
 * Marks the currently running OTA partition as `VALID` and cancels automatic
 * bootloader rollback. Safe to call after passing boot self-tests.
 */
static mp_obj_t sys_ota_confirm_boot(void) {
    esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_confirm_boot_obj, sys_ota_confirm_boot);

/**
 * @brief Python binding: `sys_ota.rollback() -> None`
 *
 * Marks the current partition invalid and immediately reboots into the previous
 * known-good OTA slot. Raises `OSError` if no valid fallback slot exists.
 */
static mp_obj_t sys_ota_rollback(void) {
    esp_err_t err = esp_ota_mark_app_invalid_rollback_and_reboot();
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_rollback_obj, sys_ota_rollback);

/**
 * @brief Python binding: `sys_ota.flash_url(url, sha256=None, progress_cb=None)`
 *
 * Phase 1 link-verification stub. References `esp_crt_bundle_attach` and
 * `esp_https_ota_begin` so CI verifies full ESP-IDF HTTPS OTA linkage early;
 * full streaming download, SHA-256 verification, and callback dispatch land in Phase 4.
 */
static mp_obj_t sys_ota_flash_url(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    (void)args;
    (void)esp_crt_bundle_attach;
    (void)esp_https_ota_begin;
    mp_raise_NotImplementedError(MP_ERROR_TEXT("HTTPS OTA streaming arrives in Phase 4"));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_flash_url_obj, 1, 3, sys_ota_flash_url);

/* Module symbol table exposed to `import sys_ota`. */
static const mp_rom_map_elem_t sys_ota_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),     MP_ROM_QSTR(MP_QSTR_sys_ota) },
    { MP_ROM_QSTR(MP_QSTR_status),       MP_ROM_PTR(&sys_ota_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_confirm_boot), MP_ROM_PTR(&sys_ota_confirm_boot_obj) },
    { MP_ROM_QSTR(MP_QSTR_rollback),     MP_ROM_PTR(&sys_ota_rollback_obj) },
    { MP_ROM_QSTR(MP_QSTR_flash_url),    MP_ROM_PTR(&sys_ota_flash_url_obj) },
};
static MP_DEFINE_CONST_DICT(sys_ota_module_globals, sys_ota_module_globals_table);

const mp_obj_module_t mp_module_sys_ota = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&sys_ota_module_globals,
};

/* Register `sys_ota` as a built-in MicroPython module. */
MP_REGISTER_MODULE(MP_QSTR_sys_ota, mp_module_sys_ota);
