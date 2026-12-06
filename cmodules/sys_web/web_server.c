/**
 * @file web_server.c
 * @brief Native C dual-core HTTP (`:80/:8080`) and HTTPS (`:443/:8443`) App & Admin
 *        Web Servers plus shared TLS/ECDSA-P256 helpers running on Core 0.
 *
 * Runs completely off the MicroPython GIL on Core 0 (`PRO_CPU` on dual-core ESP32/S3):
 * - Unified `web_srv_slot_t` lifecycle for both App Dashboard (`:80/:443`) and Admin Control Center (`:8080/:8443`).
 * - Serves pre-gzipped SPAs directly from Flash `rodata`.
 * - Answers `GET /api/ui/state?since=<rev>` directly from a mutex-protected C cache (`< 0.5 ms`).
 * - Queues browser widget interactions (`POST /api/ui/event`) to Core 1 via FreeRTOS queue.
 * - Transfers Admin RPC payloads via exact-size heap ownership (`sys_admin_take_rpc`) with zero static `.bss`.
 * - Responds to Let's Encrypt `HTTP-01` challenges at `/.well-known/acme-challenge/<token>`.
 * - Persists ECDSA P-256 certs/keys in NVS (`pylotos_tls`) and supports zero-reboot TLS hot-reload.
 */

#include "sys_web_internal.h"
#include "acme_helpers.h"

#ifndef PYLOTOS_MOD_WEB_UI
#define PYLOTOS_MOD_WEB_UI 1
#endif
#ifndef PYLOTOS_MOD_WEB_ADMIN
#define PYLOTOS_MOD_WEB_ADMIN 1
#endif
#ifndef PYLOTOS_MOD_ACME
#define PYLOTOS_MOD_ACME 1
#endif

#if PYLOTOS_MOD_WEB_ADMIN
#include "admin_assets.h"
#endif
#include "ssh_helpers.h"
#if PYLOTOS_MOD_WEB_UI
#include "webui_assets.h"
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>

#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "freertos/idf_additions.h"
#include "esp_http_server.h"
#ifdef CONFIG_ESP_HTTPS_SERVER_ENABLE
#include "esp_https_server.h"
#endif
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_system.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "mbedtls/ctr_drbg.h"
#include "mbedtls/ecp.h"
#include "mbedtls/entropy.h"
#include "mbedtls/oid.h"
#include "mbedtls/pk.h"
#include "mbedtls/version.h"
#include "mbedtls/x509_crt.h"

static const char *TAG = "pylotos_web";

/* Keep at least ~20-32 KiB of DMA-capable internal DRAM free for Wi-Fi/lwIP RX/TX
 * buffers on 0-PSRAM boards (e.g. Cardputer ADV, ESP32-C3/C6) so TLS servers never
 * starve Wi-Fi packets or trigger OOM loops. */
#if defined(CONFIG_SPIRAM) && CONFIG_SPIRAM
#define PYLOT_HTTP_STACK_SIZE       6144
#define PYLOT_HTTP_MAX_SOCKETS      5
#define PYLOT_ADMIN_HTTP_MAX_SOCK   4
#else
#define PYLOT_HTTP_STACK_SIZE       4608
#define PYLOT_HTTP_MAX_SOCKETS      3
#define PYLOT_ADMIN_HTTP_MAX_SOCK   3
#endif
#define PYLOT_HTTPS_MIN_DMA_BYTES   36864u
#define PYLOT_HTTPS_MIN_BLOCK_BYTES 24576u

static bool has_dma_headroom_for_https(uint16_t port) {
    size_t dma_free = heap_caps_get_free_size(MALLOC_CAP_DMA);
    size_t dma_blk = heap_caps_get_largest_free_block(MALLOC_CAP_DMA);
    if (dma_free < PYLOT_HTTPS_MIN_DMA_BYTES || dma_blk < PYLOT_HTTPS_MIN_BLOCK_BYTES) {
        ESP_LOGW(TAG,
                 "Skipping HTTPS on :%u: low DMA RAM (free=%u, block=%u) - preserving Wi-Fi headroom",
                 (unsigned)port, (unsigned)dma_free, (unsigned)dma_blk);
        return false;
    }
    return true;
}

typedef struct {
    uint16_t default_port;
    uint16_t ctrl_port;
    uint16_t max_uri_handlers;
    uint16_t max_open_sockets;
} web_proto_spec_t;

typedef struct {
    const char *label;
    web_proto_spec_t http;
    web_proto_spec_t https;
    void (*register_routes)(httpd_handle_t srv, bool is_http);
    const uint8_t *index_gz;
    size_t index_gz_len;
    bool count_reqs;
    httpd_handle_t http_srv;
    httpd_handle_t https_srv;
    sys_admin_cfg_t cfg;
} web_srv_slot_t;

static void register_routes(httpd_handle_t srv, bool is_http);
#if PYLOTOS_MOD_WEB_ADMIN
static void register_admin_routes(httpd_handle_t srv, bool is_http);
#else
static void register_admin_routes(httpd_handle_t srv, bool is_http) {
    (void)srv;
    (void)is_http;
}
#endif

static SemaphoreHandle_t s_lock = NULL;
static QueueHandle_t s_evt_queue = NULL;

static web_srv_slot_t s_web_slot = {
    .label = "App",
    .http  = { .default_port = 80,   .ctrl_port = 32768, .max_uri_handlers = 18, .max_open_sockets = PYLOT_HTTP_MAX_SOCKETS },
    .https = { .default_port = 443,  .ctrl_port = 32769, .max_uri_handlers = 10, .max_open_sockets = 3 },
    .register_routes = register_routes,
#if PYLOTOS_MOD_WEB_UI
    .index_gz = PYLOT_WEBUI_INDEX_GZ,
    .index_gz_len = sizeof(PYLOT_WEBUI_INDEX_GZ),
#else
    .index_gz = NULL,
    .index_gz_len = 0,
#endif
    .count_reqs = true,
    .cfg = { .http_enabled = true, .http_port = 80, .https_enabled = false, .https_port = 443, .redirect_https = false, .allow_self_signed = true },
};
static char s_web_auth_token[65] = { 0 };

static web_srv_slot_t s_admin_slot = {
    .label = "Admin",
    .http  = { .default_port = 8080, .ctrl_port = 32770, .max_uri_handlers = 12, .max_open_sockets = PYLOT_ADMIN_HTTP_MAX_SOCK },
    .https = { .default_port = 8443, .ctrl_port = 32771, .max_uri_handlers = 12, .max_open_sockets = 3 },
    .register_routes = register_admin_routes,
#if PYLOTOS_MOD_WEB_ADMIN
    .index_gz = PYLOT_ADMIN_INDEX_GZ,
    .index_gz_len = sizeof(PYLOT_ADMIN_INDEX_GZ),
#else
    .index_gz = NULL,
    .index_gz_len = 0,
#endif
    .count_reqs = false,
    .cfg = { .http_enabled = true, .http_port = 8080, .https_enabled = false, .https_port = 8443, .redirect_https = false, .allow_self_signed = true },
};

/* Core 0 (:8080/:8443) <-> Core 1 (MicroPython AdminController) ownership-transfer RPC mailbox */
static SemaphoreHandle_t s_rpc_call_lock = NULL;
static SemaphoreHandle_t s_rpc_resp_sem = NULL;
static uint32_t s_rpc_seq = 0;
static uint32_t s_rpc_active_id = 0;
static bool s_rpc_abort = false;
static sys_admin_rpc_req_t *s_rpc_req = NULL; /* non-NULL == pending for Core 1 */
static uint32_t s_rpc_resp_id = 0;
static int s_rpc_resp_status = 500;
static char *s_rpc_resp_buf = NULL;
static size_t s_rpc_resp_len = 0;

/* Cached UI JSON snapshot published from MicroPython (Core 1) -> served on Core 0 */
static char *s_ui_json = NULL;
static size_t s_ui_json_len = 0;
static uint32_t s_ui_rev = 0;
static uint32_t s_req_count = 0;

/* Active TLS PEM buffers (owned in heap, NUL-terminated; len includes NUL for mbedTLS) */
static char *s_cert_pem = NULL;
static size_t s_cert_pem_len = 0;
static char *s_key_pem = NULL;
static size_t s_key_pem_len = 0;
static bool s_cert_self_signed = false;

/* Dynamic HTTP-01 challenge slot (allocated only during active Let's Encrypt HTTP-01) */
static char *s_http01_token = NULL;
static char *s_http01_key_auth = NULL;

typedef struct {
    char payload[PYLOT_UI_EVT_MAX_BYTES];
} ui_evt_item_t;

static void ensure_sync_primitives(void) {
    if (s_lock == NULL) {
        s_lock = xSemaphoreCreateRecursiveMutex();
    }
    if (s_evt_queue == NULL) {
        s_evt_queue = xQueueCreate(PYLOT_UI_EVT_QUEUE_LEN, sizeof(ui_evt_item_t));
    }
    if (s_rpc_call_lock == NULL) {
        s_rpc_call_lock = xSemaphoreCreateMutex();
    }
    if (s_rpc_resp_sem == NULL) {
        s_rpc_resp_sem = xSemaphoreCreateBinary();
    }
}

static esp_err_t open_tls_nvs(nvs_open_mode_t mode, nvs_handle_t *out) {
    esp_err_t err = nvs_open(PYLOT_TLS_NVS_NS, mode, out);
    if (err == ESP_ERR_NVS_NOT_INITIALIZED) {
        (void)nvs_flash_init();
        err = nvs_open(PYLOT_TLS_NVS_NS, mode, out);
    }
    return err;
}

static int recv_full_body(httpd_req_t *req, char *dst, int len) {
    int got = 0;
    while (got < len) {
        int r = httpd_req_recv(req, dst + got, len - got);
        if (r <= 0) {
            if (r == HTTPD_SOCK_ERR_TIMEOUT) {
                continue;
            }
            return -1;
        }
        got += r;
    }
    dst[got] = '\0';
    return got;
}

static char *dup_capped(const char *s, size_t max_len) {
    if (s == NULL || s[0] == '\0') {
        return NULL;
    }
    size_t n = strlen(s);
    if (n > max_len) {
        n = max_len;
    }
    char *copy = (char *)malloc(n + 1u);
    if (copy != NULL) {
        memcpy(copy, s, n);
        copy[n] = '\0';
    }
    return copy;
}

/* ========================================================================== */
/* Shared ECDSA P-256 Key Persistence & Signing Helpers (ACME + SSHv2)        */
/* ========================================================================== */

bool sys_web_load_or_create_ec_key(const char *nvs_key, mbedtls_pk_context *pk,
                                   mbedtls_ctr_drbg_context *drbg) {
    if (nvs_key == NULL || pk == NULL || drbg == NULL) {
        return false;
    }
    char *pem = (char *)malloc(PYLOT_KEY_PEM_MAX);
    if (pem == NULL) {
        return false;
    }

    nvs_handle_t h;
    size_t plen = PYLOT_KEY_PEM_MAX;
    bool loaded = false;
    if (open_tls_nvs(NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_str(h, nvs_key, pem, &plen) == ESP_OK && plen > 64u) {
#if MBEDTLS_VERSION_MAJOR >= 3
            if (mbedtls_pk_parse_key(pk, (const unsigned char *)pem, plen, NULL, 0,
                                     mbedtls_ctr_drbg_random, drbg) == 0) {
                loaded = true;
            }
#else
            if (mbedtls_pk_parse_key(pk, (const unsigned char *)pem, plen, NULL, 0) == 0) {
                loaded = true;
            }
#endif
        }
        nvs_close(h);
    }
    if (loaded) {
        free(pem);
        return true;
    }

    mbedtls_pk_free(pk);
    mbedtls_pk_init(pk);
    if (mbedtls_pk_setup(pk, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) != 0 ||
        mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(*pk),
                            mbedtls_ctr_drbg_random, drbg) != 0) {
        free(pem);
        return false;
    }
    memset(pem, 0, PYLOT_KEY_PEM_MAX);
    if (mbedtls_pk_write_key_pem(pk, (unsigned char *)pem, PYLOT_KEY_PEM_MAX) != 0) {
        free(pem);
        return false;
    }
    if (open_tls_nvs(NVS_READWRITE, &h) == ESP_OK) {
        (void)nvs_set_str(h, nvs_key, pem);
        (void)nvs_commit(h);
        nvs_close(h);
    }
    free(pem);
    return true;
}

bool sys_web_ec_pubkey_uncompressed(mbedtls_pk_context *pk, uint8_t out_q[65]) {
    if (pk == NULL || out_q == NULL) {
        return false;
    }
    uint8_t der[160];
    int dlen = mbedtls_pk_write_pubkey_der(pk, der, sizeof(der));
    if (dlen < 65) {
        return false;
    }
    /* SubjectPublicKeyInfo for P-256 always ends with 0x04 || X(32) || Y(32) */
    const uint8_t *pt = &der[sizeof(der) - 65u];
    if (pt[0] != 0x04u) {
        return false;
    }
    memcpy(out_q, pt, 65u);
    return true;
}

bool sys_web_ec_sign_rs(mbedtls_pk_context *pk, mbedtls_ctr_drbg_context *drbg,
                        const uint8_t digest[32], uint8_t out_rs[64]) {
    if (pk == NULL || drbg == NULL || digest == NULL || out_rs == NULL) {
        return false;
    }
    uint8_t sig_der[128];
    size_t sig_der_len = 0;
#if MBEDTLS_VERSION_MAJOR >= 3
    if (mbedtls_pk_sign(pk, MBEDTLS_MD_SHA256, digest, 32u,
                        sig_der, sizeof(sig_der), &sig_der_len,
                        mbedtls_ctr_drbg_random, drbg) != 0) {
        return false;
    }
#else
    if (mbedtls_pk_sign(pk, MBEDTLS_MD_SHA256, digest, 32u,
                        sig_der, &sig_der_len, mbedtls_ctr_drbg_random, drbg) != 0) {
        return false;
    }
#endif
    return sys_web_ecdsa_der_to_rs(sig_der, sig_der_len, out_rs);
}

/* ========================================================================== */
/* Shared HTTP Handlers & Slot Helpers                                        */
/* ========================================================================== */

static void set_common_cors_headers(httpd_req_t *req) {
    httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Methods", "GET, POST, OPTIONS");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Headers", "Content-Type, X-Pylot-Token");
    httpd_resp_set_hdr(req, "Access-Control-Expose-Headers", "X-Pylot-UI-Rev");
    httpd_resp_set_hdr(req, "Access-Control-Allow-Private-Network", "true");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
}

static esp_err_t h_options(httpd_req_t *req) {
    set_common_cors_headers(req);
    httpd_resp_set_status(req, "204 No Content");
    return httpd_resp_send(req, NULL, 0);
}

static esp_err_t h_favicon(httpd_req_t *req) {
    httpd_resp_set_type(req, "image/svg+xml");
    httpd_resp_set_hdr(req, "Cache-Control", "public, max-age=86400");
#if PYLOTOS_MOD_WEB_UI
    return httpd_resp_send(req, (const char *)PYLOT_WEBUI_FAVICON_SVG,
                           (ssize_t)PYLOT_WEBUI_FAVICON_SVG_LEN);
#else
    static const char empty_svg[] = "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 16 16\"/>";
    return httpd_resp_send(req, empty_svg, HTTPD_RESP_USE_STRLEN);
#endif
}

static esp_err_t h_acme_http01(httpd_req_t *req) {
    const char *prefix = "/.well-known/acme-challenge/";
    size_t plen = strlen(prefix);
    if (strncmp(req->uri, prefix, plen) != 0) {
        httpd_resp_send_err(req, HTTPD_404_NOT_FOUND, "Not found");
        return ESP_OK;
    }
    const char *req_tok = req->uri + plen;
    char resp_buf[256] = { 0 };
    bool matched = false;

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (s_http01_token != NULL && s_http01_key_auth != NULL &&
        strcmp(req_tok, s_http01_token) == 0) {
        strncpy(resp_buf, s_http01_key_auth, sizeof(resp_buf) - 1u);
        matched = true;
    }
    xSemaphoreGiveRecursive(s_lock);

    if (!matched) {
        httpd_resp_send_err(req, HTTPD_404_NOT_FOUND, "No matching ACME challenge");
        return ESP_OK;
    }
    httpd_resp_set_type(req, "text/plain");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_send(req, resp_buf, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t redirect_to_https(httpd_req_t *req, uint16_t https_port) {
    char host[128] = { 0 };
    if (httpd_req_get_hdr_value_str(req, "Host", host, sizeof(host)) != ESP_OK || host[0] == '\0') {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Host header required");
        return ESP_OK;
    }
    char *colon = strchr(host, ':');
    if (colon != NULL) {
        *colon = '\0';
    }
    char loc[256];
    if (https_port == 443u) {
        snprintf(loc, sizeof(loc), "https://%.100s%.120s", host, req->uri);
    } else {
        snprintf(loc, sizeof(loc), "https://%.100s:%u%.110s", host, (unsigned)https_port, req->uri);
    }
    httpd_resp_set_status(req, "301 Moved Permanently");
    httpd_resp_set_hdr(req, "Location", loc);
    return httpd_resp_send(req, NULL, 0);
}

static esp_err_t serve_slot_index(httpd_req_t *req, web_srv_slot_t *slot) {
    if (req->user_ctx == (void *)1 && slot->cfg.redirect_https && slot->https_srv != NULL) {
        uint16_t port = slot->cfg.https_port ? slot->cfg.https_port : slot->https.default_port;
        return redirect_to_https(req, port);
    }
    if (slot->count_reqs) {
        xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
        s_req_count++;
        xSemaphoreGiveRecursive(s_lock);
    }
    httpd_resp_set_type(req, "text/html; charset=utf-8");
    httpd_resp_set_hdr(req, "Content-Encoding", "gzip");
    httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
    return httpd_resp_send(req, (const char *)slot->index_gz, (ssize_t)slot->index_gz_len);
}

static esp_err_t h_index(httpd_req_t *req) {
    return serve_slot_index(req, &s_web_slot);
}

static esp_err_t h_admin_index(httpd_req_t *req) {
    return serve_slot_index(req, &s_admin_slot);
}

static esp_err_t h_ui_state(httpd_req_t *req) {
    set_common_cors_headers(req);
    int64_t since_rev = -1;
    char qbuf[64] = { 0 };
    if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) == ESP_OK) {
        char sval[24] = { 0 };
        if (httpd_query_key_value(qbuf, "since", sval, sizeof(sval)) == ESP_OK && sval[0] != '\0') {
            since_rev = strtoll(sval, NULL, 10);
        }
    }

    char rev_hdr[16];
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    s_req_count++;
    uint32_t cur_rev = s_ui_rev;
    snprintf(rev_hdr, sizeof(rev_hdr), "%u", (unsigned)cur_rev);
    httpd_resp_set_hdr(req, "X-Pylot-UI-Rev", rev_hdr);

    if (since_rev >= 0 && cur_rev > 0 && (uint32_t)since_rev == cur_rev) {
        xSemaphoreGiveRecursive(s_lock);
        httpd_resp_set_status(req, "204 No Content");
        return httpd_resp_send(req, NULL, 0);
    }

    char *copy = NULL;
    size_t copy_len = 0;
    if (s_ui_json != NULL && s_ui_json_len > 0) {
        copy = (char *)malloc(s_ui_json_len + 1u);
        if (copy != NULL) {
            memcpy(copy, s_ui_json, s_ui_json_len);
            copy[s_ui_json_len] = '\0';
            copy_len = s_ui_json_len;
        }
    }
    xSemaphoreGiveRecursive(s_lock);

    httpd_resp_set_type(req, "application/json; charset=utf-8");
    if (copy != NULL) {
        esp_err_t err = httpd_resp_send(req, copy, (ssize_t)copy_len);
        free(copy);
        return err;
    }
    static const char *empty_ui = "{\"rev\":0,\"title\":\"PylotOS\",\"screens\":[]}";
    return httpd_resp_send(req, empty_ui, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t h_ui_event(httpd_req_t *req) {
    set_common_cors_headers(req);
    char expected_tok[65] = { 0 };
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    strncpy(expected_tok, s_web_auth_token, sizeof(expected_tok) - 1u);
    xSemaphoreGiveRecursive(s_lock);

    if (expected_tok[0] != '\0') {
        char tok[80] = { 0 };
        if (httpd_req_get_hdr_value_str(req, "X-Pylot-Token", tok, sizeof(tok)) != ESP_OK ||
            !ssh_ct_eq(tok, strlen(tok), expected_tok, strlen(expected_tok))) {
            httpd_resp_set_status(req, "401 Unauthorized");
            httpd_resp_set_type(req, "application/json");
            return httpd_resp_send(req, "{\"error\":\"Unauthorized\"}", HTTPD_RESP_USE_STRLEN);
        }
    }

    if (req->content_len <= 0 || req->content_len >= PYLOT_UI_EVT_MAX_BYTES) {
        httpd_resp_set_status(req, "400 Bad Request");
        httpd_resp_set_type(req, "application/json");
        return httpd_resp_send(req, "{\"error\":\"Invalid event size\"}", HTTPD_RESP_USE_STRLEN);
    }

    ui_evt_item_t item;
    memset(&item, 0, sizeof(item));
    if (recv_full_body(req, item.payload, req->content_len) < 0) {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Incomplete body");
        return ESP_OK;
    }

    if (s_evt_queue != NULL) {
        if (xQueueSend(s_evt_queue, &item, 0) != pdTRUE) {
            /* Drop oldest queued event so fresh user clicks are never lost */
            ui_evt_item_t dropped;
            (void)xQueueReceive(s_evt_queue, &dropped, 0);
            (void)xQueueSend(s_evt_queue, &item, 0);
        }
    }

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    s_req_count++;
    uint32_t rev = s_ui_rev;
    xSemaphoreGiveRecursive(s_lock);

    char out[64];
    snprintf(out, sizeof(out), "{\"ok\":true,\"rev\":%u}", (unsigned)rev);
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_send(req, out, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t h_captive_redirect(httpd_req_t *req) {
    httpd_resp_set_status(req, "302 Found");
    httpd_resp_set_hdr(req, "Location", "http://192.168.4.1:8080/");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    httpd_resp_set_type(req, "text/html");
    return httpd_resp_send(
        req,
        "<!doctype html><meta http-equiv=\"refresh\" content=\"0;url=http://192.168.4.1:8080/\">"
        "<a href=\"http://192.168.4.1:8080/\">PylotOS Setup</a>",
        HTTPD_RESP_USE_STRLEN);
}

static void register_routes(httpd_handle_t srv, bool is_http) {
    void *ctx = is_http ? (void *)1 : (void *)0;
    const httpd_uri_t uris[] = {
        { .uri = "/", .method = HTTP_GET, .handler = h_index, .user_ctx = ctx },
        { .uri = "/index.html", .method = HTTP_GET, .handler = h_index, .user_ctx = ctx },
        { .uri = "/favicon.svg", .method = HTTP_GET, .handler = h_favicon, .user_ctx = ctx },
        { .uri = "/.well-known/acme-challenge/*", .method = HTTP_GET, .handler = h_acme_http01, .user_ctx = NULL },
        { .uri = "/api/ui/state", .method = HTTP_GET, .handler = h_ui_state, .user_ctx = NULL },
        { .uri = "/api/ui/event", .method = HTTP_POST, .handler = h_ui_event, .user_ctx = NULL },
        { .uri = "/api/*", .method = HTTP_OPTIONS, .handler = h_options, .user_ctx = NULL },
    };
    for (size_t i = 0; i < sizeof(uris) / sizeof(uris[0]); ++i) {
        (void)httpd_register_uri_handler(srv, &uris[i]);
    }
    if (is_http) {
        const httpd_uri_t captive_uris[] = {
            { .uri = "/generate_204", .method = HTTP_GET, .handler = h_captive_redirect, .user_ctx = NULL },
            { .uri = "/gen_204", .method = HTTP_GET, .handler = h_captive_redirect, .user_ctx = NULL },
            { .uri = "/hotspot-detect.html", .method = HTTP_GET, .handler = h_captive_redirect, .user_ctx = NULL },
            { .uri = "/library/test/success.html", .method = HTTP_GET, .handler = h_captive_redirect, .user_ctx = NULL },
            { .uri = "/connecttest.txt", .method = HTTP_GET, .handler = h_captive_redirect, .user_ctx = NULL },
            { .uri = "/ncsi.txt", .method = HTTP_GET, .handler = h_captive_redirect, .user_ctx = NULL },
            { .uri = "/redirect", .method = HTTP_GET, .handler = h_captive_redirect, .user_ctx = NULL },
        };
        for (size_t i = 0; i < sizeof(captive_uris) / sizeof(captive_uris[0]); ++i) {
            (void)httpd_register_uri_handler(srv, &captive_uris[i]);
        }
    }
}

/* ========================================================================== */
/* Unified Server Slot Lifecycle (App :80/:443 & Admin :8080/:8443)           */
/* ========================================================================== */

static esp_err_t start_slot_https_locked(web_srv_slot_t *slot) {
#ifdef CONFIG_ESP_HTTPS_SERVER_ENABLE
    if (slot->https_srv != NULL) {
        (void)httpd_ssl_stop(slot->https_srv);
        slot->https_srv = NULL;
    }
    if (!slot->cfg.https_enabled || s_cert_pem == NULL || s_key_pem == NULL ||
        s_cert_pem_len == 0 || s_key_pem_len == 0) {
        return ESP_OK;
    }
    uint16_t port = slot->cfg.https_port ? slot->cfg.https_port : slot->https.default_port;
    if (!has_dma_headroom_for_https(port)) {
        return ESP_ERR_NO_MEM;
    }
    httpd_ssl_config_t ssl_cfg = HTTPD_SSL_CONFIG_DEFAULT();
    ssl_cfg.httpd.core_id = PYLOT_NET_CORE_ID;
    ssl_cfg.httpd.ctrl_port = slot->https.ctrl_port;
    ssl_cfg.httpd.stack_size = 10240;
    ssl_cfg.httpd.max_uri_handlers = slot->https.max_uri_handlers;
    ssl_cfg.httpd.max_open_sockets = slot->https.max_open_sockets;
    ssl_cfg.httpd.lru_purge_enable = true;
    ssl_cfg.httpd.uri_match_fn = httpd_uri_match_wildcard;
    ssl_cfg.port_secure = port;
    ssl_cfg.servercert = (const uint8_t *)s_cert_pem;
    ssl_cfg.servercert_len = s_cert_pem_len;
    ssl_cfg.prvtkey_pem = (const uint8_t *)s_key_pem;
    ssl_cfg.prvtkey_len = s_key_pem_len;

    esp_err_t err = httpd_ssl_start(&slot->https_srv, &ssl_cfg);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "%s HTTPS server start failed on :%u: %d",
                 slot->label, (unsigned)ssl_cfg.port_secure, (int)err);
        slot->https_srv = NULL;
        return err;
    }
    slot->register_routes(slot->https_srv, false);
    ESP_LOGW(TAG, "Native C %s HTTPS listening on :%u (Core %d)",
             slot->label, (unsigned)ssl_cfg.port_secure, PYLOT_NET_CORE_ID);
    return ESP_OK;
#else
    (void)slot;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

static esp_err_t start_slot_http_locked(web_srv_slot_t *slot) {
    if (slot->http_srv != NULL) {
        (void)httpd_stop(slot->http_srv);
        slot->http_srv = NULL;
    }
    if (!slot->cfg.http_enabled) {
        return ESP_OK;
    }
    httpd_config_t hcfg = HTTPD_DEFAULT_CONFIG();
    hcfg.core_id = PYLOT_NET_CORE_ID;
    hcfg.server_port = slot->cfg.http_port ? slot->cfg.http_port : slot->http.default_port;
    hcfg.ctrl_port = slot->http.ctrl_port;
    hcfg.stack_size = PYLOT_HTTP_STACK_SIZE;
    hcfg.max_uri_handlers = slot->http.max_uri_handlers;
    hcfg.max_open_sockets = slot->http.max_open_sockets;
    hcfg.lru_purge_enable = true;
    hcfg.uri_match_fn = httpd_uri_match_wildcard;

    esp_err_t err = httpd_start(&slot->http_srv, &hcfg);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "%s HTTP server start failed on :%u: %d",
                 slot->label, (unsigned)hcfg.server_port, (int)err);
        slot->http_srv = NULL;
        return err;
    }
    slot->register_routes(slot->http_srv, true);
    ESP_LOGW(TAG, "Native C %s HTTP listening on :%u (Core %d)",
             slot->label, (unsigned)hcfg.server_port, PYLOT_NET_CORE_ID);
    return ESP_OK;
}

static void stop_slot(web_srv_slot_t *slot, bool is_admin) {
    ensure_sync_primitives();
    httpd_handle_t h_http = NULL;
    httpd_handle_t h_https = NULL;

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    h_http = slot->http_srv;
    h_https = slot->https_srv;
    slot->http_srv = NULL;
    slot->https_srv = NULL;
    if (is_admin) {
        s_rpc_abort = true;
        free(s_rpc_req);
        s_rpc_req = NULL;
        free(s_rpc_resp_buf);
        s_rpc_resp_buf = NULL;
        s_rpc_resp_len = 0;
    }
    xSemaphoreGiveRecursive(s_lock);

    /* Release s_lock BEFORE httpd_stop/httpd_ssl_stop to avoid Core 0 <-> Core 1 deadlock. */
    if (is_admin) {
        (void)xSemaphoreGive(s_rpc_resp_sem);
    }
    if (h_http != NULL) {
        (void)httpd_stop(h_http);
    }
#ifdef CONFIG_ESP_HTTPS_SERVER_ENABLE
    if (h_https != NULL) {
        (void)httpd_ssl_stop(h_https);
    }
#else
    (void)h_https;
#endif
    if (is_admin) {
        if (xSemaphoreTake(s_rpc_call_lock, pdMS_TO_TICKS(2000)) == pdTRUE) {
            xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
            free(s_rpc_req);
            s_rpc_req = NULL;
            free(s_rpc_resp_buf);
            s_rpc_resp_buf = NULL;
            s_rpc_resp_len = 0;
            s_rpc_active_id = 0;
            xSemaphoreGiveRecursive(s_lock);
            xSemaphoreGive(s_rpc_call_lock);
        }
    }
}

static esp_err_t start_slot_all(web_srv_slot_t *slot, const sys_admin_cfg_t *cfg, bool is_admin) {
    ensure_sync_primitives();
    /* Stop any existing servers outside s_lock first to avoid restart deadlocks. */
    stop_slot(slot, is_admin);

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (is_admin) {
        s_rpc_abort = false;
    }
    if (cfg != NULL) {
        slot->cfg = *cfg;
    }
    uint16_t https_port = slot->cfg.https_port ? slot->cfg.https_port : slot->https.default_port;
    bool can_https = slot->cfg.https_enabled && has_dma_headroom_for_https(https_port);
    if (can_https && s_cert_pem == NULL) {
        (void)sys_web_load_cert_from_nvs();
    }
    if (can_https && s_cert_pem == NULL && slot->cfg.allow_self_signed) {
        xSemaphoreGiveRecursive(s_lock);
        (void)sys_web_generate_self_signed("pylotos.local");
        xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    }
    esp_err_t err_http = start_slot_http_locked(slot);
    esp_err_t err_https = can_https ? start_slot_https_locked(slot) : ESP_OK;
    bool http_ok = (slot->http_srv != NULL);
    xSemaphoreGiveRecursive(s_lock);

    if (err_http != ESP_OK) {
        return err_http;
    }
    return http_ok ? ESP_OK : err_https;
}

/* ========================================================================== */
/* TLS Certificate Management                                                 */
/* ========================================================================== */

bool sys_web_load_cert_from_nvs(void) {
    ensure_sync_primitives();
    nvs_handle_t h;
    if (open_tls_nvs(NVS_READONLY, &h) != ESP_OK) {
        return false;
    }

    size_t clen = 0;
    size_t klen = 0;
    if (nvs_get_str(h, "cert_pem", NULL, &clen) != ESP_OK ||
        nvs_get_str(h, "key_pem", NULL, &klen) != ESP_OK ||
        clen < 64 || clen > PYLOT_CERT_PEM_MAX || klen < 64 || klen > PYLOT_KEY_PEM_MAX) {
        nvs_close(h);
        return false;
    }

    char *cbuf = (char *)malloc(clen);
    char *kbuf = (char *)malloc(klen);
    if (cbuf == NULL || kbuf == NULL) {
        free(cbuf);
        free(kbuf);
        nvs_close(h);
        return false;
    }
    if (nvs_get_str(h, "cert_pem", cbuf, &clen) != ESP_OK ||
        nvs_get_str(h, "key_pem", kbuf, &klen) != ESP_OK) {
        free(cbuf);
        free(kbuf);
        nvs_close(h);
        return false;
    }
    uint8_t ss_flag = 0;
    (void)nvs_get_u8(h, "self_signed", &ss_flag);
    nvs_close(h);

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    free(s_cert_pem);
    free(s_key_pem);
    s_cert_pem = cbuf;
    s_cert_pem_len = clen;
    s_key_pem = kbuf;
    s_key_pem_len = klen;
    s_cert_self_signed = (ss_flag != 0);
    xSemaphoreGiveRecursive(s_lock);
    return true;
}

esp_err_t sys_web_install_cert_pem(const char *cert_pem, size_t cert_len,
                                   const char *key_pem, size_t key_len,
                                   bool self_signed, bool save_nvs) {
    ensure_sync_primitives();
    if (cert_pem == NULL || key_pem == NULL || cert_len < 64 || key_len < 64 ||
        cert_len >= PYLOT_CERT_PEM_MAX || key_len >= PYLOT_KEY_PEM_MAX) {
        return ESP_ERR_INVALID_ARG;
    }

    char *cbuf = (char *)malloc(cert_len + 1u);
    char *kbuf = (char *)malloc(key_len + 1u);
    if (cbuf == NULL || kbuf == NULL) {
        free(cbuf);
        free(kbuf);
        return ESP_ERR_NO_MEM;
    }
    memcpy(cbuf, cert_pem, cert_len);
    cbuf[cert_len] = '\0';
    size_t clen_nul = strlen(cbuf) + 1u;

    memcpy(kbuf, key_pem, key_len);
    kbuf[key_len] = '\0';
    size_t klen_nul = strlen(kbuf) + 1u;

    /* Validate PEM parseability before replacing active TLS certificate */
    mbedtls_x509_crt test_crt;
    mbedtls_x509_crt_init(&test_crt);
    int parse_rc = mbedtls_x509_crt_parse(&test_crt, (const unsigned char *)cbuf, clen_nul);
    mbedtls_x509_crt_free(&test_crt);
    if (parse_rc != 0) {
        free(cbuf);
        free(kbuf);
        return ESP_ERR_INVALID_ARG;
    }

    if (save_nvs) {
        nvs_handle_t h;
        if (open_tls_nvs(NVS_READWRITE, &h) == ESP_OK) {
            (void)nvs_set_str(h, "cert_pem", cbuf);
            (void)nvs_set_str(h, "key_pem", kbuf);
            (void)nvs_set_u8(h, "self_signed", self_signed ? 1u : 0u);
            (void)nvs_commit(h);
            nvs_close(h);
        }
    }

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    free(s_cert_pem);
    free(s_key_pem);
    s_cert_pem = cbuf;
    s_cert_pem_len = clen_nul;
    s_key_pem = kbuf;
    s_key_pem_len = klen_nul;
    s_cert_self_signed = self_signed;
    esp_err_t reload_err = ESP_OK;
    if (s_web_slot.cfg.https_enabled) {
        reload_err = start_slot_https_locked(&s_web_slot);
    }
    if (s_admin_slot.cfg.https_enabled) {
        esp_err_t aerr = start_slot_https_locked(&s_admin_slot);
        if (reload_err == ESP_OK) {
            reload_err = aerr;
        }
    }
    xSemaphoreGiveRecursive(s_lock);
    return reload_err;
}

bool sys_web_inspect_active_cert(int32_t *out_days_left, int64_t *out_not_after,
                                 char *out_subject, size_t subj_cap, bool *out_self_signed) {
    ensure_sync_primitives();
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (s_cert_pem == NULL || s_cert_pem_len == 0) {
        xSemaphoreGiveRecursive(s_lock);
        return false;
    }
    mbedtls_x509_crt crt;
    mbedtls_x509_crt_init(&crt);
    int rc = mbedtls_x509_crt_parse(&crt, (const unsigned char *)s_cert_pem, s_cert_pem_len);
    bool ss = s_cert_self_signed;
    xSemaphoreGiveRecursive(s_lock);

    if (rc != 0) {
        mbedtls_x509_crt_free(&crt);
        return false;
    }
    int64_t exp_epoch = sys_web_utc_to_epoch(crt.valid_to.year, crt.valid_to.mon, crt.valid_to.day,
                                             crt.valid_to.hour, crt.valid_to.min, crt.valid_to.sec);
    time_t now = time(NULL);
    int32_t days = (now > 1700000000) ? (int32_t)((exp_epoch - (int64_t)now) / 86400) : -1;
    if (out_days_left != NULL) *out_days_left = days;
    if (out_not_after != NULL) *out_not_after = exp_epoch;
    if (out_self_signed != NULL) *out_self_signed = ss;
    if (out_subject != NULL && subj_cap > 0) {
        out_subject[0] = '\0';
        (void)mbedtls_x509_dn_gets(out_subject, subj_cap, &crt.subject);
    }
    mbedtls_x509_crt_free(&crt);
    return true;
}

esp_err_t sys_web_generate_self_signed(const char *common_name) {
    ensure_sync_primitives();
    const char *cn = (common_name != NULL && common_name[0] != '\0') ? common_name : "pylotos.local";

    mbedtls_pk_context pk;
    mbedtls_x509write_cert crt;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context ctr_drbg;
    mbedtls_pk_init(&pk);
    mbedtls_x509write_crt_init(&crt);
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&ctr_drbg);

    esp_err_t ret = ESP_FAIL;
    char *cert_buf = (char *)malloc(2048);
    char *key_buf = (char *)malloc(1024);
    if (cert_buf == NULL || key_buf == NULL) {
        ret = ESP_ERR_NO_MEM;
        goto cleanup;
    }

    static const char *pers = "pylotos_self_signed";
    if (mbedtls_ctr_drbg_seed(&ctr_drbg, mbedtls_entropy_func, &entropy,
                              (const unsigned char *)pers, strlen(pers)) != 0) {
        goto cleanup;
    }
    if (mbedtls_pk_setup(&pk, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) != 0 ||
        mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(pk),
                            mbedtls_ctr_drbg_random, &ctr_drbg) != 0) {
        goto cleanup;
    }

    char subj[160];
    snprintf(subj, sizeof(subj), "CN=%.128s,O=PylotOS", cn);
    mbedtls_x509write_crt_set_version(&crt, MBEDTLS_X509_CRT_VERSION_3);
    mbedtls_x509write_crt_set_md_alg(&crt, MBEDTLS_MD_SHA256);
    mbedtls_x509write_crt_set_subject_key(&crt, &pk);
    mbedtls_x509write_crt_set_issuer_key(&crt, &pk);
    if (mbedtls_x509write_crt_set_subject_name(&crt, subj) != 0 ||
        mbedtls_x509write_crt_set_issuer_name(&crt, subj) != 0) {
        goto cleanup;
    }

    uint8_t serial[8];
    esp_fill_random(serial, sizeof(serial));
    serial[0] &= 0x7Fu;
    serial[0] |= 0x01u;
#if MBEDTLS_VERSION_MAJOR >= 3
    if (mbedtls_x509write_crt_set_serial_raw(&crt, serial, sizeof(serial)) != 0) {
        goto cleanup;
    }
#else
    mbedtls_mpi mpi_ser;
    mbedtls_mpi_init(&mpi_ser);
    mbedtls_mpi_read_binary(&mpi_ser, serial, sizeof(serial));
    mbedtls_x509write_crt_set_serial(&crt, &mpi_ser);
    mbedtls_mpi_free(&mpi_ser);
#endif

    (void)mbedtls_x509write_crt_set_validity(&crt, "20250101000000", "20351231235959");
    (void)mbedtls_x509write_crt_set_basic_constraints(&crt, 0, -1);

    uint8_t san_der[140];
    size_t san_len = sys_web_build_san_der(cn, san_der, sizeof(san_der));
    if (san_len > 0) {
        (void)mbedtls_x509write_crt_set_extension(
            &crt, MBEDTLS_OID_SUBJECT_ALT_NAME, MBEDTLS_OID_SIZE(MBEDTLS_OID_SUBJECT_ALT_NAME),
            0, san_der, san_len);
    }

    if (mbedtls_x509write_crt_pem(&crt, (unsigned char *)cert_buf, 2048,
                                  mbedtls_ctr_drbg_random, &ctr_drbg) != 0 ||
        mbedtls_pk_write_key_pem(&pk, (unsigned char *)key_buf, 1024) != 0) {
        goto cleanup;
    }

    ret = sys_web_install_cert_pem(cert_buf, strlen(cert_buf), key_buf, strlen(key_buf), true, true);

cleanup:
    free(cert_buf);
    free(key_buf);
    mbedtls_x509write_crt_free(&crt);
    mbedtls_pk_free(&pk);
    mbedtls_ctr_drbg_free(&ctr_drbg);
    mbedtls_entropy_free(&entropy);
    return ret;
}

esp_err_t sys_web_server_start(const sys_web_cfg_t *cfg) {
#if PYLOTOS_MOD_WEB_UI
    ensure_sync_primitives();
    sys_admin_cfg_t acfg;
    const sys_admin_cfg_t *acfg_ptr = NULL;
    if (cfg != NULL) {
        acfg.http_enabled = cfg->http_enabled;
        acfg.http_port = cfg->http_port;
        acfg.https_enabled = cfg->https_enabled;
        acfg.https_port = cfg->https_port;
        acfg.redirect_https = cfg->redirect_https;
        acfg.allow_self_signed = cfg->allow_self_signed;
        acfg_ptr = &acfg;
        xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
        strncpy(s_web_auth_token, cfg->auth_token, sizeof(s_web_auth_token) - 1u);
        s_web_auth_token[sizeof(s_web_auth_token) - 1u] = '\0';
        xSemaphoreGiveRecursive(s_lock);
    }
    return start_slot_all(&s_web_slot, acfg_ptr, false);
#else
    (void)cfg;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t sys_web_server_stop(void) {
#if PYLOTOS_MOD_WEB_UI
    stop_slot(&s_web_slot, false);
#endif
    return ESP_OK;
}

void sys_web_server_get_status(sys_web_status_t *out) {
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    ensure_sync_primitives();
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    out->http_running = (s_web_slot.http_srv != NULL);
    out->https_running = (s_web_slot.https_srv != NULL);
    out->http_port = s_web_slot.cfg.http_port;
    out->https_port = s_web_slot.cfg.https_port;
    out->admin_http_running = (s_admin_slot.http_srv != NULL);
    out->admin_https_running = (s_admin_slot.https_srv != NULL);
    out->admin_http_port = s_admin_slot.cfg.http_port;
    out->admin_https_port = s_admin_slot.cfg.https_port;
    out->has_cert = (s_cert_pem != NULL && s_key_pem != NULL);
    out->cert_self_signed = s_cert_self_signed;
    out->ui_rev = s_ui_rev;
    out->req_count = s_req_count;
    xSemaphoreGiveRecursive(s_lock);

    if (out->has_cert) {
        (void)sys_web_inspect_active_cert(&out->cert_days_left, &out->cert_not_after,
                                          out->cert_subject, sizeof(out->cert_subject),
                                          &out->cert_self_signed);
    } else {
        out->cert_days_left = -1;
    }
}

esp_err_t sys_web_publish_ui_state(uint32_t rev, const char *json, size_t len) {
    ensure_sync_primitives();
    if (json == NULL || len == 0 || len > PYLOT_MAX_UI_JSON_BYTES) {
        return ESP_ERR_INVALID_ARG;
    }
    char *copy = (char *)malloc(len + 1u);
    if (copy == NULL) {
        return ESP_ERR_NO_MEM;
    }
    memcpy(copy, json, len);
    copy[len] = '\0';

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    free(s_ui_json);
    s_ui_json = copy;
    s_ui_json_len = len;
    s_ui_rev = rev;
    xSemaphoreGiveRecursive(s_lock);
    return ESP_OK;
}

bool sys_web_poll_ui_event(char *out_buf, size_t out_cap) {
    ensure_sync_primitives();
    if (out_buf == NULL || out_cap == 0 || s_evt_queue == NULL) {
        return false;
    }
    ui_evt_item_t item;
    if (xQueueReceive(s_evt_queue, &item, 0) != pdTRUE) {
        return false;
    }
    strncpy(out_buf, item.payload, out_cap - 1u);
    out_buf[out_cap - 1u] = '\0';
    return true;
}

void sys_web_set_http01_challenge(const char *token, const char *key_auth) {
    ensure_sync_primitives();
    char *tok_copy = dup_capped(token, 127u);
    char *ka_copy = dup_capped(key_auth, 255u);
    if (tok_copy == NULL || ka_copy == NULL) {
        free(tok_copy);
        free(ka_copy);
        tok_copy = NULL;
        ka_copy = NULL;
    }
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    free(s_http01_token);
    free(s_http01_key_auth);
    s_http01_token = tok_copy;
    s_http01_key_auth = ka_copy;
    xSemaphoreGiveRecursive(s_lock);
}

void sys_web_clear_http01_challenge(void) {
    sys_web_set_http01_challenge(NULL, NULL);
}

/* ========================================================================== */
/* Core 0 Device Control Center Web Admin (:8080 HTTP / :8443 HTTPS)          */
/* ========================================================================== */

#if PYLOTOS_MOD_WEB_ADMIN

static const char *status_line_for(int code) {
    switch (code) {
        case 200: return "200 OK";
        case 204: return "204 No Content";
        case 400: return "400 Bad Request";
        case 401: return "401 Unauthorized";
        case 403: return "403 Forbidden";
        case 404: return "404 Not Found";
        case 409: return "409 Conflict";
        case 422: return "422 Unprocessable Entity";
        default:  return "500 Internal Server Error";
    }
}

/* Takes ownership of `rpc` and guarantees it is freed if not handed off to Core 1. */
static bool invoke_admin_rpc(sys_admin_rpc_req_t *rpc, int *out_status,
                             char **out_json, size_t *out_len) {
    ensure_sync_primitives();
    if (rpc == NULL) {
        return false;
    }
    if (xSemaphoreTake(s_rpc_call_lock, pdMS_TO_TICKS(6000)) != pdTRUE) {
        free(rpc);
        return false;
    }
    /* Drain stale completion signal if any */
    (void)xSemaphoreTake(s_rpc_resp_sem, 0);

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (s_rpc_abort) {
        xSemaphoreGiveRecursive(s_lock);
        xSemaphoreGive(s_rpc_call_lock);
        free(rpc);
        return false;
    }
    uint32_t rid = ++s_rpc_seq;
    if (rid == 0u) {
        rid = ++s_rpc_seq;
    }
    rpc->req_id = rid;
    free(s_rpc_req);
    s_rpc_req = rpc;
    s_rpc_active_id = rid;
    free(s_rpc_resp_buf);
    s_rpc_resp_buf = NULL;
    s_rpc_resp_len = 0;
    s_rpc_resp_id = 0;
    s_rpc_resp_status = 500;
    xSemaphoreGiveRecursive(s_lock);

    bool ok = (xSemaphoreTake(s_rpc_resp_sem, pdMS_TO_TICKS(15000)) == pdTRUE);

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (s_rpc_req != NULL) {
        free(s_rpc_req);
        s_rpc_req = NULL;
    }
    s_rpc_active_id = 0;
    if (ok && !s_rpc_abort && s_rpc_resp_id == rid && s_rpc_resp_buf != NULL) {
        *out_status = s_rpc_resp_status;
        *out_json = s_rpc_resp_buf;
        *out_len = s_rpc_resp_len;
        s_rpc_resp_buf = NULL;
        s_rpc_resp_len = 0;
    } else {
        ok = false;
        free(s_rpc_resp_buf);
        s_rpc_resp_buf = NULL;
        s_rpc_resp_len = 0;
    }
    xSemaphoreGiveRecursive(s_lock);
    xSemaphoreGive(s_rpc_call_lock);
    return ok;
}

sys_admin_rpc_req_t *sys_admin_take_rpc(void) {
    ensure_sync_primitives();
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    sys_admin_rpc_req_t *req = s_rpc_req;
    s_rpc_req = NULL;
    xSemaphoreGiveRecursive(s_lock);
    return req;
}

bool sys_admin_reply_rpc(uint32_t req_id, int status_code, const char *json, size_t len) {
    ensure_sync_primitives();
    if (json == NULL || len > PYLOT_ADMIN_RPC_RESP_MAX || req_id == 0u) {
        return false;
    }

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    bool stale = (s_rpc_abort || req_id != s_rpc_active_id);
    xSemaphoreGiveRecursive(s_lock);
    if (stale) {
        return false;
    }

    char *copy = (char *)malloc(len + 1u);
    if (copy == NULL) {
        return false;
    }
    memcpy(copy, json, len);
    copy[len] = '\0';

    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (s_rpc_abort || req_id != s_rpc_active_id) {
        xSemaphoreGiveRecursive(s_lock);
        free(copy);
        return false;
    }
    free(s_rpc_resp_buf);
    s_rpc_resp_buf = copy;
    s_rpc_resp_len = len;
    s_rpc_resp_status = status_code;
    s_rpc_resp_id = req_id;
    xSemaphoreGiveRecursive(s_lock);

    (void)xSemaphoreGive(s_rpc_resp_sem);
    return true;
}

static esp_err_t h_admin_rpc(httpd_req_t *req) {
    set_common_cors_headers(req);
    size_t body_len = 0u;
    if (req->method == HTTP_POST && req->content_len > 0) {
        if (req->content_len >= PYLOT_ADMIN_RPC_BODY_MAX) {
            httpd_resp_set_status(req, "413 Payload Too Large");
            httpd_resp_set_type(req, "application/json");
            return httpd_resp_send(req, "{\"error\":\"Body too large\"}", HTTPD_RESP_USE_STRLEN);
        }
        body_len = (size_t)req->content_len;
    }

    sys_admin_rpc_req_t *rpc =
        (sys_admin_rpc_req_t *)calloc(1, sizeof(sys_admin_rpc_req_t) + body_len + 1u);
    if (rpc == NULL) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "OOM");
        return ESP_OK;
    }

    if (body_len > 0u) {
        if (recv_full_body(req, rpc->body, (int)body_len) < 0) {
            free(rpc);
            httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Incomplete body");
            return ESP_OK;
        }
    }
    rpc->body_len = body_len;
    rpc->body[body_len] = '\0';

    strncpy(rpc->method, req->method == HTTP_POST ? "POST" : "GET", sizeof(rpc->method) - 1u);
    strncpy(rpc->path, req->uri, sizeof(rpc->path) - 1u);
    char *q = strchr(rpc->path, '?');
    if (q != NULL) {
        *q = '\0';
    }
    (void)httpd_req_get_hdr_value_str(req, "X-Pylot-Token", rpc->token, sizeof(rpc->token));

    int st = 500;
    char *resp_json = NULL;
    size_t resp_len = 0;
    bool ok = invoke_admin_rpc(rpc, &st, &resp_json, &resp_len);

    httpd_resp_set_type(req, "application/json; charset=utf-8");
    if (!ok || resp_json == NULL) {
        httpd_resp_set_status(req, "504 Gateway Timeout");
        return httpd_resp_send(req, "{\"error\":\"Core 1 admin controller timeout\"}", HTTPD_RESP_USE_STRLEN);
    }
    httpd_resp_set_status(req, status_line_for(st));
    esp_err_t err = httpd_resp_send(req, resp_json, (ssize_t)resp_len);
    free(resp_json);
    return err;
}

static esp_err_t h_admin_ota_legacy(httpd_req_t *req) {
    set_common_cors_headers(req);
    httpd_resp_set_status(req, "409 Conflict");
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_send(
        req,
        "{\"error\":\"Direct OTA upload disabled under asym-v1; use /api/admin/ota/stage\","
        "\"ota_schema\":\"asym-v1\"}",
        HTTPD_RESP_USE_STRLEN);
}

static void register_admin_routes(httpd_handle_t srv, bool is_http) {
    void *ctx = is_http ? (void *)1 : (void *)0;
    const httpd_uri_t uris[] = {
        { .uri = "/", .method = HTTP_GET, .handler = h_admin_index, .user_ctx = ctx },
        { .uri = "/index.html", .method = HTTP_GET, .handler = h_admin_index, .user_ctx = ctx },
        { .uri = "/favicon.svg", .method = HTTP_GET, .handler = h_favicon, .user_ctx = ctx },
        { .uri = "/api/admin/state", .method = HTTP_GET, .handler = h_admin_rpc, .user_ctx = NULL },
        { .uri = "/api/admin/auth", .method = HTTP_POST, .handler = h_admin_rpc, .user_ctx = NULL },
        { .uri = "/api/admin/config", .method = HTTP_POST, .handler = h_admin_rpc, .user_ctx = NULL },
        { .uri = "/api/admin/action", .method = HTTP_POST, .handler = h_admin_rpc, .user_ctx = NULL },
        { .uri = "/api/admin/ota/stage", .method = HTTP_POST, .handler = h_admin_rpc, .user_ctx = NULL },
        { .uri = "/api/admin/ota/upload", .method = HTTP_POST, .handler = h_admin_ota_legacy, .user_ctx = NULL },
        { .uri = "/api/*", .method = HTTP_OPTIONS, .handler = h_options, .user_ctx = NULL },
    };
    for (size_t i = 0; i < sizeof(uris) / sizeof(uris[0]); ++i) {
        (void)httpd_register_uri_handler(srv, &uris[i]);
    }
}

esp_err_t sys_admin_server_start(const sys_admin_cfg_t *cfg) {
    return start_slot_all(&s_admin_slot, cfg, true);
}

esp_err_t sys_admin_server_stop(void) {
    stop_slot(&s_admin_slot, true);
    return ESP_OK;
}

#else /* PYLOTOS_MOD_WEB_ADMIN == 0 */

bool sys_admin_poll_rpc(sys_admin_rpc_req_t *out) {
    (void)out;
    return false;
}

bool sys_admin_reply_rpc(uint32_t req_id, int status_code, const char *json, size_t len) {
    (void)req_id;
    (void)status_code;
    (void)json;
    (void)len;
    return false;
}

static esp_err_t start_admin_https_locked(void) {
    return ESP_ERR_NOT_SUPPORTED;
}

esp_err_t sys_admin_server_start(const sys_admin_cfg_t *cfg) {
    (void)cfg;
    return ESP_ERR_NOT_SUPPORTED;
}

esp_err_t sys_admin_server_stop(void) {
    return ESP_OK;
}

#endif /* PYLOTOS_MOD_WEB_ADMIN */
