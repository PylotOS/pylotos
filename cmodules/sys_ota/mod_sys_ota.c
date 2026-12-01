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
#include "mbedtls/md.h"
#include "mbedtls/pk.h"
#include "mbedtls/sha256.h"
#include "nvs.h"

#include "py/mpthread.h"
#include "py/nlr.h"
#include "py/obj.h"
#include "py/runtime.h"

#include "pylot_ota_nvs.h"

#ifdef PYLOTOS_OTA_PUBKEY_PEM
static bool verify_ota_ecdsa_sig(const char sha_hex[PYLOT_SHA256_HEX_LEN + 1],
                                 const char *sig_hex) {
    uint8_t der[72];
    size_t der_len = 0;
    if (sig_hex == NULL || !pylot_ota_rs_hex_to_der(sig_hex, der, &der_len)) {
        return false;
    }
    char msg[sizeof(PYLOT_SIG_DOMAIN_PREFIX) + PYLOT_SHA256_HEX_LEN];
    memcpy(msg, PYLOT_SIG_DOMAIN_PREFIX, sizeof(PYLOT_SIG_DOMAIN_PREFIX) - 1);
    memcpy(msg + sizeof(PYLOT_SIG_DOMAIN_PREFIX) - 1, sha_hex, PYLOT_SHA256_HEX_LEN);

    uint8_t msg_hash[32];
    mbedtls_sha256((const unsigned char *)msg,
                   (sizeof(PYLOT_SIG_DOMAIN_PREFIX) - 1) + PYLOT_SHA256_HEX_LEN, msg_hash, 0);

    mbedtls_pk_context pk;
    mbedtls_pk_init(&pk);
    const char *pem = PYLOTOS_OTA_PUBKEY_PEM;
    int rc = mbedtls_pk_parse_public_key(&pk, (const unsigned char *)pem, strlen(pem) + 1);
    if (rc == 0) {
        rc = mbedtls_pk_verify(&pk, MBEDTLS_MD_SHA256, msg_hash, sizeof(msg_hash), der, der_len);
    }
    mbedtls_pk_free(&pk);
    return rc == 0;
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

static void nvs_get_str_safe(nvs_handle_t h, const char *key, char *dst, size_t cap) {
    if (dst == NULL || cap == 0) {
        return;
    }
    dst[0] = '\0';
    size_t len = cap;
    if (nvs_get_str(h, key, dst, &len) != ESP_OK) {
        dst[0] = '\0';
    }
}

/**
 * @brief Mirror Wi-Fi and static IP settings from `"pylotos":"cfg"` JSON into `pylot_ota`.
 *
 * Returns true if at least one SSID (`wifi_ssid` or `wifi2_ssid`) is available so
 * Recovery is guaranteed to have network credentials before rebooting into `ota_1`.
 */
static bool mirror_wifi_cfg_to_ota_nvs(nvs_handle_t ota_h) {
    char ssid1[33] = { 0 };
    char pass1[65] = { 0 };
    char ssid2[33] = { 0 };
    char pass2[65] = { 0 };
    char host[33] = { 0 };
    char ip_mode[16] = { 0 };
    char ip_addr[20] = { 0 };
    char ip_mask[20] = { 0 };
    char ip_gw[20] = { 0 };
    char ip_dns1[20] = { 0 };

    nvs_handle_t cfg_h = 0;
    if (nvs_open(PYLOT_CFG_NVS_NS, NVS_READONLY, &cfg_h) == ESP_OK) {
        size_t jlen = 0;
        if (nvs_get_str(cfg_h, PYLOT_CFG_NVS_KEY, NULL, &jlen) == ESP_OK && jlen > 2 &&
            jlen <= 4096) {
            char *jbuf = (char *)malloc(jlen);
            if (jbuf != NULL && nvs_get_str(cfg_h, PYLOT_CFG_NVS_KEY, jbuf, &jlen) == ESP_OK) {
                (void)pylot_ota_json_extract_str(jbuf, "wifi_ssid", ssid1, sizeof(ssid1));
                (void)pylot_ota_json_extract_str(jbuf, "wifi_pass", pass1, sizeof(pass1));
                (void)pylot_ota_json_extract_str(jbuf, "wifi2_ssid", ssid2, sizeof(ssid2));
                (void)pylot_ota_json_extract_str(jbuf, "wifi2_pass", pass2, sizeof(pass2));
                (void)pylot_ota_json_extract_str(jbuf, "hostname", host, sizeof(host));
                (void)pylot_ota_json_extract_str(jbuf, "ip_mode", ip_mode, sizeof(ip_mode));
                (void)pylot_ota_json_extract_str(jbuf, "ip_addr", ip_addr, sizeof(ip_addr));
                (void)pylot_ota_json_extract_str(jbuf, "ip_mask", ip_mask, sizeof(ip_mask));
                (void)pylot_ota_json_extract_str(jbuf, "ip_gw", ip_gw, sizeof(ip_gw));
                (void)pylot_ota_json_extract_str(jbuf, "ip_dns1", ip_dns1, sizeof(ip_dns1));
            }
            free(jbuf);
        }
        nvs_close(cfg_h);
    }

    if (ssid1[0] == '\0' && ssid2[0] == '\0') {
        /* Fall back to previously mirrored keys if present. */
        nvs_get_str_safe(ota_h, PYLOT_NVS_KEY_WIFI_SSID, ssid1, sizeof(ssid1));
        nvs_get_str_safe(ota_h, PYLOT_NVS_KEY_WIFI2_SSID, ssid2, sizeof(ssid2));
        return (ssid1[0] != '\0' || ssid2[0] != '\0');
    }

    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_WIFI_SSID, ssid1);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_WIFI_PASS, pass1);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_WIFI2_SSID, ssid2);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_WIFI2_PASS, pass2);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_HOSTNAME, host);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_IP_MODE, ip_mode);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_IP_ADDR, ip_addr);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_IP_MASK, ip_mask);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_IP_GW, ip_gw);
    (void)nvs_set_str(ota_h, PYLOT_NVS_KEY_IP_DNS1, ip_dns1);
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

    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_STATE, &ota_state_u8);
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_BOOT_FAILS, &boot_fails);
        (void)nvs_get_i32(h, PYLOT_NVS_KEY_LAST_ERR, &last_err);
        nvs_get_str_safe(h, PYLOT_NVS_KEY_LKG_URL, lkg_url, sizeof(lkg_url));
        nvs_close(h);
    }

    const char *run_lbl = (running != NULL) ? running->label : "none";
    const char *boot_lbl = (boot != NULL) ? boot->label : "none";
    const char *next_lbl = (ota0 != NULL) ? ota0->label : "ota_0";
    const char *st_str = ota_img_state_str(img_state);
    const char *fsm_str = pylot_ota_state_name(ota_state_u8);
    uint32_t ota0_sz = (ota0 != NULL) ? ota0->size : 0;
    uint32_t ota1_sz = (ota1 != NULL) ? ota1->size : 0;
    bool rec_present = partition_has_valid_app(ota1);

    mp_obj_t d = mp_obj_new_dict(15);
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
            char t_url[257] = { 0 };
            char t_sha[PYLOT_SHA256_HEX_LEN + 1] = { 0 };
            nvs_get_str_safe(h, PYLOT_NVS_KEY_TARGET_URL, t_url, sizeof(t_url));
            nvs_get_str_safe(h, PYLOT_NVS_KEY_TARGET_SHA, t_sha, sizeof(t_sha));
            if (t_url[0] != '\0' && t_sha[0] != '\0') {
                (void)nvs_set_str(h, PYLOT_NVS_KEY_LKG_URL, t_url);
                (void)nvs_set_str(h, PYLOT_NVS_KEY_LKG_SHA, t_sha);
            }
        }
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_STATE, PYLOT_OTA_IDLE);
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_RETRY, 0);
        (void)nvs_set_u8(h, PYLOT_NVS_KEY_BOOT_FAILS, 0);
        (void)nvs_set_i32(h, PYLOT_NVS_KEY_LAST_ERR, ESP_OK);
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

    (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_URL, url);
    (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_SHA, norm_sha);
    (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_SIG, sig ? sig : "");
    (void)nvs_set_u32(h, PYLOT_NVS_KEY_TARGET_SZ, (uint32_t)image_size);
    (void)nvs_set_u8(h, PYLOT_NVS_KEY_STATE, PYLOT_OTA_PULL_PENDING);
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
    mp_obj_dict_store(d, mp_obj_new_str("mode", 4), mp_obj_new_str("asym_pull", 9));
    mp_obj_dict_store(d, mp_obj_new_str("target_slot", 11), mp_obj_new_str("ota_0", 5));
    mp_obj_dict_store(d, mp_obj_new_str("ota_0_size", 10), mp_obj_new_int_from_uint(ota0->size));
    return d;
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

    (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_URL, "");
    (void)nvs_set_str(h, PYLOT_NVS_KEY_TARGET_SHA, norm_sha);
    (void)nvs_set_u32(h, PYLOT_NVS_KEY_TARGET_SZ, (uint32_t)image_size);
    (void)nvs_set_str(h, PYLOT_NVS_KEY_PUSH_TOK, tok);
    (void)nvs_set_u16(h, PYLOT_NVS_KEY_PUSH_PORT, (uint16_t)port);
    (void)nvs_set_u8(h, PYLOT_NVS_KEY_STATE, PYLOT_OTA_PUSH_PENDING);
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
    mp_obj_dict_store(d, mp_obj_new_str("mode", 4), mp_obj_new_str("asym_push", 9));
    mp_obj_dict_store(d, mp_obj_new_str("port", 4), mp_obj_new_int(port));
    mp_obj_dict_store(d, mp_obj_new_str("ota_0_size", 10), mp_obj_new_int_from_uint(ota0->size));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_stage_push_obj, 2, 5, sys_ota_stage_push);

/* =========================================================================
 * Recovery Self-Update (`sys_ota.update_recovery(url, sha256)`)
 * Writes ONLY into `ota_1`, NEVER switches active boot partition.
 * ========================================================================= */

typedef struct {
    const esp_partition_t *ota1;
    esp_ota_handle_t handle;
    mbedtls_sha256_context sha;
    bool began;
    size_t written;
    uint8_t hdr[PYLOT_HDR_CHECK_LEN];
    size_t hdr_len;
    esp_err_t err;
    const char *err_msg;
} rec_upd_ctx_t;

static esp_err_t rec_http_event_handler(esp_http_client_event_t *evt) {
    rec_upd_ctx_t *ctx = (rec_upd_ctx_t *)evt->user_data;
    if (ctx == NULL || evt->event_id != HTTP_EVENT_ON_DATA || evt->data_len <= 0) {
        return ESP_OK;
    }
    if (esp_http_client_get_status_code(evt->client) != 200) {
        return ESP_OK;
    }

    const uint8_t *data = (const uint8_t *)evt->data;
    size_t len = (size_t)evt->data_len;

    if (ctx->hdr_len < PYLOT_HDR_CHECK_LEN) {
        size_t take = PYLOT_HDR_CHECK_LEN - ctx->hdr_len;
        if (take > len) {
            take = len;
        }
        memcpy(ctx->hdr + ctx->hdr_len, data, take);
        ctx->hdr_len += take;
        if (ctx->hdr_len < PYLOT_HDR_CHECK_LEN) {
            return ESP_OK;
        }
        if (!pylot_ota_validate_app_header(ctx->hdr, ctx->hdr_len)) {
            ctx->err = ESP_ERR_INVALID_ARG;
            ctx->err_msg = "invalid recovery image header (expected recovery-<mcu>.bin)";
            return ctx->err;
        }
        esp_err_t berr = esp_ota_begin(ctx->ota1, OTA_WITH_SEQUENTIAL_WRITES, &ctx->handle);
        if (berr != ESP_OK) {
            ctx->err = berr;
            ctx->err_msg = "esp_ota_begin(ota_1) failed";
            return berr;
        }
        ctx->began = true;
        mbedtls_sha256_update(&ctx->sha, ctx->hdr, ctx->hdr_len);
        esp_err_t w0 = esp_ota_write(ctx->handle, ctx->hdr, ctx->hdr_len);
        if (w0 != ESP_OK) {
            ctx->err = w0;
            ctx->err_msg = "esp_ota_write(ota_1) failed";
            return w0;
        }
        ctx->written += ctx->hdr_len;
        data += take;
        len -= take;
        if (len == 0) {
            return ESP_OK;
        }
    }

    if (ctx->written + len > ctx->ota1->size) {
        ctx->err = ESP_ERR_INVALID_SIZE;
        ctx->err_msg = "recovery image exceeds ota_1 capacity";
        return ctx->err;
    }
    mbedtls_sha256_update(&ctx->sha, data, len);
    esp_err_t werr = esp_ota_write(ctx->handle, data, len);
    if (werr != ESP_OK) {
        ctx->err = werr;
        ctx->err_msg = "esp_ota_write(ota_1) failed";
        return werr;
    }
    ctx->written += len;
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
    ctx.ota1 = ota1;
    ctx.err = ESP_OK;
    mbedtls_sha256_init(&ctx.sha);
    mbedtls_sha256_starts(&ctx.sha, 0);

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
        mbedtls_sha256_free(&ctx.sha);
        mp_raise_OSError(ESP_ERR_NO_MEM);
    }

    PYLOT_GIL_EXIT();
    esp_err_t perr = esp_http_client_perform(client);
    PYLOT_GIL_ENTER();

    int status = esp_http_client_get_status_code(client);
    esp_http_client_cleanup(client);

    uint8_t digest[32];
    char got_sha[PYLOT_SHA256_HEX_LEN + 1];
    mbedtls_sha256_finish(&ctx.sha, digest);
    mbedtls_sha256_free(&ctx.sha);
    pylot_ota_digest_to_hex(digest, got_sha);

    if (ctx.err != ESP_OK || perr != ESP_OK || status != 200 || !ctx.began) {
        if (ctx.began) {
            PYLOT_GIL_EXIT();
            (void)esp_ota_abort(ctx.handle);
            PYLOT_GIL_ENTER();
        }
        raise_for_ota_err(ctx.err != ESP_OK ? ctx.err : (perr != ESP_OK ? perr : ESP_FAIL),
                          ctx.err_msg ? ctx.err_msg : "Recovery HTTPS download failed");
    }

    if (!pylot_ota_const_time_eq(got_sha, norm_sha)) {
        PYLOT_GIL_EXIT();
        (void)esp_ota_abort(ctx.handle);
        PYLOT_GIL_ENTER();
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery SHA-256 verification failed"));
    }

    PYLOT_GIL_EXIT();
    esp_err_t eerr = esp_ota_end(ctx.handle);
    PYLOT_GIL_ENTER();
    if (eerr != ESP_OK) {
        mp_raise_OSError(eerr);
    }

    return mp_obj_new_str(got_sha, PYLOT_SHA256_HEX_LEN);
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_ota_update_recovery_obj, sys_ota_update_recovery);

/* =========================================================================
 * Offline Streaming Recovery Flash into `ota_1` (e.g. from `/sd/pylotos-recovery.bin`)
 * ========================================================================= */

typedef struct {
    bool active;
    bool began;
    const esp_partition_t *ota1;
    esp_ota_handle_t handle;
    mbedtls_sha256_context sha;
    size_t expected_size;
    size_t written;
    char expected_sha[PYLOT_SHA256_HEX_LEN + 1];
    char expected_sig[PYLOT_SIG_HEX_LEN + 1];
    uint8_t hdr[PYLOT_HDR_CHECK_LEN];
    size_t hdr_len;
} rec_stream_ctx_t;

static rec_stream_ctx_t s_rec_stream = { 0 };

static void rec_stream_reset(bool abort_ota) {
    if (s_rec_stream.active) {
        if (abort_ota && s_rec_stream.began) {
            PYLOT_GIL_EXIT();
            (void)esp_ota_abort(s_rec_stream.handle);
            PYLOT_GIL_ENTER();
        }
        mbedtls_sha256_free(&s_rec_stream.sha);
    }
    memset(&s_rec_stream, 0, sizeof(s_rec_stream));
}

/**
 * @brief Python binding: `sys_ota.flash_recovery_begin(image_size, sha256, sig="") -> dict`
 */
static mp_obj_t sys_ota_flash_recovery_begin(size_t n_args, const mp_obj_t *args) {
    if (s_rec_stream.active) {
        rec_stream_reset(true);
    }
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
    if (image_size <= PYLOT_HDR_CHECK_LEN || (size_t)image_size > ota1->size) {
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery image size out of bounds for ota_1"));
    }

    memset(&s_rec_stream, 0, sizeof(s_rec_stream));
    s_rec_stream.active = true;
    s_rec_stream.ota1 = ota1;
    s_rec_stream.expected_size = (size_t)image_size;
    memcpy(s_rec_stream.expected_sha, norm_sha, sizeof(norm_sha));
    if (sig_in != NULL && sig_in[0] != '\0') {
        (void)pylot_ota_normalize_sig_hex(sig_in, s_rec_stream.expected_sig);
    }
    mbedtls_sha256_init(&s_rec_stream.sha);
    mbedtls_sha256_starts(&s_rec_stream.sha, 0);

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
    if (!s_rec_stream.active) {
        mp_raise_ValueError(MP_ERROR_TEXT("No active recovery flash session"));
    }
    mp_buffer_info_t bi;
    mp_get_buffer_raise(chunk_obj, &bi, MP_BUFFER_READ);
    const uint8_t *data = (const uint8_t *)bi.buf;
    size_t len = bi.len;
    if (len == 0) {
        return mp_obj_new_int_from_uint(s_rec_stream.written);
    }

    if (s_rec_stream.hdr_len < PYLOT_HDR_CHECK_LEN) {
        size_t take = PYLOT_HDR_CHECK_LEN - s_rec_stream.hdr_len;
        if (take > len) {
            take = len;
        }
        memcpy(s_rec_stream.hdr + s_rec_stream.hdr_len, data, take);
        s_rec_stream.hdr_len += take;
        if (s_rec_stream.hdr_len < PYLOT_HDR_CHECK_LEN) {
            return mp_obj_new_int_from_uint(s_rec_stream.written);
        }
        if (!pylot_ota_validate_app_header(s_rec_stream.hdr, s_rec_stream.hdr_len)) {
            rec_stream_reset(false);
            mp_raise_ValueError(MP_ERROR_TEXT("Invalid ESP-IDF app header (expected 0xE9 + 0xABCD5432)"));
        }
        PYLOT_GIL_EXIT();
        esp_err_t berr = esp_ota_begin(s_rec_stream.ota1, OTA_WITH_SEQUENTIAL_WRITES, &s_rec_stream.handle);
        PYLOT_GIL_ENTER();
        if (berr != ESP_OK) {
            rec_stream_reset(false);
            mp_raise_OSError(berr);
        }
        s_rec_stream.began = true;
        mbedtls_sha256_update(&s_rec_stream.sha, s_rec_stream.hdr, s_rec_stream.hdr_len);
        PYLOT_GIL_EXIT();
        esp_err_t w0 = esp_ota_write(s_rec_stream.handle, s_rec_stream.hdr, s_rec_stream.hdr_len);
        PYLOT_GIL_ENTER();
        if (w0 != ESP_OK) {
            rec_stream_reset(true);
            mp_raise_OSError(w0);
        }
        s_rec_stream.written += s_rec_stream.hdr_len;
        data += take;
        len -= take;
        if (len == 0) {
            return mp_obj_new_int_from_uint(s_rec_stream.written);
        }
    }

    if (s_rec_stream.written + len > s_rec_stream.expected_size ||
        s_rec_stream.written + len > s_rec_stream.ota1->size) {
        rec_stream_reset(true);
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery stream exceeds expected_size"));
    }

    mbedtls_sha256_update(&s_rec_stream.sha, data, len);
    PYLOT_GIL_EXIT();
    esp_err_t werr = esp_ota_write(s_rec_stream.handle, data, len);
    PYLOT_GIL_ENTER();
    if (werr != ESP_OK) {
        rec_stream_reset(true);
        mp_raise_OSError(werr);
    }
    s_rec_stream.written += len;
    return mp_obj_new_int_from_uint(s_rec_stream.written);
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_ota_flash_recovery_write_obj, sys_ota_flash_recovery_write);

/**
 * @brief Python binding: `sys_ota.flash_recovery_finish() -> str`
 */
static mp_obj_t sys_ota_flash_recovery_finish(void) {
    if (!s_rec_stream.active || !s_rec_stream.began) {
        rec_stream_reset(true);
        mp_raise_ValueError(MP_ERROR_TEXT("No active recovery flash stream to finish"));
    }
    if (s_rec_stream.written != s_rec_stream.expected_size) {
        rec_stream_reset(true);
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery stream truncated before expected_size"));
    }

    uint8_t digest[32];
    char got_sha[PYLOT_SHA256_HEX_LEN + 1];
    mbedtls_sha256_finish(&s_rec_stream.sha, digest);
    pylot_ota_digest_to_hex(digest, got_sha);

    if (!pylot_ota_const_time_eq(got_sha, s_rec_stream.expected_sha)) {
        rec_stream_reset(true);
        mp_raise_ValueError(MP_ERROR_TEXT("Recovery SHA-256 verification failed"));
    }

    esp_ota_handle_t h = s_rec_stream.handle;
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
            size_t new_cap = (ctx->cap == 0) ? 2048 : (ctx->cap * 2);
            while (new_cap < ctx->len + chunk_len) {
                new_cap *= 2;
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
        .buffer_size = 4096,
        .buffer_size_tx = 2048,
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
};
static MP_DEFINE_CONST_DICT(sys_ota_module_globals, sys_ota_module_globals_table);

const mp_obj_module_t mp_module_sys_ota = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&sys_ota_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_sys_ota, mp_module_sys_ota);
