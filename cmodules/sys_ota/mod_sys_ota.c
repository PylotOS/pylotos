/**
 * @file mod_sys_ota.c
 * @brief Native C Over-The-Air (OTA) module (`import sys_ota`) built on ESP-IDF.
 *
 * Implements both:
 * - Streaming Push OTA (`begin`, `write`, `finish`, `abort`) for LAN HTTP push
 *   from the browser Web Flasher without buffering a 2-3 MiB binary in RAM.
 * - Streaming HTTPS Pull OTA (`flash_url`) using `esp_http_client` + `esp_crt_bundle`
 *   with HTTP 302 redirect handling for GitHub Releases (`objects.githubusercontent.com`).
 *
 * Both paths share a single-flight session pipeline with:
 * - Incremental sector erase (`OTA_WITH_SEQUENTIAL_WRITES`) to avoid flash cache stalls.
 * - ESP-IDF app header verification (`0xE9` image magic + `0xABCD5432` app desc magic)
 *   so `*-full.bin` bootloader images are rejected immediately before flashing.
 * - Streaming mbedTLS SHA-256 verification and hardware bootloader rollback support.
 */

#include <ctype.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_https_ota.h"
#include "esp_ota_ops.h"
#include "mbedtls/sha256.h"

#include "py/mpthread.h"
#include "py/nlr.h"
#include "py/obj.h"
#include "py/runtime.h"

#define PYLOT_ESP_IMAGE_MAGIC       0xE9
#define PYLOT_ESP_APP_DESC_MAGIC    0xABCD5432u
#define PYLOT_HDR_CHECK_LEN         36
#define PYLOT_SHA256_HEX_LEN        64
#define PYLOT_PROGRESS_STEP_BYTES   16384

#if MICROPY_PY_THREAD
#define PYLOT_GIL_EXIT()  MP_THREAD_GIL_EXIT()
#define PYLOT_GIL_ENTER() MP_THREAD_GIL_ENTER()
#else
#define PYLOT_GIL_EXIT()
#define PYLOT_GIL_ENTER()
#endif

typedef struct {
    bool active;
    esp_ota_handle_t handle;
    const esp_partition_t *part;
    mbedtls_sha256_context sha;
    bool has_expected_sha;
    char expected_sha[PYLOT_SHA256_HEX_LEN + 1];
    size_t written;
    size_t expected_size;
    uint8_t hdr_buf[PYLOT_HDR_CHECK_LEN];
    size_t hdr_len;
} ota_session_t;

static ota_session_t s_ota = { 0 };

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

static bool normalize_sha256_hex(const char *src, char dst[PYLOT_SHA256_HEX_LEN + 1]) {
    if (src == NULL) {
        return false;
    }
    size_t len = strlen(src);
    if (len != PYLOT_SHA256_HEX_LEN) {
        return false;
    }
    for (size_t i = 0; i < PYLOT_SHA256_HEX_LEN; ++i) {
        unsigned char ch = (unsigned char)src[i];
        if (!isxdigit(ch)) {
            return false;
        }
        dst[i] = (char)tolower(ch);
    }
    dst[PYLOT_SHA256_HEX_LEN] = '\0';
    return true;
}

static void digest_to_hex(const uint8_t digest[32], char out[PYLOT_SHA256_HEX_LEN + 1]) {
    static const char hex_chars[] = "0123456789abcdef";
    for (size_t i = 0; i < 32; ++i) {
        out[i * 2] = hex_chars[(digest[i] >> 4) & 0x0F];
        out[i * 2 + 1] = hex_chars[digest[i] & 0x0F];
    }
    out[PYLOT_SHA256_HEX_LEN] = '\0';
}

static bool const_time_hex_eq(const char *a, const char *b) {
    uint8_t diff = 0;
    for (size_t i = 0; i < PYLOT_SHA256_HEX_LEN; ++i) {
        diff |= (uint8_t)a[i] ^ (uint8_t)b[i];
    }
    return diff == 0;
}

static void ota_session_abort_internal(void) {
    if (s_ota.active) {
        PYLOT_GIL_EXIT();
        (void)esp_ota_abort(s_ota.handle);
        PYLOT_GIL_ENTER();
        mbedtls_sha256_free(&s_ota.sha);
        memset(&s_ota, 0, sizeof(s_ota));
    }
}

static esp_err_t ota_session_begin_internal(size_t image_size, const char *expected_sha, const char **err_msg) {
    ota_session_abort_internal();

    if (expected_sha != NULL && expected_sha[0] != '\0') {
        if (!normalize_sha256_hex(expected_sha, s_ota.expected_sha)) {
            *err_msg = "sha256 must be a 64-character hex string";
            return ESP_ERR_INVALID_ARG;
        }
        s_ota.has_expected_sha = true;
    } else {
        s_ota.has_expected_sha = false;
    }

    const esp_partition_t *next = esp_ota_get_next_update_partition(NULL);
    if (next == NULL) {
        *err_msg = "no inactive OTA partition available";
        return ESP_ERR_NOT_FOUND;
    }
    /* Belt-and-suspenders guard: never write outside app ota_0/ota_1 (protect /apps and nvs) */
    if (next->type != ESP_PARTITION_TYPE_APP ||
        (next->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_0 &&
         next->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_1)) {
        *err_msg = "refusing to write non-OTA partition";
        return ESP_ERR_OTA_VALIDATE_FAILED;
    }
    if (image_size > 0 && image_size > next->size) {
        *err_msg = "firmware image exceeds OTA slot size";
        return ESP_ERR_INVALID_SIZE;
    }

    esp_ota_handle_t handle = 0;
    PYLOT_GIL_EXIT();
    esp_err_t err = esp_ota_begin(next, OTA_WITH_SEQUENTIAL_WRITES, &handle);
    PYLOT_GIL_ENTER();
    if (err != ESP_OK) {
        *err_msg = "esp_ota_begin failed";
        return err;
    }

    s_ota.active = true;
    s_ota.handle = handle;
    s_ota.part = next;
    s_ota.written = 0;
    s_ota.expected_size = image_size;
    s_ota.hdr_len = 0;
    mbedtls_sha256_init(&s_ota.sha);
    mbedtls_sha256_starts(&s_ota.sha, 0);
    return ESP_OK;
}

static esp_err_t ota_session_write_internal(const uint8_t *data, size_t len, const char **err_msg) {
    if (!s_ota.active || s_ota.part == NULL) {
        *err_msg = "no active OTA session";
        return ESP_ERR_INVALID_STATE;
    }
    if (len == 0) {
        return ESP_OK;
    }
    if (s_ota.written + len > s_ota.part->size) {
        *err_msg = "firmware write exceeds OTA slot size";
        return ESP_ERR_INVALID_SIZE;
    }

    if (s_ota.hdr_len < PYLOT_HDR_CHECK_LEN) {
        size_t copy_len = PYLOT_HDR_CHECK_LEN - s_ota.hdr_len;
        if (copy_len > len) {
            copy_len = len;
        }
        memcpy(s_ota.hdr_buf + s_ota.hdr_len, data, copy_len);
        s_ota.hdr_len += copy_len;

        if (s_ota.hdr_len >= 1 && s_ota.hdr_buf[0] != PYLOT_ESP_IMAGE_MAGIC) {
            *err_msg = "invalid ESP image magic (expected 0xE9)";
            return ESP_ERR_INVALID_ARG;
        }
        if (s_ota.hdr_len >= PYLOT_HDR_CHECK_LEN) {
            uint32_t app_magic = (uint32_t)s_ota.hdr_buf[32]
                | ((uint32_t)s_ota.hdr_buf[33] << 8)
                | ((uint32_t)s_ota.hdr_buf[34] << 16)
                | ((uint32_t)s_ota.hdr_buf[35] << 24);
            if (app_magic != PYLOT_ESP_APP_DESC_MAGIC) {
                *err_msg = "not an ESP-IDF OTA app image (expected *-ota.bin, got bootloader/full.bin)";
                return ESP_ERR_INVALID_ARG;
            }
        }
    }

    mbedtls_sha256_update(&s_ota.sha, data, len);

    PYLOT_GIL_EXIT();
    esp_err_t err = esp_ota_write(s_ota.handle, data, len);
    PYLOT_GIL_ENTER();
    if (err != ESP_OK) {
        *err_msg = "esp_ota_write failed";
        return err;
    }

    s_ota.written += len;
    return ESP_OK;
}

static esp_err_t ota_session_finish_internal(
    bool set_boot,
    char out_hex[PYLOT_SHA256_HEX_LEN + 1],
    const char **err_msg
) {
    if (!s_ota.active || s_ota.part == NULL) {
        *err_msg = "no active OTA session";
        return ESP_ERR_INVALID_STATE;
    }
    if (s_ota.written < PYLOT_HDR_CHECK_LEN) {
        ota_session_abort_internal();
        *err_msg = "firmware image is empty or truncated";
        return ESP_ERR_INVALID_ARG;
    }
    if (s_ota.expected_size > 0 && s_ota.written != s_ota.expected_size) {
        ota_session_abort_internal();
        *err_msg = "firmware byte count mismatch";
        return ESP_ERR_INVALID_SIZE;
    }

    uint8_t digest[32];
    mbedtls_sha256_finish(&s_ota.sha, digest);
    digest_to_hex(digest, out_hex);

    if (s_ota.has_expected_sha && !const_time_hex_eq(out_hex, s_ota.expected_sha)) {
        ota_session_abort_internal();
        *err_msg = "OTA SHA-256 verification failed";
        return ESP_ERR_INVALID_ARG;
    }

    esp_ota_handle_t handle = s_ota.handle;
    const esp_partition_t *part = s_ota.part;
    mbedtls_sha256_free(&s_ota.sha);
    memset(&s_ota, 0, sizeof(s_ota));

    PYLOT_GIL_EXIT();
    esp_err_t err = esp_ota_end(handle);
    if (err == ESP_OK && set_boot) {
        err = esp_ota_set_boot_partition(part);
    }
    PYLOT_GIL_ENTER();

    if (err != ESP_OK) {
        *err_msg = "esp_ota_end or set_boot_partition failed";
        return err;
    }
    return ESP_OK;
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
    const esp_partition_t *next = esp_ota_get_next_update_partition(NULL);

    esp_ota_img_states_t state = ESP_OTA_IMG_UNDEFINED;
    if (running != NULL) {
        (void)esp_ota_get_state_partition(running, &state);
    }

    const char *run_lbl = (running != NULL) ? running->label : "none";
    const char *boot_lbl = (boot != NULL) ? boot->label : "none";
    const char *next_lbl = (next != NULL) ? next->label : "none";
    const char *st_str = ota_state_str(state);
    uint32_t slot_size = (next != NULL) ? next->size : 0;

    mp_obj_t d = mp_obj_new_dict(6);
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
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_slot_size),
        mp_obj_new_int_from_uint(slot_size));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_status_obj, sys_ota_status);

/**
 * @brief Python binding: `sys_ota.confirm_boot() -> bool`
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
 * @brief Python binding: `sys_ota.begin(image_size=0, sha256=None) -> dict`
 */
static mp_obj_t sys_ota_begin(size_t n_args, const mp_obj_t *args) {
    mp_int_t image_size = (n_args >= 1) ? mp_obj_get_int(args[0]) : 0;
    if (image_size < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("image_size must be non-negative"));
    }
    const char *sha = NULL;
    if (n_args >= 2 && args[1] != mp_const_none) {
        sha = mp_obj_str_get_str(args[1]);
    }
    const char *err_msg = "OTA begin failed";
    esp_err_t err = ota_session_begin_internal((size_t)image_size, sha, &err_msg);
    if (err != ESP_OK) {
        raise_for_ota_err(err, err_msg);
    }
    mp_obj_t d = mp_obj_new_dict(2);
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_slot),
        mp_obj_new_str(s_ota.part->label, strlen(s_ota.part->label)));
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_slot_size),
        mp_obj_new_int_from_uint(s_ota.part->size));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_begin_obj, 0, 2, sys_ota_begin);

/**
 * @brief Python binding: `sys_ota.write(buf) -> int`
 */
static mp_obj_t sys_ota_write(mp_obj_t buf_obj) {
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_obj, &bufinfo, MP_BUFFER_READ);
    const char *err_msg = "OTA write failed";
    esp_err_t err = ota_session_write_internal((const uint8_t *)bufinfo.buf, bufinfo.len, &err_msg);
    if (err != ESP_OK) {
        ota_session_abort_internal();
        raise_for_ota_err(err, err_msg);
    }
    return mp_obj_new_int_from_uint((mp_uint_t)s_ota.written);
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_ota_write_obj, sys_ota_write);

/**
 * @brief Python binding: `sys_ota.finish(set_boot=True) -> str`
 */
static mp_obj_t sys_ota_finish(size_t n_args, const mp_obj_t *args) {
    bool set_boot = (n_args >= 1) ? mp_obj_is_true(args[0]) : true;
    char hex[PYLOT_SHA256_HEX_LEN + 1];
    const char *err_msg = "OTA finish failed";
    esp_err_t err = ota_session_finish_internal(set_boot, hex, &err_msg);
    if (err != ESP_OK) {
        raise_for_ota_err(err, err_msg);
    }
    return mp_obj_new_str(hex, PYLOT_SHA256_HEX_LEN);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_finish_obj, 0, 1, sys_ota_finish);

/**
 * @brief Python binding: `sys_ota.abort() -> None`
 */
static mp_obj_t sys_ota_abort(void) {
    ota_session_abort_internal();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_abort_obj, sys_ota_abort);

typedef struct {
    const char *expected_sha;
    mp_obj_t progress_cb;
    bool started;
    size_t content_len;
    size_t last_cb_bytes;
    esp_err_t err;
    const char *err_msg;
    mp_obj_t py_exc;
} http_pull_ctx_t;

static esp_err_t http_ota_event_handler(esp_http_client_event_t *evt) {
    http_pull_ctx_t *ctx = (http_pull_ctx_t *)evt->user_data;
    if (ctx == NULL || evt->event_id != HTTP_EVENT_ON_DATA || evt->data_len <= 0) {
        return ESP_OK;
    }

    int status = esp_http_client_get_status_code(evt->client);
    if (status != 200) {
        /* Ignore intermediate 301/302 redirect HTML bodies before the final target. */
        return ESP_OK;
    }

    PYLOT_GIL_ENTER();
    if (!ctx->started) {
        int64_t clen = esp_http_client_get_content_length(evt->client);
        ctx->content_len = (clen > 0) ? (size_t)clen : 0;
        const char *msg = "OTA begin failed";
        esp_err_t berr = ota_session_begin_internal(ctx->content_len, ctx->expected_sha, &msg);
        if (berr != ESP_OK) {
            ctx->err = berr;
            ctx->err_msg = msg;
            PYLOT_GIL_EXIT();
            return berr;
        }
        ctx->started = true;
    }

    const char *wmsg = "OTA write failed";
    esp_err_t werr = ota_session_write_internal((const uint8_t *)evt->data, (size_t)evt->data_len, &wmsg);
    if (werr != ESP_OK) {
        ctx->err = werr;
        ctx->err_msg = wmsg;
        PYLOT_GIL_EXIT();
        return werr;
    }

    if (ctx->progress_cb != mp_const_none) {
        size_t total = ctx->content_len;
        bool should_cb = (s_ota.written - ctx->last_cb_bytes >= PYLOT_PROGRESS_STEP_BYTES)
            || (total > 0 && s_ota.written >= total);
        if (should_cb) {
            ctx->last_cb_bytes = s_ota.written;
            nlr_buf_t nlr;
            if (nlr_push(&nlr) == 0) {
                mp_call_function_2(
                    ctx->progress_cb,
                    mp_obj_new_int_from_uint((mp_uint_t)s_ota.written),
                    mp_obj_new_int_from_uint((mp_uint_t)total)
                );
                nlr_pop();
            } else {
                ctx->py_exc = MP_OBJ_FROM_PTR(nlr.ret_val);
                ctx->err = ESP_FAIL;
                ctx->err_msg = "progress callback raised";
                PYLOT_GIL_EXIT();
                return ESP_FAIL;
            }
        }
    }

    PYLOT_GIL_EXIT();
    return ESP_OK;
}

/**
 * @brief Python binding: `sys_ota.flash_url(url, sha256=None, progress_cb=None) -> str`
 *
 * Streams a `*-ota.bin` firmware image over HTTPS (verified via `esp_crt_bundle_attach`)
 * into the inactive OTA partition, checks SHA-256, and sets it as the next boot slot.
 */
static mp_obj_t sys_ota_flash_url(size_t n_args, const mp_obj_t *args) {
    (void)esp_https_ota_begin;
    const char *url = mp_obj_str_get_str(args[0]);
    if (strncmp(url, "https://", 8) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("OTA pull URL must use https://"));
    }

    const char *sha = NULL;
    if (n_args >= 2 && args[1] != mp_const_none) {
        sha = mp_obj_str_get_str(args[1]);
        char norm[PYLOT_SHA256_HEX_LEN + 1];
        if (sha[0] != '\0' && !normalize_sha256_hex(sha, norm)) {
            mp_raise_ValueError(MP_ERROR_TEXT("sha256 must be a 64-character hex string"));
        }
    }

    mp_obj_t progress_cb = (n_args >= 3) ? args[2] : mp_const_none;
    if (progress_cb != mp_const_none && !mp_obj_is_callable(progress_cb)) {
        mp_raise_TypeError(MP_ERROR_TEXT("progress_cb must be callable"));
    }

    http_pull_ctx_t ctx = {
        .expected_sha = sha,
        .progress_cb = progress_cb,
        .started = false,
        .content_len = 0,
        .last_cb_bytes = 0,
        .err = ESP_OK,
        .err_msg = NULL,
        .py_exc = MP_OBJ_NULL,
    };

    esp_http_client_config_t cfg = {
        .url = url,
        .crt_bundle_attach = esp_crt_bundle_attach,
        .timeout_ms = 30000,
        .buffer_size = 4096,
        .buffer_size_tx = 2048,
        .max_redirection_count = 5,
        .event_handler = http_ota_event_handler,
        .user_data = &ctx,
    };

    esp_http_client_handle_t client = esp_http_client_init(&cfg);
    if (client == NULL) {
        mp_raise_OSError(ESP_ERR_NO_MEM);
    }

    PYLOT_GIL_EXIT();
    esp_err_t perform_err = esp_http_client_perform(client);
    PYLOT_GIL_ENTER();

    int status = esp_http_client_get_status_code(client);
    esp_http_client_cleanup(client);

    if (ctx.py_exc != MP_OBJ_NULL) {
        ota_session_abort_internal();
        nlr_raise(MP_OBJ_TO_PTR(ctx.py_exc));
    }
    if (ctx.err != ESP_OK) {
        ota_session_abort_internal();
        raise_for_ota_err(ctx.err, ctx.err_msg ? ctx.err_msg : "OTA pull write failed");
    }
    if (perform_err != ESP_OK) {
        ota_session_abort_internal();
        mp_raise_OSError(perform_err);
    }
    if (status != 200 || !ctx.started) {
        ota_session_abort_internal();
        mp_raise_msg_varg(&mp_type_OSError, MP_ERROR_TEXT("HTTPS OTA HTTP status %d"), status);
    }

    char hex[PYLOT_SHA256_HEX_LEN + 1];
    const char *fmsg = "OTA finish failed";
    esp_err_t ferr = ota_session_finish_internal(true, hex, &fmsg);
    if (ferr != ESP_OK) {
        raise_for_ota_err(ferr, fmsg);
    }
    return mp_obj_new_str(hex, PYLOT_SHA256_HEX_LEN);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_ota_flash_url_obj, 1, 3, sys_ota_flash_url);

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
    if (evt->event_id == HTTP_EVENT_ON_HEADER && evt->header_key != NULL && evt->header_value != NULL) {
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
 *
 * Performs a verified-TLS HTTPS GET request using ESP-IDF's `esp_crt_bundle_attach`,
 * supporting `Authorization` / `If-None-Match` headers and `304 Not Modified` responses.
 */
static mp_obj_t sys_ota_http_get(size_t n_args, const mp_obj_t *args) {
    const char *url = mp_obj_str_get_str(args[0]);
    if (strncmp(url, "https://", 8) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("URL must use https://"));
    }

    mp_int_t max_bytes = (n_args >= 3 && args[2] != mp_const_none) ? mp_obj_get_int(args[2]) : 65536;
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
        .buffer_size_tx = 2048,
        .max_redirection_count = 3,
        .user_agent = "PylotOS-GitSync/1.0",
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

    mp_obj_t body_obj = (ctx.buf != NULL && ctx.len > 0)
        ? mp_obj_new_bytes(ctx.buf, ctx.len)
        : mp_const_empty_bytes;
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
    { MP_ROM_QSTR(MP_QSTR___name__),     MP_ROM_QSTR(MP_QSTR_sys_ota) },
    { MP_ROM_QSTR(MP_QSTR_status),       MP_ROM_PTR(&sys_ota_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_confirm_boot), MP_ROM_PTR(&sys_ota_confirm_boot_obj) },
    { MP_ROM_QSTR(MP_QSTR_rollback),     MP_ROM_PTR(&sys_ota_rollback_obj) },
    { MP_ROM_QSTR(MP_QSTR_begin),        MP_ROM_PTR(&sys_ota_begin_obj) },
    { MP_ROM_QSTR(MP_QSTR_write),        MP_ROM_PTR(&sys_ota_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_finish),       MP_ROM_PTR(&sys_ota_finish_obj) },
    { MP_ROM_QSTR(MP_QSTR_abort),        MP_ROM_PTR(&sys_ota_abort_obj) },
    { MP_ROM_QSTR(MP_QSTR_flash_url),    MP_ROM_PTR(&sys_ota_flash_url_obj) },
    { MP_ROM_QSTR(MP_QSTR_http_get),     MP_ROM_PTR(&sys_ota_http_get_obj) },
};
static MP_DEFINE_CONST_DICT(sys_ota_module_globals, sys_ota_module_globals_table);

const mp_obj_module_t mp_module_sys_ota = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&sys_ota_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_sys_ota, mp_module_sys_ota);
