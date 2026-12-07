/**
 * @file mod_sys_ota.c
 * @brief Native C Unified Asymmetric Recovery-OTA module (`import sys_ota`) on ESP-IDF.
 *
 * Implements the `asym-v1` two-stage OTA protocol shared across all 30 PylotOS boards:
 * - `ota_0`: Large main PylotOS MicroPython + C HAL firmware partition.
 * - `ota_1`: Permanent 768 KiB pure-C Hybrid Pull/Push Recovery firmware (`recovery/`).
 *
 * Key operations:
 * - `sys_ota.stage_pull(url, sha256, image_size=0, reboot=False)`:
 *   Validates target URL, mandatory 64-char SHA-256, Wi-Fi credentials, and `ota_0`
 *   capacity, mirrors Wi-Fi/IP settings to `pylot_ota` NVS, switches boot to `ota_1`,
 *   and hands off download + flashing of `ota_0` to Recovery.
 * - `sys_ota.stage_push(sha256, token, image_size=0, port=8266, reboot=False)`:
 *   Arms Recovery's token-authenticated TCP `:8266` push receiver so browser Web Flasher
 *   and Admin Control Center can push local `*-ota.bin` binaries directly to `ota_0`.
 * - `sys_ota.update_recovery(url, sha256)`:
 *   Maintenance API that streams a new `recovery-<chip>.bin` directly into `ota_1`
 *   with strict size, header (`0xE9` + `0xABCD5432`), and SHA-256 verification without
 *   changing the active boot partition.
 * - `sys_ota.confirm_boot()`:
 *   Called strictly AFTER health-gated POST verification; cancels bootloader rollback,
 *   promotes `target_*` to `lkg_*`, clears `boot_fails`, and returns `ota_state` to `IDLE`.
 * - `sys_ota.http_get(url, headers=None, max_bytes=65536)`:
 *   Verified-TLS HTTPS GET (`esp_crt_bundle_attach`) used for manifests & Git Auto-Pull.
 */

#include <ctype.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "esp_system.h"
#include "nvs.h"

#include "py/mpthread.h"
#include "py/nlr.h"
#include "py/obj.h"
#include "py/runtime.h"

#include "pylot_ota_nvs.h"

#ifdef PYLOTOS_OTA_PUBKEY_PEM
static bool verify_ota_ecdsa_sig(const char sha_hex[PYLOT_SHA256_HEX_LEN + 1],
                                 const char *sig_hex) {
    return pylot_ota_verify_ecdsa_sig(sha_hex, sig_hex, PYLOTOS_OTA_PUBKEY_PEM);
}
#define PYLOT_OTA_SIG_ENFORCED true
#else
static bool verify_ota_ecdsa_sig(const char sha_hex[PYLOT_SHA256_HEX_LEN + 1],
                                 const char *sig_hex) {
    (void)sha_hex;
    if (sig_hex == NULL || sig_hex[0] == '\0') {
        return true;
    }
    char norm[PYLOT_SIG_HEX_LEN + 1];
    return pylot_ota_normalize_sig_hex(sig_hex, norm);
}
#define PYLOT_OTA_SIG_ENFORCED false
#endif

#if MICROPY_PY_THREAD
#define PYLOT_GIL_EXIT()  MP_THREAD_GIL_EXIT()
#define PYLOT_GIL_ENTER() MP_THREAD_GIL_ENTER()
#else
#define PYLOT_GIL_EXIT()
#define PYLOT_GIL_ENTER()
#endif

static const char *ota_img_state_str(esp_ota_img_states_t state) {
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

static const esp_partition_t *find_ota_slot(esp_partition_subtype_t subtype) {
    return esp_partition_find_first(ESP_PARTITION_TYPE_APP, subtype, NULL);
}

static bool partition_has_valid_app(const esp_partition_t *part) {
    if (part == NULL || part->size < PYLOT_HDR_CHECK_LEN) {
        return false;
    }
    uint8_t hdr[PYLOT_HDR_CHECK_LEN];
    if (esp_partition_read(part, 0, hdr, sizeof(hdr)) != ESP_OK) {
        return false;
    }
    return pylot_ota_validate_app_header(hdr, sizeof(hdr));
}

/**
 * @brief Mirror Wi-Fi and static IP settings from `"pylotos":"cfg"` JSON into `pylot_ota`.
 *
 * Returns true if at least one SSID (`wifi_ssid` or `wifi2_ssid`) is available so
 * Recovery is guaranteed to have network credentials before rebooting into `ota_1`.
 */
static bool mirror_wifi_cfg_to_ota_nvs(nvs_handle_t ota_h) {
    pylot_ota_wifi_cfg_t wcfg;
    memset(&wcfg, 0, sizeof(wcfg));
    (void)pylot_ota_wifi_cfg_load_cfg_json_nvs(&wcfg);

    if (wcfg.wifi_ssid[0] == '\0' && wcfg.wifi2_ssid[0] == '\0') {
        /* Fall back to previously mirrored keys if present. */
        pylot_ota_nvs_get_str_safe(ota_h, PYLOT_NVS_KEY_WIFI_SSID, wcfg.wifi_ssid,
                                   sizeof(wcfg.wifi_ssid));
        pylot_ota_nvs_get_str_safe(ota_h, PYLOT_NVS_KEY_WIFI2_SSID, wcfg.wifi2_ssid,
                                   sizeof(wcfg.wifi2_ssid));
        return (wcfg.wifi_ssid[0] != '\0' || wcfg.wifi2_ssid[0] != '\0');
    }

    pylot_ota_wifi_cfg_save_nvs(ota_h, &wcfg);
    return true;
}

static void raise_for_ota_err(esp_err_t err, const char *msg) {
    if (err == ESP_ERR_INVALID_ARG || err == ESP_ERR_INVALID_SIZE) {
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("%s"), msg);
    }
    mp_raise_OSError(err);
}

/**
 * @brief Python binding: `sys_ota.status() -> dict`
 */
static mp_obj_t sys_ota_status(void) {
    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *boot = esp_ota_get_boot_partition();
    const esp_partition_t *ota0 = find_ota_slot(ESP_PARTITION_SUBTYPE_APP_OTA_0);
    const esp_partition_t *ota1 = find_ota_slot(ESP_PARTITION_SUBTYPE_APP_OTA_1);

    esp_ota_img_states_t img_state = ESP_OTA_IMG_UNDEFINED;
    if (running != NULL) {
        (void)esp_ota_get_state_partition(running, &img_state);
    }

    uint8_t ota_state_u8 = PYLOT_OTA_IDLE;
    uint8_t boot_fails = 0;
    int32_t last_err = 0;
    char lkg_url[257] = { 0 };
    char ota_ch_raw[12] = { 0 };
    char ota_ch[8] = "stable";
    char ota_br[PYLOT_OTA_BRANCH_MAX + 1u] = { 0 };

    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_STATE, &ota_state_u8);
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_BOOT_FAILS, &boot_fails);
        (void)nvs_get_i32(h, PYLOT_NVS_KEY_LAST_ERR, &last_err);
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_LKG_URL, lkg_url, sizeof(lkg_url));
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_OTA_CHANNEL, ota_ch_raw, sizeof(ota_ch_raw));
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_OTA_BRANCH, ota_br, sizeof(ota_br));
        nvs_close(h);
    }
    (void)pylot_ota_normalize_channel(ota_ch_raw, ota_ch);

    const char *run_lbl = (running != NULL) ? running->label : "none";
    const char *boot_lbl = (boot != NULL) ? boot->label : "none";
    const char *next_lbl = (ota0 != NULL) ? ota0->label : "ota_0";
    const char *st_str = ota_img_state_str(img_state);
    const char *fsm_str = pylot_ota_state_name(ota_state_u8);
    uint32_t ota0_sz = (ota0 != NULL) ? ota0->size : 0;
    uint32_t ota1_sz = (ota1 != NULL) ? ota1->size : 0;
    bool rec_present = partition_has_valid_app(ota1);

    mp_obj_t d = mp_obj_new_dict(17);
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_running_slot),
                      mp_obj_new_str(run_lbl, strlen(run_lbl)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_boot_slot),
                      mp_obj_new_str(boot_lbl, strlen(boot_lbl)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_next_slot),
                      mp_obj_new_str(next_lbl, strlen(next_lbl)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_state), mp_obj_new_str(st_str, strlen(st_str)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_rollback_pending),
                      mp_obj_new_bool(img_state == ESP_OTA_IMG_PENDING_VERIFY ||
                                      ota_state_u8 == PYLOT_OTA_VERIFYING));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_slot_size), mp_obj_new_int_from_uint(ota0_sz));
    mp_obj_dict_store(d, mp_obj_new_str("ota_schema", 10),
                      mp_obj_new_str(PYLOT_OTA_SCHEMA, strlen(PYLOT_OTA_SCHEMA)));
    mp_obj_dict_store(d, mp_obj_new_str("ota_state", 9), mp_obj_new_str(fsm_str, strlen(fsm_str)));
    mp_obj_dict_store(d, mp_obj_new_str("last_err", 8), mp_obj_new_int(last_err));
    mp_obj_dict_store(d, mp_obj_new_str("boot_fails", 10), mp_obj_new_int_from_uint(boot_fails));
    mp_obj_dict_store(d, mp_obj_new_str("lkg_url", 7), mp_obj_new_str(lkg_url, strlen(lkg_url)));
    mp_obj_dict_store(d, mp_obj_new_str("ota_channel", 11),
                      mp_obj_new_str(ota_ch, strlen(ota_ch)));
    mp_obj_dict_store(d, mp_obj_new_str("ota_branch", 10),
                      mp_obj_new_str(ota_br, strlen(ota_br)));
    mp_obj_dict_store(d, mp_obj_new_str("ota_0_size", 10), mp_obj_new_int_from_uint(ota0_sz));
    mp_obj_dict_store(d, mp_obj_new_str("ota_1_size", 10), mp_obj_new_int_from_uint(ota1_sz));
    mp_obj_dict_store(d, mp_obj_new_str("recovery_present", 16), mp_obj_new_bool(rec_present));
    mp_obj_dict_store(d, mp_obj_new_str("sig_enforced", 12),
                      mp_obj_new_bool(PYLOT_OTA_SIG_ENFORCED));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_status_obj, sys_ota_status);

/**
 * @brief Python binding: `sys_ota.confirm_boot() -> bool`
 *
 * Cancels bootloader rollback and promotes verified `target_*` metadata to `lkg_*`.
 */
static mp_obj_t sys_ota_confirm_boot(void) {
    esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }

    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
        uint8_t st = PYLOT_OTA_IDLE;
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_STATE, &st);
        if (st == PYLOT_OTA_VERIFYING) {
            char ch_raw[12] = { 0 };
            char ch_norm[8] = "stable";
            char t_url[257] = { 0 };
            char t_sha[PYLOT_SHA256_HEX_LEN + 1] = { 0 };
            pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_OTA_CHANNEL, ch_raw, sizeof(ch_raw));
            (void)pylot_ota_normalize_channel(ch_raw, ch_norm);
            pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_TARGET_URL, t_url, sizeof(t_url));
            pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_TARGET_SHA, t_sha, sizeof(t_sha));
            if (pylot_ota_can_promote_lkg(ch_norm, t_url, t_sha)) {
                (void)nvs_set_str(h, PYLOT_NVS_KEY_LKG_URL, t_url);
                (void)nvs_set_str(h, PYLOT_NVS_KEY_LKG_SHA, t_sha);
            }
        }
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_STATE, PYLOT_OTA_IDLE);
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_RETRY, 0);
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_BOOT_FAILS, 0);
        (void)nvs_set_i32(h, PYLOT_NVS_KEY_LAST_ERR, ESP_OK);
        (void)nvs_erase_key(h, PYLOT_NVS_KEY_TARGET_URL);
        (void)nvs_erase_key(h, PYLOT_NVS_KEY_TARGET_SHA);
        (void)nvs_erase_key(h, PYLOT_NVS_KEY_TARGET_SIG);
        (void)nvs_erase_key(h, PYLOT_NVS_KEY_PUSH_TOK);
        (void)nvs_commit(h);
        nvs_close(h);
    }
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_confirm_boot_obj, sys_ota_confirm_boot);

/**
 * @brief Python binding: `sys_ota.rollback() -> None`
 */
static mp_obj_t sys_ota_rollback(void) {
    esp_err_t err = esp_ota_mark_app_invalid_rollback_and_reboot();
    if (err != ESP_OK) {
        /* If already marked valid, trigger explicit LKG recovery via `ota_1`. */
        const esp_partition_t *ota1 = find_ota_slot(ESP_PARTITION_SUBTYPE_APP_OTA_1);
        if (ota1 != NULL && partition_has_valid_app(ota1)) {
            nvs_handle_t h = 0;
            if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
                (void)nvs_set_u8(h, PYLOT_NVS_KEY_STATE, PYLOT_OTA_FALLBACK_LKG);
                (void)nvs_set_u8(h, PYLOT_NVS_KEY_RETRY, 0);
                (void)nvs_commit(h);
                nvs_close(h);
            }
            if (esp_ota_set_boot_partition(ota1) == ESP_OK) {
                esp_restart();
            }
        }
        mp_raise_OSError(err);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_rollback_obj, sys_ota_rollback);

/**
 * @brief Python binding: `sys_ota.boot_fail_inc() -> int`
 */
static mp_obj_t sys_ota_boot_fail_inc(void) {
    uint8_t count = 0;
    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_BOOT_FAILS, &count);
        if (count < 255u) {
            ++count;
        }
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_BOOT_FAILS, count);
        (void)nvs_commit(h);
        nvs_close(h);
    }
    return mp_obj_new_int_from_uint(count);
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_boot_fail_inc_obj, sys_ota_boot_fail_inc);

/**
 * @brief Python binding: `sys_ota.boot_fail_clear() -> None`
 */
static mp_obj_t sys_ota_boot_fail_clear(void) {
    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_BOOT_FAILS, 0);
        (void)nvs_commit(h);
        nvs_close(h);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_boot_fail_clear_obj, sys_ota_boot_fail_clear);

static mp_obj_t stage_ota_common(pylot_ota_state_t state, const char *url, const char *norm_sha,
                                 const char *sig, const char *tok, mp_int_t port,
                                 mp_int_t image_size, bool do_reboot) {
    const esp_partition_t *ota0 = find_ota_slot(ESP_PARTITION_SUBTYPE_APP_OTA_0);
    const esp_partition_t *ota1 = find_ota_slot(ESP_PARTITION_SUBTYPE_APP_OTA_1);
    if (ota0 == NULL || ota1 == NULL) {
        mp_raise_OSError(ESP_ERR_NOT_FOUND);
    }
    if (!partition_has_valid_app(ota1)) {
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery firmware missing in ota_1; reflash full.bin"));
    }
    if (image_size > 0 && (uint32_t)image_size > ota0->size) {
        mp_raise_ValueError(MP_ERROR_TEXT("Firmware image exceeds ota_0 capacity"));
    }

    nvs_handle_t h = 0;
    esp_err_t err = nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }
    if (!mirror_wifi_cfg_to_ota_nvs(h)) {
        nvs_close(h);
        mp_raise_ValueError(MP_ERROR_TEXT("Wi-Fi credentials must be configured before OTA"));
    }

    if (state == PYLOT_OTA_PULL_PENDING) {
        (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_URL, url ? url : "");
        (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_SHA, norm_sha);
        (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_SIG, sig ? sig : "");
    } else {
        /* LAN Push uses `target_sha` only during `ota_1` verification; erase URL/sig so Push cannot poison LKG. */
        (void)nvs_erase_key(h, PYLOT_NVS_KEY_TARGET_URL);
        (void)nvs_erase_key(h, PYLOT_NVS_KEY_TARGET_SIG);
        (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_SHA, norm_sha);
        (void)nvs_set_str(h, PYLOT_NVS_KEY_PUSH_TOK, tok ? tok : "");
        (void)nvs_set_u16(h, PYLOT_NVS_KEY_PUSH_PORT, (uint16_t)port);
    }
    (void)nvs_set_u32(h, PYLOT_NVS_KEY_TARGET_SZ, (uint32_t)image_size);
    (void)nvs_set_u8(h, PYLOT_NVS_KEY_STATE, (uint8_t)state);
    (void)nvs_set_u8(h, PYLOT_NVS_KEY_RETRY, 0);
    (void)nvs_set_i32(h, PYLOT_NVS_KEY_LAST_ERR, ESP_OK);
    err = nvs_commit(h);
    nvs_close(h);
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }

    err = esp_ota_set_boot_partition(ota1);
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }

    if (do_reboot) {
        esp_restart();
    }

    mp_obj_t d = mp_obj_new_dict(4);
    mp_obj_dict_store(d, mp_obj_new_str("staged", 6), mp_const_true);
    if (state == PYLOT_OTA_PULL_PENDING) {
        mp_obj_dict_store(d, mp_obj_new_str("mode", 4), mp_obj_new_str("asym_pull", 9));
        mp_obj_dict_store(d, mp_obj_new_str("target_slot", 11), mp_obj_new_str("ota_0", 5));
    } else {
        mp_obj_dict_store(d, mp_obj_new_str("mode", 4), mp_obj_new_str("asym_push", 9));
        mp_obj_dict_store(d, mp_obj_new_str("port", 4), mp_obj_new_int(port));
    }
    mp_obj_dict_store(d, mp_obj_new_str("ota_0_size", 10), mp_obj_new_int_from_uint(ota0->size));
    return d;
}

/**
 * @brief Python binding: `sys_ota.stage_pull(url, sha256, image_size=0, reboot=False, sig="") -> dict`
 *
 * Arms the `ota_1` Recovery firmware to pull `url` into `ota_0` with mandatory SHA-256
 * and optional ECDSA-P256 release signature verification.
 */
static mp_obj_t sys_ota_stage_pull(size_t n_args, const mp_obj_t *args) {
    const char *url = mp_obj_str_get_str(args[0]);
    const char *sha = mp_obj_str_get_str(args[1]);
    mp_int_t image_size = (n_args >= 3 && args[2] != mp_const_none) ? mp_obj_get_int(args[2]) : 0;
    bool do_reboot = (n_args >= 4) ? mp_obj_is_true(args[3]) : false;
    const char *sig = (n_args >= 5 && args[4] != mp_const_none) ? mp_obj_str_get_str(args[4]) : "";

    if (strncmp(url, "https://", 8) != 0 && strncmp(url, "http://", 7) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("OTA pull URL must use https:// or http://"));
    }
    if (strlen(url) > 255) {
        mp_raise_ValueError(MP_ERROR_TEXT("OTA pull URL exceeds 255 bytes"));
    }
    char norm_sha[PYLOT_SHA256_HEX_LEN + 1];
    if (!pylot_ota_normalize_sha256_hex(sha, norm_sha)) {
        mp_raise_ValueError(MP_ERROR_TEXT("sha256 must be a 64-character hex string"));
    }
    if (!verify_ota_ecdsa_sig(norm_sha, sig)) {
        mp_raise_ValueError(MP_ERROR_TEXT("ECDSA-P256 OTA signature verification failed"));
    }
    if (image_size < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("image_size must be non-negative"));
    }

    return stage_ota_common(PYLOT_OTA_PULL_PENDING, url, norm_sha, sig, NULL, 0, image_size,
                            do_reboot);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_stage_pull_obj, 2, 5, sys_ota_stage_pull);

/**
 * @brief Python binding: `sys_ota.stage_push(sha256, token, image_size=0, port=8266, reboot=False) -> dict`
 *
 * Arms the `ota_1` Recovery firmware's token-authenticated TCP `:8266` push receiver.
 */
static mp_obj_t sys_ota_stage_push(size_t n_args, const mp_obj_t *args) {
    const char *sha = mp_obj_str_get_str(args[0]);
    const char *tok = mp_obj_str_get_str(args[1]);
    mp_int_t image_size = (n_args >= 3 && args[2] != mp_const_none) ? mp_obj_get_int(args[2]) : 0;
    mp_int_t port = (n_args >= 4 && args[3] != mp_const_none) ? mp_obj_get_int(args[3])
                                                              : (mp_int_t)PYLOT_OTA_PUSH_PORT_DEF;
    bool do_reboot = (n_args >= 5) ? mp_obj_is_true(args[4]) : false;

    char norm_sha[PYLOT_SHA256_HEX_LEN + 1];
    if (!pylot_ota_normalize_sha256_hex(sha, norm_sha)) {
        mp_raise_ValueError(MP_ERROR_TEXT("sha256 must be a 64-character hex string"));
    }
    size_t tok_len = strlen(tok);
    if (tok_len < 8 || tok_len > PYLOT_PUSH_TOKEN_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("push token must be 8..64 characters"));
    }
    if (image_size < 0 || port < 1 || port > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid image_size or push port"));
    }

    return stage_ota_common(PYLOT_OTA_PUSH_PENDING, "", norm_sha, NULL, tok, port, image_size,
                            do_reboot);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_stage_push_obj, 2, 5, sys_ota_stage_push);

/* =========================================================================
 * Recovery Self-Update (`sys_ota.update_recovery(url, sha256)`)
 * Writes ONLY into `ota_1`, NEVER switches active boot partition.
 * ========================================================================= */

typedef struct {
    pylot_ota_stream_t stream;
    esp_err_t err;
    const char *err_msg;
} rec_upd_ctx_t;

static esp_err_t rec_http_event_handler(esp_http_client_event_t *evt) {
    rec_upd_ctx_t *ctx = (rec_upd_ctx_t *)evt->user_data;
    if (ctx == NULL) {
        return ESP_OK;
    }
    if (ctx->err != ESP_OK) {
        return ctx->err;
    }
    if (evt->event_id != HTTP_EVENT_ON_DATA || evt->data_len <= 0) {
        return ESP_OK;
    }
    if (esp_http_client_get_status_code(evt->client) != 200) {
        return ESP_OK;
    }

    esp_err_t werr =
        pylot_ota_stream_write(&ctx->stream, (const uint8_t *)evt->data, (size_t)evt->data_len);
    if (werr != ESP_OK) {
        if (werr == ESP_ERR_OTA_VALIDATE_FAILED) {
            ctx->err = ESP_ERR_INVALID_ARG;
            ctx->err_msg = "invalid recovery image header (expected recovery-<mcu>.bin)";
        } else if (werr == ESP_ERR_INVALID_SIZE) {
            ctx->err = ESP_ERR_INVALID_SIZE;
            ctx->err_msg = "recovery image exceeds ota_1 capacity";
        } else {
            ctx->err = werr;
            ctx->err_msg =
                ctx->stream.began ? "esp_ota_write(ota_1) failed" : "esp_ota_begin(ota_1) failed";
        }
        return ctx->err;
    }
    return ESP_OK;
}

/**
 * @brief Python binding: `sys_ota.update_recovery(url, sha256) -> str`
 */
static mp_obj_t sys_ota_update_recovery(mp_obj_t url_obj, mp_obj_t sha_obj) {
    const char *url = mp_obj_str_get_str(url_obj);
    const char *sha = mp_obj_str_get_str(sha_obj);
    if (strncmp(url, "https://", 8) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery update URL must use https://"));
    }
    char norm_sha[PYLOT_SHA256_HEX_LEN + 1];
    if (!pylot_ota_normalize_sha256_hex(sha, norm_sha)) {
        mp_raise_ValueError(MP_ERROR_TEXT("sha256 must be a 64-character hex string"));
    }

    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *ota1 = find_ota_slot(ESP_PARTITION_SUBTYPE_APP_OTA_1);
    if (ota1 == NULL) {
        mp_raise_OSError(ESP_ERR_NOT_FOUND);
    }
    if (running != NULL && running->subtype == ESP_PARTITION_SUBTYPE_APP_OTA_1) {
        mp_raise_ValueError(MP_ERROR_TEXT("Cannot overwrite running ota_1 partition"));
    }

    rec_upd_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, ota1, ota1->size);
    ctx.err = ESP_OK;

    esp_http_client_config_t hcfg = {
        .url = url,
        .crt_bundle_attach = esp_crt_bundle_attach,
        .timeout_ms = 30000,
        .buffer_size = 8192,
        .buffer_size_tx = 2048,
        .max_redirection_count = 5,
        .event_handler = rec_http_event_handler,
        .user_data = &ctx,
    };

    esp_http_client_handle_t client = esp_http_client_init(&hcfg);
    if (client == NULL) {
        pylot_ota_stream_free_sha(&ctx.stream);
        mp_raise_OSError(ESP_ERR_NO_MEM);
    }

    PYLOT_GIL_EXIT();
    esp_err_t perr = esp_http_client_perform(client);
    PYLOT_GIL_ENTER();

    int status = esp_http_client_get_status_code(client);
    esp_http_client_cleanup(client);

    char got_sha[PYLOT_SHA256_HEX_LEN + 1];
    pylot_ota_stream_finish_sha(&ctx.stream, got_sha);

    if (ctx.err != ESP_OK || perr != ESP_OK || status != 200 || !ctx.stream.began) {
        PYLOT_GIL_EXIT();
        pylot_ota_stream_abort(&ctx.stream);
        PYLOT_GIL_ENTER();
        raise_for_ota_err(ctx.err != ESP_OK ? ctx.err : (perr != ESP_OK ? perr : ESP_FAIL),
                          ctx.err_msg ? ctx.err_msg : "Recovery HTTPS download failed");
    }

    if (!pylot_ota_const_time_eq(got_sha, norm_sha)) {
        PYLOT_GIL_EXIT();
        pylot_ota_stream_abort(&ctx.stream);
        PYLOT_GIL_ENTER();
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery SHA-256 verification failed"));
    }

    PYLOT_GIL_EXIT();
    esp_err_t eerr = esp_ota_end(ctx.stream.handle);
    PYLOT_GIL_ENTER();
    if (eerr != ESP_OK) {
        mp_raise_OSError(eerr);
    }

    return mp_obj_new_str(got_sha, PYLOT_SHA256_HEX_LEN);
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_ota_update_recovery_obj, sys_ota_update_recovery);

/* =========================================================================
 * Offline Streaming Recovery Flash into `ota_1` (e.g. from `/sd/pylotos-recovery.bin`)
 * Dynamically allocated while active (`-368 B` permanent `.bss` saved).
 * ========================================================================= */

typedef struct {
    pylot_ota_stream_t stream;
    size_t expected_size;
    char expected_sha[PYLOT_SHA256_HEX_LEN + 1];
} rec_stream_ctx_t;

static rec_stream_ctx_t *s_rec_stream = NULL;

static void rec_stream_reset(bool abort_ota) {
    if (s_rec_stream == NULL) {
        return;
    }
    if (abort_ota) {
        PYLOT_GIL_EXIT();
        pylot_ota_stream_abort(&s_rec_stream->stream);
        PYLOT_GIL_ENTER();
    } else {
        pylot_ota_stream_free_sha(&s_rec_stream->stream);
    }
    free(s_rec_stream);
    s_rec_stream = NULL;
}

/**
 * @brief Python binding: `sys_ota.flash_recovery_begin(image_size, sha256, sig="") -> dict`
 */
static mp_obj_t sys_ota_flash_recovery_begin(size_t n_args, const mp_obj_t *args) {
    rec_stream_reset(true);

    mp_int_t image_size = mp_obj_get_int(args[0]);
    const char *sha_in = mp_obj_str_get_str(args[1]);
    const char *sig_in =
        (n_args >= 3 && args[2] != mp_const_none) ? mp_obj_str_get_str(args[2]) : "";

    char norm_sha[PYLOT_SHA256_HEX_LEN + 1];
    if (!pylot_ota_normalize_sha256_hex(sha_in, norm_sha)) {
        mp_raise_ValueError(MP_ERROR_TEXT("sha256 must be a 64-char hex string"));
    }
    if (!verify_ota_ecdsa_sig(norm_sha, sig_in)) {
        mp_raise_ValueError(MP_ERROR_TEXT("Invalid or missing ECDSA-P256 signature"));
    }

    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *ota1 = find_ota_slot(ESP_PARTITION_SUBTYPE_APP_OTA_1);
    if (ota1 == NULL || running == NULL || running == ota1) {
        mp_raise_ValueError(MP_ERROR_TEXT("Cannot overwrite active ota_1 recovery partition"));
    }
    if (image_size <= (mp_int_t)PYLOT_HDR_CHECK_LEN || (size_t)image_size > ota1->size) {
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery image size out of bounds for ota_1"));
    }

    s_rec_stream = (rec_stream_ctx_t *)calloc(1, sizeof(*s_rec_stream));
    if (s_rec_stream == NULL) {
        mp_raise_OSError(ESP_ERR_NO_MEM);
    }
    pylot_ota_stream_init(&s_rec_stream->stream, ota1, (size_t)image_size);
    s_rec_stream->expected_size = (size_t)image_size;
    memcpy(s_rec_stream->expected_sha, norm_sha, sizeof(norm_sha));

    mp_obj_t d = mp_obj_new_dict(2);
    mp_obj_dict_store(d, mp_obj_new_str("slot", 4), mp_obj_new_str("ota_1", 5));
    mp_obj_dict_store(d, mp_obj_new_str("max_size", 8), mp_obj_new_int_from_uint(ota1->size));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_flash_recovery_begin_obj, 2, 3,
                                           sys_ota_flash_recovery_begin);

/**
 * @brief Python binding: `sys_ota.flash_recovery_write(chunk) -> int`
 */
static mp_obj_t sys_ota_flash_recovery_write(mp_obj_t chunk_obj) {
    if (s_rec_stream == NULL) {
        mp_raise_ValueError(MP_ERROR_TEXT("No active recovery flash session"));
    }
    mp_buffer_info_t bi;
    mp_get_buffer_raise(chunk_obj, &bi, MP_BUFFER_READ);
    if (bi.len == 0) {
        return mp_obj_new_int_from_uint(s_rec_stream->stream.written);
    }

    PYLOT_GIL_EXIT();
    esp_err_t werr =
        pylot_ota_stream_write(&s_rec_stream->stream, (const uint8_t *)bi.buf, bi.len);
    PYLOT_GIL_ENTER();

    if (werr != ESP_OK) {
        bool began = s_rec_stream->stream.began;
        rec_stream_reset(began);
        if (werr == ESP_ERR_OTA_VALIDATE_FAILED) {
            mp_raise_ValueError(
                MP_ERROR_TEXT("Invalid ESP-IDF app header (expected 0xE9 + 0xABCD5432)"));
        }
        if (werr == ESP_ERR_INVALID_SIZE) {
            mp_raise_ValueError(MP_ERROR_TEXT("Recovery stream exceeds expected_size"));
        }
        mp_raise_OSError(werr);
    }
    return mp_obj_new_int_from_uint(s_rec_stream->stream.written);
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_ota_flash_recovery_write_obj, sys_ota_flash_recovery_write);

/**
 * @brief Python binding: `sys_ota.flash_recovery_finish() -> str`
 */
static mp_obj_t sys_ota_flash_recovery_finish(void) {
    if (s_rec_stream == NULL || !s_rec_stream->stream.began) {
        rec_stream_reset(true);
        mp_raise_ValueError(MP_ERROR_TEXT("No active recovery flash stream to finish"));
    }
    if (s_rec_stream->expected_size > 0u &&
        s_rec_stream->stream.written != s_rec_stream->expected_size) {
        rec_stream_reset(true);
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery stream truncated before expected_size"));
    }

    char got_sha[PYLOT_SHA256_HEX_LEN + 1];
    pylot_ota_stream_finish_sha(&s_rec_stream->stream, got_sha);

    if (!pylot_ota_const_time_eq(got_sha, s_rec_stream->expected_sha)) {
        rec_stream_reset(true);
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery SHA-256 verification failed"));
    }

    esp_ota_handle_t h = s_rec_stream->stream.handle;
    rec_stream_reset(false);
    PYLOT_GIL_EXIT();
    esp_err_t eerr = esp_ota_end(h);
    PYLOT_GIL_ENTER();
    if (eerr != ESP_OK) {
        mp_raise_OSError(eerr);
    }
    return mp_obj_new_str(got_sha, PYLOT_SHA256_HEX_LEN);
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_flash_recovery_finish_obj, sys_ota_flash_recovery_finish);

/**
 * @brief Python binding: `sys_ota.flash_recovery_abort() -> None`
 */
static mp_obj_t sys_ota_flash_recovery_abort(void) {
    rec_stream_reset(true);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_flash_recovery_abort_obj, sys_ota_flash_recovery_abort);

/**
 * @brief Python binding: `sys_ota.verify_ecdsa(digest, sig) -> bool`
 *
 * Verifies a 128-char IEEE P1363 `r||s` ECDSA-P256 hex signature over
 * `PYLOT_SIG_DOMAIN_PREFIX + lowercase(digest)` against `PYLOTOS_OTA_PUBKEY_PEM`.
 * Strictly fail-closed (`False`) when unsigned or when hex syntax is invalid.
 */
static mp_obj_t sys_ota_verify_ecdsa(mp_obj_t digest_obj, mp_obj_t sig_obj) {
    const char *digest = mp_obj_str_get_str(digest_obj);
    const char *sig = mp_obj_str_get_str(sig_obj);
    char norm_sha[PYLOT_SHA256_HEX_LEN + 1];
    if (!pylot_ota_normalize_sha256_hex(digest, norm_sha) || sig[0] == '\0') {
        return mp_const_false;
    }
#ifdef PYLOTOS_OTA_PUBKEY_PEM
    return mp_obj_new_bool(pylot_ota_verify_ecdsa_sig(norm_sha, sig, PYLOTOS_OTA_PUBKEY_PEM));
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_ota_verify_ecdsa_obj, sys_ota_verify_ecdsa);

/* =========================================================================
 * Verified-TLS HTTPS GET (`sys_ota.http_get`)
 * ========================================================================= */

#define PYLOT_HTTP_GET_MAX_LIMIT 262144
#define PYLOT_HTTP_ETAG_MAX      128

static bool ascii_ieq(const char *a, const char *b) {
    if (a == NULL || b == NULL) {
        return false;
    }
    while (*a != '\0' && *b != '\0') {
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) {
            return false;
        }
        ++a;
        ++b;
    }
    return *a == '\0' && *b == '\0';
}

typedef struct {
    uint8_t *buf;
    size_t len;
    size_t cap;
    size_t max_bytes;
    bool overflow;
    bool oom;
    char etag[PYLOT_HTTP_ETAG_MAX];
} http_get_ctx_t;

static esp_err_t http_get_event_handler(esp_http_client_event_t *evt) {
    http_get_ctx_t *ctx = (http_get_ctx_t *)evt->user_data;
    if (ctx == NULL) {
        return ESP_OK;
    }
    if (evt->event_id == HTTP_EVENT_REDIRECT) {
        ctx->etag[0] = '\0';
        ctx->len = 0;
        return ESP_OK;
    }
    if (evt->event_id == HTTP_EVENT_ON_HEADER && evt->header_key != NULL &&
        evt->header_value != NULL) {
        if (ascii_ieq(evt->header_key, "etag")) {
            size_t vlen = strlen(evt->header_value);
            if (vlen >= sizeof(ctx->etag)) {
                vlen = sizeof(ctx->etag) - 1;
            }
            memcpy(ctx->etag, evt->header_value, vlen);
            ctx->etag[vlen] = '\0';
        }
        return ESP_OK;
    }
    if (evt->event_id == HTTP_EVENT_ON_DATA && evt->data_len > 0) {
        int status = esp_http_client_get_status_code(evt->client);
        if (status >= 300 && status < 400) {
            return ESP_OK;
        }
        size_t chunk_len = (size_t)evt->data_len;
        if (ctx->len + chunk_len > ctx->max_bytes) {
            ctx->overflow = true;
            return ESP_ERR_NO_MEM;
        }
        if (ctx->len + chunk_len > ctx->cap) {
            size_t need = ctx->len + chunk_len;
            size_t new_cap = ctx->cap;
            if (new_cap == 0) {
                int64_t clen = esp_http_client_get_content_length(evt->client);
                if (clen > 0 && (size_t)clen <= ctx->max_bytes && (size_t)clen >= need) {
                    new_cap = (size_t)clen;
                } else {
                    new_cap = 2048;
                }
            }
            while (new_cap < need) {
                if (new_cap < 8192) {
                    new_cap *= 2;
                } else {
                    new_cap += 4096;
                }
            }
            if (new_cap > ctx->max_bytes) {
                new_cap = ctx->max_bytes;
            }
            uint8_t *nb = (uint8_t *)realloc(ctx->buf, new_cap);
            if (nb == NULL) {
                ctx->oom = true;
                return ESP_ERR_NO_MEM;
            }
            ctx->buf = nb;
            ctx->cap = new_cap;
        }
        memcpy(ctx->buf + ctx->len, evt->data, chunk_len);
        ctx->len += chunk_len;
    }
    return ESP_OK;
}

/**
 * @brief Python binding: `sys_ota.http_get(url, headers=None, max_bytes=65536) -> (status, body, etag)`
 */
static mp_obj_t sys_ota_http_get(size_t n_args, const mp_obj_t *args) {
    const char *url = mp_obj_str_get_str(args[0]);
    if (strncmp(url, "https://", 8) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("URL must use https://"));
    }

    mp_int_t max_bytes =
        (n_args >= 3 && args[2] != mp_const_none) ? mp_obj_get_int(args[2]) : 65536;
    if (max_bytes < 1 || max_bytes > PYLOT_HTTP_GET_MAX_LIMIT) {
        mp_raise_ValueError(MP_ERROR_TEXT("max_bytes out of range (1..262144)"));
    }

    if (n_args >= 2 && args[1] != mp_const_none && !mp_obj_is_type(args[1], &mp_type_dict)) {
        mp_raise_TypeError(MP_ERROR_TEXT("headers must be a dict or None"));
    }

    http_get_ctx_t ctx = {
        .buf = NULL,
        .len = 0,
        .cap = 0,
        .max_bytes = (size_t)max_bytes,
        .overflow = false,
        .oom = false,
        .etag = { 0 },
    };

    esp_http_client_config_t cfg = {
        .url = url,
        .crt_bundle_attach = esp_crt_bundle_attach,
        .timeout_ms = 15000,
        .buffer_size = 2048,
        .buffer_size_tx = 1024,
        .max_redirection_count = 5,
        .user_agent = "PylotOS-OTA/2.0",
        .event_handler = http_get_event_handler,
        .user_data = &ctx,
    };

    esp_http_client_handle_t client = esp_http_client_init(&cfg);
    if (client == NULL) {
        mp_raise_OSError(ESP_ERR_NO_MEM);
    }

    if (n_args >= 2 && args[1] != mp_const_none) {
        mp_map_t *map = mp_obj_dict_get_map(args[1]);
        for (size_t i = 0; i < map->alloc; ++i) {
            if (mp_map_slot_is_filled(map, i)) {
                const char *hk = mp_obj_str_get_str(map->table[i].key);
                const char *hv = mp_obj_str_get_str(map->table[i].value);
                (void)esp_http_client_set_header(client, hk, hv);
            }
        }
    }

    PYLOT_GIL_EXIT();
    esp_err_t perform_err = esp_http_client_perform(client);
    PYLOT_GIL_ENTER();

    int status = esp_http_client_get_status_code(client);
    esp_http_client_cleanup(client);

    if (ctx.overflow) {
        free(ctx.buf);
        mp_raise_ValueError(MP_ERROR_TEXT("HTTPS response exceeds max_bytes"));
    }
    if (ctx.oom) {
        free(ctx.buf);
        mp_raise_OSError(ESP_ERR_NO_MEM);
    }
    if (perform_err != ESP_OK) {
        free(ctx.buf);
        mp_raise_OSError(perform_err);
    }

    mp_obj_t body_obj =
        (ctx.buf != NULL && ctx.len > 0) ? mp_obj_new_bytes(ctx.buf, ctx.len) : mp_const_empty_bytes;
    free(ctx.buf);

    mp_obj_t items[3] = {
        MP_OBJ_NEW_SMALL_INT(status),
        body_obj,
        mp_obj_new_str(ctx.etag, strlen(ctx.etag)),
    };
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_http_get_obj, 1, 3, sys_ota_http_get);

static mp_obj_t sys_ota_get_channel(void) {
    char raw[12] = { 0 };
    char norm[8] = "stable";
    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_OTA_CHANNEL, raw, sizeof(raw));
        nvs_close(h);
    }
    (void)pylot_ota_normalize_channel(raw, norm);
    return mp_obj_new_str(norm, strlen(norm));
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_get_channel_obj, sys_ota_get_channel);

static mp_obj_t sys_ota_set_channel(mp_obj_t ch_obj) {
    const char *raw = mp_obj_str_get_str(ch_obj);
    char norm[8] = { 0 };
    if (!pylot_ota_normalize_channel(raw, norm)) {
        mp_raise_ValueError(MP_ERROR_TEXT("channel must be stable, beta, devel, or custom"));
    }
    nvs_handle_t h = 0;
    esp_err_t err = nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }
    err = nvs_set_str(h, PYLOT_NVS_KEY_OTA_CHANNEL, norm);
    if (err == ESP_OK && strcmp(norm, "custom") != 0) {
        (void)nvs_erase_key(h, PYLOT_NVS_KEY_OTA_BRANCH);
    }
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }
    return mp_obj_new_str(norm, strlen(norm));
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_ota_set_channel_obj, sys_ota_set_channel);

static mp_obj_t sys_ota_get_branch(void) {
    char branch[PYLOT_OTA_BRANCH_MAX + 1u] = { 0 };
    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_OTA_BRANCH, branch, sizeof(branch));
        nvs_close(h);
    }
    return mp_obj_new_str(branch, strlen(branch));
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_get_branch_obj, sys_ota_get_branch);

static mp_obj_t sys_ota_set_branch(mp_obj_t branch_obj) {
    const char *raw = mp_obj_str_get_str(branch_obj);
    char norm[PYLOT_OTA_BRANCH_MAX + 1u] = { 0 };
    if (!pylot_ota_sanitize_branch(raw, norm)) {
        mp_raise_ValueError(MP_ERROR_TEXT("Invalid OTA branch name"));
    }
    nvs_handle_t h = 0;
    esp_err_t err = nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }
    err = nvs_set_str(h, PYLOT_NVS_KEY_OTA_CHANNEL, "custom");
    if (err == ESP_OK) {
        err = nvs_set_str(h, PYLOT_NVS_KEY_OTA_BRANCH, norm);
    }
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    if (err != ESP_OK) {
        mp_raise_OSError(err);
    }
    return mp_obj_new_str(norm, strlen(norm));
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_ota_set_branch_obj, sys_ota_set_branch);

static mp_obj_t sys_ota_compare_versions(mp_obj_t a_obj, mp_obj_t b_obj) {
    const char *a = mp_obj_str_get_str(a_obj);
    const char *b = mp_obj_str_get_str(b_obj);
    return MP_OBJ_NEW_SMALL_INT(pylot_calver_compare(a, b));
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_ota_compare_versions_obj, sys_ota_compare_versions);

static const mp_rom_map_elem_t sys_ota_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),       MP_ROM_QSTR(MP_QSTR_sys_ota) },
    { MP_ROM_QSTR(MP_QSTR_status),         MP_ROM_PTR(&sys_ota_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_confirm_boot),   MP_ROM_PTR(&sys_ota_confirm_boot_obj) },
    { MP_ROM_QSTR(MP_QSTR_rollback),       MP_ROM_PTR(&sys_ota_rollback_obj) },
    { MP_ROM_QSTR(MP_QSTR_boot_fail_inc),  MP_ROM_PTR(&sys_ota_boot_fail_inc_obj) },
    { MP_ROM_QSTR(MP_QSTR_boot_fail_clear), MP_ROM_PTR(&sys_ota_boot_fail_clear_obj) },
    { MP_ROM_QSTR(MP_QSTR_stage_pull),            MP_ROM_PTR(&sys_ota_stage_pull_obj) },
    { MP_ROM_QSTR(MP_QSTR_stage_push),            MP_ROM_PTR(&sys_ota_stage_push_obj) },
    { MP_ROM_QSTR(MP_QSTR_update_recovery),       MP_ROM_PTR(&sys_ota_update_recovery_obj) },
    { MP_ROM_QSTR(MP_QSTR_flash_recovery_begin),  MP_ROM_PTR(&sys_ota_flash_recovery_begin_obj) },
    { MP_ROM_QSTR(MP_QSTR_flash_recovery_write),  MP_ROM_PTR(&sys_ota_flash_recovery_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_flash_recovery_finish), MP_ROM_PTR(&sys_ota_flash_recovery_finish_obj) },
    { MP_ROM_QSTR(MP_QSTR_flash_recovery_abort),  MP_ROM_PTR(&sys_ota_flash_recovery_abort_obj) },
    { MP_ROM_QSTR(MP_QSTR_http_get),              MP_ROM_PTR(&sys_ota_http_get_obj) },
    { MP_ROM_QSTR(MP_QSTR_verify_ecdsa),          MP_ROM_PTR(&sys_ota_verify_ecdsa_obj) },
    { MP_ROM_QSTR(MP_QSTR_get_channel),           MP_ROM_PTR(&sys_ota_get_channel_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_channel),           MP_ROM_PTR(&sys_ota_set_channel_obj) },
    { MP_ROM_QSTR(MP_QSTR_get_branch),            MP_ROM_PTR(&sys_ota_get_branch_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_branch),            MP_ROM_PTR(&sys_ota_set_branch_obj) },
    { MP_ROM_QSTR(MP_QSTR_compare_versions),      MP_ROM_PTR(&sys_ota_compare_versions_obj) },
};
static MP_DEFINE_CONST_DICT(sys_ota_module_globals, sys_ota_module_globals_table);

const mp_obj_module_t mp_module_sys_ota = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&sys_ota_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_sys_ota, mp_module_sys_ota);
