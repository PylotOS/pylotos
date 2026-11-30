/**
 * @file web_server.c
 * @brief Native C dual-core HTTP (`:80`) and HTTPS (`:443`) Web Dashboard Server on Core 0.
 *
 * Runs completely off the MicroPython GIL on Core 0 (`PRO_CPU` on dual-core ESP32/S3):
 * - Serves the pre-gzipped responsive PylotOS 2B-2 SPA directly from Flash `rodata`.
 * - Answers `GET /api/ui/state?since=<rev>` directly from a mutex-protected C cache (`< 0.5 ms`).
 * - Queues browser widget interactions (`POST /api/ui/event`) to Core 1 via FreeRTOS queue.
 * - Responds to Let's Encrypt `HTTP-01` challenges at `/.well-known/acme-challenge/<token>`.
 * - Persists ECDSA P-256 certs/keys in NVS (`pylotos_tls`) and supports zero-reboot TLS hot-reload.
 */

#include "sys_web_internal.h"
#include "acme_helpers.h"
#include "webui_assets.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "esp_http_server.h"
#ifdef CONFIG_ESP_HTTPS_SERVER_ENABLE
#include "esp_https_server.h"
#endif
#include "esp_log.h"
#include "esp_random.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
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

static SemaphoreHandle_t s_lock = NULL;
static QueueHandle_t s_evt_queue = NULL;

static httpd_handle_t s_http_srv = NULL;
static httpd_handle_t s_https_srv = NULL;
static sys_web_cfg_t s_cfg = {
    .http_enabled = true,
    .http_port = 80,
    .https_enabled = false,
    .https_port = 443,
    .redirect_https = false,
    .allow_self_signed = true,
    .auth_token = { 0 },
};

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

/* In-memory HTTP-01 challenge slot for Let's Encrypt validation on port 80 */
static char s_http01_token[128] = { 0 };
static char s_http01_key_auth[256] = { 0 };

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
}

static bool ct_str_eq(const char *a, const char *b) {
    size_t la = strlen(a);
    size_t lb = strlen(b);
    if (la != lb) {
        return false;
    }
    uint8_t diff = 0;
    for (size_t i = 0; i < la; ++i) {
        diff |= (uint8_t)(a[i] ^ b[i]);
    }
    return diff == 0;
}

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
    if (s_http01_token[0] != '\0' && strcmp(req_tok, s_http01_token) == 0) {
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

static esp_err_t h_redirect_https(httpd_req_t *req) {
    char host[128] = { 0 };
    if (httpd_req_get_hdr_value_str(req, "Host", host, sizeof(host)) != ESP_OK || host[0] == '\0') {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Host header required");
        return ESP_OK;
    }
    /* Strip any explicit :80 port suffix from Host */
    char *colon = strchr(host, ':');
    if (colon != NULL) {
        *colon = '\0';
    }
    char loc[256];
    if (s_cfg.https_port == 443) {
        snprintf(loc, sizeof(loc), "https://%.100s%.120s", host, req->uri);
    } else {
        snprintf(loc, sizeof(loc), "https://%.100s:%u%.110s", host, (unsigned)s_cfg.https_port, req->uri);
    }
    httpd_resp_set_status(req, "301 Moved Permanently");
    httpd_resp_set_hdr(req, "Location", loc);
    return httpd_resp_send(req, NULL, 0);
}

static esp_err_t h_index(httpd_req_t *req) {
    if (req->user_ctx == (void *)1 && s_cfg.redirect_https && s_https_srv != NULL) {
        return h_redirect_https(req);
    }
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    s_req_count++;
    xSemaphoreGiveRecursive(s_lock);

    httpd_resp_set_type(req, "text/html; charset=utf-8");
    httpd_resp_set_hdr(req, "Content-Encoding", "gzip");
    httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
    return httpd_resp_send(req, (const char *)PYLOT_WEBUI_INDEX_GZ, (ssize_t)PYLOT_WEBUI_INDEX_GZ_LEN);
}

static esp_err_t h_favicon(httpd_req_t *req) {
    httpd_resp_set_type(req, "image/svg+xml");
    httpd_resp_set_hdr(req, "Cache-Control", "public, max-age=86400");
    return httpd_resp_send(req, (const char *)PYLOT_WEBUI_FAVICON_SVG,
                           (ssize_t)PYLOT_WEBUI_FAVICON_SVG_LEN);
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
    if (s_cfg.auth_token[0] != '\0') {
        char tok[80] = { 0 };
        if (httpd_req_get_hdr_value_str(req, "X-Pylot-Token", tok, sizeof(tok)) != ESP_OK ||
            !ct_str_eq(tok, s_cfg.auth_token)) {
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
    int received = 0;
    while (received < req->content_len) {
        int r = httpd_req_recv(req, item.payload + received, req->content_len - received);
        if (r <= 0) {
            if (r == HTTPD_SOCK_ERR_TIMEOUT) {
                continue;
            }
            httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Incomplete body");
            return ESP_OK;
        }
        received += r;
    }
    item.payload[received] = '\0';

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
}

static esp_err_t start_https_locked(void) {
#ifdef CONFIG_ESP_HTTPS_SERVER_ENABLE
    if (s_https_srv != NULL) {
        (void)httpd_ssl_stop(s_https_srv);
        s_https_srv = NULL;
    }
    if (!s_cfg.https_enabled || s_cert_pem == NULL || s_key_pem == NULL ||
        s_cert_pem_len == 0 || s_key_pem_len == 0) {
        return ESP_OK;
    }
    httpd_ssl_config_t ssl_cfg = HTTPD_SSL_CONFIG_DEFAULT();
    ssl_cfg.httpd.core_id = PYLOT_NET_CORE_ID;
    ssl_cfg.httpd.stack_size = 10240;
    ssl_cfg.httpd.max_uri_handlers = 10;
    ssl_cfg.httpd.max_open_sockets = 4;
    ssl_cfg.httpd.lru_purge_enable = true;
    ssl_cfg.httpd.uri_match_fn = httpd_uri_match_wildcard;
    ssl_cfg.port_secure = s_cfg.https_port ? s_cfg.https_port : 443;
    ssl_cfg.servercert = (const uint8_t *)s_cert_pem;
    ssl_cfg.servercert_len = s_cert_pem_len;
    ssl_cfg.prvtkey_pem = (const uint8_t *)s_key_pem;
    ssl_cfg.prvtkey_len = s_key_pem_len;

    esp_err_t err = httpd_ssl_start(&s_https_srv, &ssl_cfg);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "HTTPS server start failed on :%u: %d",
                 (unsigned)ssl_cfg.port_secure, (int)err);
        s_https_srv = NULL;
        return err;
    }
    register_routes(s_https_srv, false);
    ESP_LOGW(TAG, "Native C HTTPS server listening on :%u (Core %d)",
             (unsigned)ssl_cfg.port_secure, PYLOT_NET_CORE_ID);
    return ESP_OK;
#else
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

static esp_err_t start_http_locked(void) {
    if (s_http_srv != NULL) {
        (void)httpd_stop(s_http_srv);
        s_http_srv = NULL;
    }
    if (!s_cfg.http_enabled) {
        return ESP_OK;
    }
    httpd_config_t hcfg = HTTPD_DEFAULT_CONFIG();
    hcfg.core_id = PYLOT_NET_CORE_ID;
    hcfg.server_port = s_cfg.http_port ? s_cfg.http_port : 80;
    hcfg.ctrl_port = 32768;
    hcfg.stack_size = 6144;
    hcfg.max_uri_handlers = 10;
    hcfg.max_open_sockets = 5;
    hcfg.lru_purge_enable = true;
    hcfg.uri_match_fn = httpd_uri_match_wildcard;

    esp_err_t err = httpd_start(&s_http_srv, &hcfg);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "HTTP server start failed on :%u: %d", (unsigned)hcfg.server_port, (int)err);
        s_http_srv = NULL;
        return err;
    }
    register_routes(s_http_srv, true);
    ESP_LOGW(TAG, "Native C HTTP server listening on :%u (Core %d)",
             (unsigned)hcfg.server_port, PYLOT_NET_CORE_ID);
    return ESP_OK;
}

bool sys_web_load_cert_from_nvs(void) {
    ensure_sync_primitives();
    nvs_handle_t h;
    esp_err_t err = nvs_open(PYLOT_TLS_NVS_NS, NVS_READONLY, &h);
    if (err == ESP_ERR_NVS_NOT_INITIALIZED) {
        (void)nvs_flash_init();
        err = nvs_open(PYLOT_TLS_NVS_NS, NVS_READONLY, &h);
    }
    if (err != ESP_OK) {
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
        esp_err_t nerr = nvs_open(PYLOT_TLS_NVS_NS, NVS_READWRITE, &h);
        if (nerr == ESP_ERR_NVS_NOT_INITIALIZED) {
            (void)nvs_flash_init();
            nerr = nvs_open(PYLOT_TLS_NVS_NS, NVS_READWRITE, &h);
        }
        if (nerr == ESP_OK) {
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
    if (s_cfg.https_enabled) {
        reload_err = start_https_locked();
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
    ensure_sync_primitives();
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (cfg != NULL) {
        s_cfg = *cfg;
    }
    if (s_cfg.https_enabled && s_cert_pem == NULL) {
        (void)sys_web_load_cert_from_nvs();
    }
    if (s_cfg.https_enabled && s_cert_pem == NULL && s_cfg.allow_self_signed) {
        xSemaphoreGiveRecursive(s_lock);
        (void)sys_web_generate_self_signed("pylotos.local");
        xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    }
    esp_err_t err_http = start_http_locked();
    esp_err_t err_https = start_https_locked();
    xSemaphoreGiveRecursive(s_lock);
    return (err_http != ESP_OK) ? err_http : err_https;
}

esp_err_t sys_web_server_stop(void) {
    ensure_sync_primitives();
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (s_http_srv != NULL) {
        (void)httpd_stop(s_http_srv);
        s_http_srv = NULL;
    }
#ifdef CONFIG_ESP_HTTPS_SERVER_ENABLE
    if (s_https_srv != NULL) {
        (void)httpd_ssl_stop(s_https_srv);
        s_https_srv = NULL;
    }
#endif
    xSemaphoreGiveRecursive(s_lock);
    return ESP_OK;
}

void sys_web_server_get_status(sys_web_status_t *out) {
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    ensure_sync_primitives();
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    out->http_running = (s_http_srv != NULL);
    out->https_running = (s_https_srv != NULL);
    out->http_port = s_cfg.http_port;
    out->https_port = s_cfg.https_port;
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
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    strncpy(s_http01_token, token ? token : "", sizeof(s_http01_token) - 1u);
    s_http01_token[sizeof(s_http01_token) - 1u] = '\0';
    strncpy(s_http01_key_auth, key_auth ? key_auth : "", sizeof(s_http01_key_auth) - 1u);
    s_http01_key_auth[sizeof(s_http01_key_auth) - 1u] = '\0';
    xSemaphoreGiveRecursive(s_lock);
}

void sys_web_clear_http01_challenge(void) {
    sys_web_set_http01_challenge("", "");
}
