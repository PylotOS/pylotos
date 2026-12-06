/**
 * @file recovery_main.c
 * @brief Ultra-minimal, board-agnostic pure-C Asymmetric OTA Recovery firmware (`ota_1`).
 *
 * Lives permanently in the 768 KiB (`0xC0000`) `ota_1` partition across all 30 PylotOS
 * boards (only 4 SoC binaries: `esp32`, `esp32s3`, `esp32c3`, `esp32c6`; CI hard limit
 * `<= 736 KiB`). Implements both:
 *
 * 1. **HTTPS/HTTP Pull OTA (`PYLOT_OTA_PULL_PENDING` & `PYLOT_OTA_FALLBACK_LKG`):**
 *    Connects to Wi-Fi STA (primary -> backup failover, optional static IPv4), downloads
 *    `target_url` (or `lkg_url` on crash-rollback) with an 8 KiB HTTP header buffer for
 *    GitHub Releases 302 redirects, verifies `0xE9` + `0xABCD5432` app magic and streaming
 *    SHA-256, writes directly into `ota_0`, and reboots into `PYLOT_OTA_VERIFYING`.
 *
 * 2. **Hybrid Token-Authenticated LAN Push OTA (`PYLOT_OTA_PUSH_PENDING`):**
 *    Listens on TCP `:8266` (with CORS + Private Network Access headers) for up to 90 s.
 *    Verifies the single-use `X-Pylot-Token` AND the first 36 image bytes (`0xE9` +
 *    `0xABCD5432`) **before** calling `esp_ota_begin(ota_0)`. If the browser disconnects
 *    or times out before sending a valid firmware header, `ota_0` remains untouched and
 *    the device reboots cleanly back into the existing main OS.
 */

#include <ctype.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "esp_random.h"
#include "esp_sleep.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "pylot_ota_nvs.h"

static const char *TAG = "pylot_rec";

extern const uint8_t github_roots_pem_start[] asm("_binary_github_roots_pem_start");

#ifdef PYLOTOS_OTA_PUBKEY_PEM
static bool verify_recovery_ecdsa_sig(const char sha_hex[PYLOT_SHA256_HEX_LEN + 1],
                                      const char *sig_hex) {
    return pylot_ota_verify_ecdsa_sig(sha_hex, sig_hex, PYLOTOS_OTA_PUBKEY_PEM);
}
#endif

#define WIFI_CONNECTED_BIT BIT0
#define WIFI_FAIL_BIT      BIT1
#define WIFI_CONNECT_MS    15000
#define HTTP_BUF_RX        8192
#define HTTP_BUF_TX        2048
#define PUSH_HDR_BUF_SIZE  2048
#define PUSH_CHUNK_SIZE    4096
#define FATAL_SLEEP_US     (60ULL * 1000000ULL)

typedef struct {
    uint8_t state;
    uint8_t retry_cnt;
    uint32_t target_size;
    uint16_t push_port;
    char target_url[257];
    char target_sha[PYLOT_SHA256_HEX_LEN + 1];
#ifdef PYLOTOS_OTA_PUBKEY_PEM
    char target_sig[PYLOT_SIG_HEX_LEN + 1];
#endif
    char push_token[PYLOT_PUSH_TOKEN_MAX + 1];
    char auth_key[65];
    char lkg_url[257];
    char lkg_sha[PYLOT_SHA256_HEX_LEN + 1];
    pylot_ota_wifi_cfg_t wifi;
} recovery_cfg_t;

static EventGroupHandle_t s_wifi_ev = NULL;
static esp_netif_t *s_sta_netif = NULL;
static int s_wifi_disc_count = 0;

static void feed_wdt(void) {
    (void)esp_task_wdt_reset();
}

static void nvs_save_state(uint8_t state, uint8_t retry_cnt, int32_t last_err) {
    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READWRITE, &h) != ESP_OK) {
        return;
    }
    (void)nvs_set_u8(h, PYLOT_NVS_KEY_STATE, state);
    (void)nvs_set_u8(h, PYLOT_NVS_KEY_RETRY, retry_cnt);
    (void)nvs_set_i32(h, PYLOT_NVS_KEY_LAST_ERR, last_err);
    (void)nvs_commit(h);
    nvs_close(h);
}

static void load_recovery_cfg(recovery_cfg_t *rc) {
    memset(rc, 0, sizeof(*rc));
    rc->push_port = (uint16_t)PYLOT_OTA_PUSH_PORT_DEF;

    nvs_handle_t h = 0;
    if (nvs_open(PYLOT_OTA_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_STATE, &rc->state);
        (void)nvs_get_u8(h, PYLOT_NVS_KEY_RETRY, &rc->retry_cnt);
        (void)nvs_get_u32(h, PYLOT_NVS_KEY_TARGET_SZ, &rc->target_size);
        uint16_t port = 0;
        if (nvs_get_u16(h, PYLOT_NVS_KEY_PUSH_PORT, &port) == ESP_OK && port > 0) {
            rc->push_port = port;
        }
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_TARGET_URL, rc->target_url,
                                   sizeof(rc->target_url));
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_TARGET_SHA, rc->target_sha,
                                   sizeof(rc->target_sha));
#ifdef PYLOTOS_OTA_PUBKEY_PEM
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_TARGET_SIG, rc->target_sig,
                                   sizeof(rc->target_sig));
#endif
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_PUSH_TOK, rc->push_token,
                                   sizeof(rc->push_token));
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_LKG_URL, rc->lkg_url, sizeof(rc->lkg_url));
        pylot_ota_nvs_get_str_safe(h, PYLOT_NVS_KEY_LKG_SHA, rc->lkg_sha, sizeof(rc->lkg_sha));
        pylot_ota_wifi_cfg_load_nvs(h, &rc->wifi);
        nvs_close(h);
    }

    /* Fallback: parse Web Flasher JSON config from `"pylotos":"cfg"` if Wi-Fi wasn't mirrored,
     * and extract `ota_key`/`admin_pass` for authenticated `:8266` Rescue Push. */
    if (rc->wifi.wifi_ssid[0] == '\0') {
        (void)pylot_ota_wifi_cfg_load_cfg_json_nvs(&rc->wifi);
    }
    if (nvs_open(PYLOT_CFG_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        size_t jlen = 0;
        if (nvs_get_str(h, PYLOT_CFG_NVS_KEY, NULL, &jlen) == ESP_OK && jlen > 2 && jlen <= 4096) {
            char *jbuf = (char *)malloc(jlen);
            if (jbuf != NULL && nvs_get_str(h, PYLOT_CFG_NVS_KEY, jbuf, &jlen) == ESP_OK) {
                (void)pylot_ota_extract_auth_key(jbuf, rc->auth_key, sizeof(rc->auth_key));
            }
            free(jbuf);
        }
        nvs_close(h);
    }
}

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data) {
    (void)arg;
    (void)data;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        (void)esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        if (++s_wifi_disc_count < 3) {
            (void)esp_wifi_connect();
        } else {
            xEventGroupSetBits(s_wifi_ev, WIFI_FAIL_BIT);
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        s_wifi_disc_count = 0;
        xEventGroupSetBits(s_wifi_ev, WIFI_CONNECTED_BIT);
    }
}

static bool wifi_try_ssid(const char *ssid, const char *pass) {
    if (ssid == NULL || ssid[0] == '\0') {
        return false;
    }
    wifi_config_t wcfg;
    memset(&wcfg, 0, sizeof(wcfg));
    strncpy((char *)wcfg.sta.ssid, ssid, sizeof(wcfg.sta.ssid) - 1);
    if (pass != NULL) {
        strncpy((char *)wcfg.sta.password, pass, sizeof(wcfg.sta.password) - 1);
    }
    wcfg.sta.threshold.authmode = (pass != NULL && pass[0] != '\0') ? WIFI_AUTH_WPA_PSK
                                                                    : WIFI_AUTH_OPEN;

    s_wifi_disc_count = 0;
    xEventGroupClearBits(s_wifi_ev, WIFI_CONNECTED_BIT | WIFI_FAIL_BIT);
    (void)esp_wifi_disconnect();
    if (esp_wifi_set_config(WIFI_IF_STA, &wcfg) != ESP_OK) {
        return false;
    }
    (void)esp_wifi_connect();

    EventBits_t bits = xEventGroupWaitBits(s_wifi_ev, WIFI_CONNECTED_BIT | WIFI_FAIL_BIT, pdFALSE,
                                           pdFALSE, pdMS_TO_TICKS(WIFI_CONNECT_MS));
    return (bits & WIFI_CONNECTED_BIT) != 0;
}

static __attribute__((noinline)) bool connect_wifi(const recovery_cfg_t *rc) {
    const pylot_ota_wifi_cfg_t *w = &rc->wifi;
    if (w->wifi_ssid[0] == '\0' && w->wifi2_ssid[0] == '\0') {
        ESP_LOGE(TAG, "No Wi-Fi SSID configured in NVS");
        return false;
    }

    s_wifi_ev = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    s_sta_netif = esp_netif_create_default_wifi_sta();

    if (w->hostname[0] != '\0') {
        (void)esp_netif_set_hostname(s_sta_netif, w->hostname);
    }

    /* Apply static IPv4 when configured so LAN Push reaches the exact expected IP. */
    if (strcmp(w->ip_mode, "static") == 0) {
        uint8_t ip4[4], mk4[4], gw4[4], dn4[4];
        if (pylot_ota_parse_ipv4(w->ip_addr, ip4) && pylot_ota_parse_ipv4(w->ip_mask, mk4) &&
            pylot_ota_parse_ipv4(w->ip_gw, gw4)) {
            esp_netif_ip_info_t info;
            memset(&info, 0, sizeof(info));
            IP4_ADDR(&info.ip, ip4[0], ip4[1], ip4[2], ip4[3]);
            IP4_ADDR(&info.netmask, mk4[0], mk4[1], mk4[2], mk4[3]);
            IP4_ADDR(&info.gw, gw4[0], gw4[1], gw4[2], gw4[3]);
            (void)esp_netif_dhcpc_stop(s_sta_netif);
            (void)esp_netif_set_ip_info(s_sta_netif, &info);
            if (pylot_ota_parse_ipv4(w->ip_dns1, dn4)) {
                esp_netif_dns_info_t dns;
                memset(&dns, 0, sizeof(dns));
                dns.ip.type = ESP_IPADDR_TYPE_V4;
                IP4_ADDR(&dns.ip.u_addr.ip4, dn4[0], dn4[1], dn4[2], dn4[3]);
                (void)esp_netif_set_dns_info(s_sta_netif, ESP_NETIF_DNS_MAIN, &dns);
            }
        }
    }

    wifi_init_config_t init_cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init_cfg));
    ESP_ERROR_CHECK(
        esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL));
    ESP_ERROR_CHECK(
        esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());

    if (wifi_try_ssid(w->wifi_ssid, w->wifi_pass)) {
        return true;
    }
    feed_wdt();
    if (w->wifi2_ssid[0] != '\0' && wifi_try_ssid(w->wifi2_ssid, w->wifi2_pass)) {
        return true;
    }
    return false;
}

/* =========================================================================
 * Mode 1: HTTPS / HTTP Pull OTA into `ota_0`
 * ========================================================================= */

typedef struct {
    pylot_ota_stream_t stream;
    esp_err_t err;
} pull_ctx_t;

static esp_err_t pull_http_event(esp_http_client_event_t *evt) {
    pull_ctx_t *ctx = (pull_ctx_t *)evt->user_data;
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

    size_t len = (size_t)evt->data_len;
    esp_err_t werr = pylot_ota_stream_write(&ctx->stream, (const uint8_t *)evt->data, len);
    if (werr != ESP_OK) {
        if (werr == ESP_ERR_OTA_VALIDATE_FAILED) {
            ESP_LOGE(TAG, "Invalid ESP-IDF app header (expected *-ota.bin)");
        }
        ctx->err = werr;
        return werr;
    }
    if ((ctx->stream.written & 0x3FFFu) < len) {
        feed_wdt();
    }
    return ESP_OK;
}

static __attribute__((noinline)) esp_err_t run_pull_ota(const esp_partition_t *ota0, const char *url,
                              const char *expected_sha, const char *expected_sig) {
    (void)expected_sig;
    char norm_sha[PYLOT_SHA256_HEX_LEN + 1];
    if (url == NULL || (strncmp(url, "https://", 8) != 0 && strncmp(url, "http://", 7) != 0)) {
        return ESP_ERR_INVALID_ARG;
    }
    if (!pylot_ota_normalize_sha256_hex(expected_sha, norm_sha)) {
        return ESP_ERR_INVALID_ARG;
    }

    pull_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, ota0, ota0->size);
    ctx.err = ESP_OK;

    esp_http_client_config_t hcfg;
    memset(&hcfg, 0, sizeof(hcfg));
    hcfg.url = url;
    hcfg.cert_pem = (strncmp(url, "https://", 8) == 0) ? (const char *)github_roots_pem_start
                                                       : NULL;
    hcfg.timeout_ms = 20000;
    hcfg.buffer_size = HTTP_BUF_RX;
    hcfg.buffer_size_tx = HTTP_BUF_TX;
    hcfg.max_redirection_count = 5;
    hcfg.event_handler = pull_http_event;
    hcfg.user_data = &ctx;

    esp_http_client_handle_t client = esp_http_client_init(&hcfg);
    if (client == NULL) {
        pylot_ota_stream_free_sha(&ctx.stream);
        return ESP_ERR_NO_MEM;
    }

    feed_wdt();
    esp_err_t perr = esp_http_client_perform(client);
    int status = esp_http_client_get_status_code(client);
    esp_http_client_cleanup(client);

    char got_sha[PYLOT_SHA256_HEX_LEN + 1];
    pylot_ota_stream_finish_sha(&ctx.stream, got_sha);

    if (ctx.err != ESP_OK || perr != ESP_OK || status != 200 || !ctx.stream.began) {
        pylot_ota_stream_abort(&ctx.stream);
        return (ctx.err != ESP_OK) ? ctx.err : (perr != ESP_OK ? perr : ESP_FAIL);
    }

    if (!pylot_ota_const_time_eq(got_sha, norm_sha)) {
        ESP_LOGE(TAG, "SHA-256 mismatch: got %.16s expected %.16s", got_sha, norm_sha);
        pylot_ota_stream_abort(&ctx.stream);
        return ESP_ERR_OTA_VALIDATE_FAILED;
    }

#ifdef PYLOTOS_OTA_PUBKEY_PEM
    if (expected_sig != NULL && !verify_recovery_ecdsa_sig(got_sha, expected_sig)) {
        ESP_LOGE(TAG, "ECDSA-P256 OTA signature verification failed");
        pylot_ota_stream_abort(&ctx.stream);
        return ESP_ERR_OTA_VALIDATE_FAILED;
    }
#endif

    esp_err_t eerr = esp_ota_end(ctx.stream.handle);
    if (eerr != ESP_OK) {
        return eerr;
    }
    return esp_ota_set_boot_partition(ota0);
}

/* =========================================================================
 * Mode 2: Hybrid Token-Authenticated LAN Push Receiver on TCP `:8266`
 * ========================================================================= */

static const char *CORS_HDRS =
    "Access-Control-Allow-Origin: *\r\n"
    "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
    "Access-Control-Allow-Headers: Content-Type, X-Pylot-Token, X-Pylot-SHA256\r\n"
    "Access-Control-Allow-Private-Network: true\r\n"
    "Cache-Control: no-store\r\n"
    "Connection: close\r\n";

static void send_http_resp(int sock, int code, const char *status, const char *body) {
    char hdr[512];
    size_t blen = body ? strlen(body) : 0;
    int hlen = snprintf(hdr, sizeof(hdr),
                        "HTTP/1.1 %d %s\r\nContent-Type: application/json\r\n%s"
                        "Content-Length: %u\r\n\r\n",
                        code, status, CORS_HDRS, (unsigned)blen);
    if (hlen > 0) {
        (void)send(sock, hdr, (size_t)hlen, 0);
    }
    if (blen > 0) {
        (void)send(sock, body, blen, 0);
    }
}

static bool find_header_ci(const char *hdrs, const char *name, char *out, size_t out_cap) {
    size_t nlen = strlen(name);
    const char *p = hdrs;
    out[0] = '\0';
    while (*p != '\0') {
        const char *eol = strstr(p, "\r\n");
        if (eol == NULL) {
            break;
        }
        if ((size_t)(eol - p) > nlen + 1) {
            bool eq = true;
            for (size_t i = 0; i < nlen; ++i) {
                if (tolower((unsigned char)p[i]) != tolower((unsigned char)name[i])) {
                    eq = false;
                    break;
                }
            }
            if (eq && p[nlen] == ':') {
                const char *v = p + nlen + 1;
                while (v < eol && (*v == ' ' || *v == '\t')) {
                    ++v;
                }
                size_t vlen = (size_t)(eol - v);
                if (vlen >= out_cap) {
                    vlen = out_cap - 1;
                }
                memcpy(out, v, vlen);
                out[vlen] = '\0';
                return true;
            }
        }
        p = eol + 2;
    }
    return false;
}

typedef enum {
    PUSH_RES_IDLE_TIMEOUT = 0, /**< Client never sent valid header -> `ota_0` untouched. */
    PUSH_RES_OK = 1,           /**< New `ota_0` written, SHA verified, boot set. */
    PUSH_RES_WRITE_FAILED = 2, /**< Failed after `esp_ota_begin(ota_0)` -> trigger LKG. */
} push_result_t;

static void gen_random_hex_16(char out[33]) {
    uint8_t rnd[16];
    esp_fill_random(rnd, sizeof(rnd));
    static const char hex_chars[] = "0123456789abcdef";
    for (size_t i = 0; i < sizeof(rnd); ++i) {
        out[i * 2] = hex_chars[(rnd[i] >> 4) & 0x0Fu];
        out[i * 2 + 1] = hex_chars[rnd[i] & 0x0Fu];
    }
    out[32] = '\0';
}

static __attribute__((noinline)) push_result_t run_push_receiver(const esp_partition_t *ota0, const recovery_cfg_t *rc,
                                       bool rescue_mode, esp_err_t *out_err) {
    *out_err = ESP_ERR_TIMEOUT;
    char norm_sha[PYLOT_SHA256_HEX_LEN + 1] = { 0 };
    char active_tok[PYLOT_PUSH_TOKEN_MAX + 1] = { 0 };
    uint32_t expected_size = rc->target_size;
    char active_nonce[33] = { 0 };

    if (!rescue_mode) {
        if (rc->push_token[0] == '\0' || !pylot_ota_normalize_sha256_hex(rc->target_sha, norm_sha)) {
            *out_err = ESP_ERR_INVALID_ARG;
            return PUSH_RES_IDLE_TIMEOUT;
        }
        strncpy(active_tok, rc->push_token, sizeof(active_tok) - 1u);
    } else if (rc->auth_key[0] == '\0') {
        *out_err = ESP_ERR_NOT_ALLOWED;
        return PUSH_RES_IDLE_TIMEOUT;
    }

    int srv = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (srv < 0) {
        *out_err = ESP_FAIL;
        return PUSH_RES_IDLE_TIMEOUT;
    }
    int yes = 1;
    (void)setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(rc->push_port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);

    if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(srv, 2) != 0) {
        close(srv);
        *out_err = ESP_FAIL;
        return PUSH_RES_IDLE_TIMEOUT;
    }

    ESP_LOGW(TAG, "%s ready on TCP :%u (timeout %us)",
             rescue_mode ? "Authenticated Rescue Push" : "Hybrid Push Recovery",
             (unsigned)rc->push_port, (unsigned)PYLOT_OTA_PUSH_TIMEOUT_SEC);

    int64_t deadline_us = esp_timer_get_time() + ((int64_t)PYLOT_OTA_PUSH_TIMEOUT_SEC * 1000000LL);
    uint8_t *io_buf = (uint8_t *)malloc(PUSH_HDR_BUF_SIZE + PUSH_CHUNK_SIZE);
    if (io_buf == NULL) {
        close(srv);
        *out_err = ESP_ERR_NO_MEM;
        return PUSH_RES_IDLE_TIMEOUT;
    }
    char *hbuf = (char *)io_buf;
    uint8_t *rx_buf = io_buf + PUSH_HDR_BUF_SIZE;

    push_result_t result = PUSH_RES_IDLE_TIMEOUT;

    while (esp_timer_get_time() < deadline_us) {
        feed_wdt();
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(srv, &rfds);
        struct timeval tv = { .tv_sec = 1, .tv_usec = 0 };
        if (select(srv + 1, &rfds, NULL, NULL, &tv) <= 0) {
            continue;
        }

        int cli = accept(srv, NULL, NULL);
        if (cli < 0) {
            continue;
        }
        struct timeval rtv = { .tv_sec = 15, .tv_usec = 0 };
        (void)setsockopt(cli, SOL_SOCKET, SO_RCVTIMEO, &rtv, sizeof(rtv));

        size_t hlen = 0;
        char *body_start = NULL;
        while (hlen + 1 < PUSH_HDR_BUF_SIZE) {
            int n = recv(cli, hbuf + hlen, PUSH_HDR_BUF_SIZE - 1 - hlen, 0);
            if (n <= 0) {
                break;
            }
            hlen += (size_t)n;
            hbuf[hlen] = '\0';
            body_start = strstr(hbuf, "\r\n\r\n");
            if (body_start != NULL) {
                body_start += 4;
                break;
            }
        }

        if (body_start == NULL) {
            close(cli);
            continue;
        }

        if (strncmp(hbuf, "OPTIONS ", 8) == 0) {
            send_http_resp(cli, 204, "No Content", "");
            close(cli);
            continue;
        }

        if (strncmp(hbuf, "GET /api/ota/status", 19) == 0 ||
            strncmp(hbuf, "GET /api/ota/info", 17) == 0) {
            char st_json[320];
            if (rescue_mode) {
                snprintf(st_json, sizeof(st_json),
                         "{\"service\":\"pylotos-ota\",\"recovery_mode\":true,"
                         "\"auth_mode\":\"key\",\"ota_schema\":\"%s\","
                         "\"stage\":\"recovery_rescue\",\"running_slot\":\"ota_1\","
                         "\"ota\":{\"ota_schema\":\"%s\",\"ota_state\":\"recovery_rescue\","
                         "\"slot_size\":%u,\"ota_0_size\":%u}}",
                         PYLOT_OTA_SCHEMA, PYLOT_OTA_SCHEMA, (unsigned)ota0->size,
                         (unsigned)ota0->size);
            } else {
                snprintf(st_json, sizeof(st_json),
                         "{\"service\":\"pylotos-ota\",\"ota_schema\":\"%s\","
                         "\"stage\":\"recovery_ready\",\"mode\":\"asym_push\","
                         "\"running_slot\":\"ota_1\",\"ota_0_size\":%u}",
                         PYLOT_OTA_SCHEMA, (unsigned)ota0->size);
            }
            send_http_resp(cli, 200, "OK", st_json);
            close(cli);
            continue;
        }

        if (rescue_mode && strncmp(hbuf, "GET /api/ota/challenge", 22) == 0) {
            gen_random_hex_16(active_nonce);
            char cjson[128];
            snprintf(cjson, sizeof(cjson), "{\"nonce\":\"%s\",\"auth_mode\":\"key\"}",
                     active_nonce);
            send_http_resp(cli, 200, "OK", cjson);
            close(cli);
            continue;
        }

        if (rescue_mode && strncmp(hbuf, "POST /api/ota/prepare", 21) == 0) {
            char clen_prep[24];
            size_t plen = 0;
            if (find_header_ci(hbuf, "Content-Length", clen_prep, sizeof(clen_prep))) {
                plen = (size_t)strtoul(clen_prep, NULL, 10);
            }
            if (plen == 0 || plen > 1536) {
                send_http_resp(cli, 400, "Bad Request", "{\"error\":\"Invalid prepare body\"}");
                close(cli);
                continue;
            }
            char *pbody = (char *)rx_buf;
            size_t have = hlen - (size_t)(body_start - hbuf);
            if (have > plen) {
                have = plen;
            }
            memcpy(pbody, body_start, have);
            while (have < plen) {
                int n = recv(cli, pbody + have, plen - have, 0);
                if (n <= 0) {
                    break;
                }
                have += (size_t)n;
            }
            pbody[have] = '\0';

            char req_nonce[65] = { 0 };
            char req_digest[65] = { 0 };
            char req_sha[65] = { 0 };
            uint32_t req_size = 0;
            (void)pylot_ota_json_extract_str(pbody, "nonce", req_nonce, sizeof(req_nonce));
            (void)pylot_ota_json_extract_str(pbody, "auth_digest", req_digest, sizeof(req_digest));
            (void)pylot_ota_json_extract_str(pbody, "sha256", req_sha, sizeof(req_sha));
            (void)pylot_ota_json_extract_u32(pbody, "size", &req_size);

            char req_norm_sha[PYLOT_SHA256_HEX_LEN + 1];
            if (!pylot_ota_normalize_sha256_hex(req_sha, req_norm_sha) || req_size == 0 ||
                req_size > ota0->size) {
                send_http_resp(cli, 422, "Unprocessable Entity",
                               "{\"error\":\"Invalid target sha256 or size\"}");
                close(cli);
                continue;
            }
            char preimage[256];
            if (active_nonce[0] == '\0' || !pylot_ota_const_time_eq(req_nonce, active_nonce) ||
                !pylot_ota_build_auth_preimage(req_nonce, rc->auth_key, req_norm_sha, preimage,
                                               sizeof(preimage))) {
                active_nonce[0] = '\0';
                send_http_resp(cli, 401, "Unauthorized", "{\"error\":\"Invalid or expired nonce\"}");
                close(cli);
                continue;
            }
            active_nonce[0] = '\0';

            uint8_t exp_dig[32];
            char exp_hex[PYLOT_SHA256_HEX_LEN + 1];
            mbedtls_sha256((const unsigned char *)preimage, strlen(preimage), exp_dig, 0);
            pylot_ota_digest_to_hex(exp_dig, exp_hex);
            if (!pylot_ota_const_time_eq(req_digest, exp_hex)) {
                send_http_resp(cli, 401, "Unauthorized", "{\"error\":\"Invalid OTA key signature\"}");
                close(cli);
                continue;
            }

            gen_random_hex_16(active_tok);
            memcpy(norm_sha, req_norm_sha, sizeof(norm_sha));
            expected_size = req_size;

            char pjson[256];
            snprintf(pjson, sizeof(pjson),
                     "{\"authorized\":true,\"mode\":\"asym_push\",\"recovery_mode\":true,"
                     "\"token\":\"%s\",\"slot\":\"ota_0\",\"push_port\":%u,"
                     "\"reboot_wait_ms\":0,\"max_size\":%u}",
                     active_tok, (unsigned)rc->push_port, (unsigned)ota0->size);
            send_http_resp(cli, 200, "OK", pjson);
            close(cli);
            continue;
        }

        if (strncmp(hbuf, "POST /api/ota/push", 18) != 0) {
            send_http_resp(cli, 404, "Not Found", "{\"error\":\"Not found in recovery\"}");
            close(cli);
            continue;
        }

        char tok[PYLOT_PUSH_TOKEN_MAX + 2];
        char clen_str[24];
        if (active_tok[0] == '\0' || !find_header_ci(hbuf, "X-Pylot-Token", tok, sizeof(tok)) ||
            !pylot_ota_const_time_eq(tok, active_tok)) {
            send_http_resp(cli, 401, "Unauthorized", "{\"error\":\"Invalid X-Pylot-Token\"}");
            close(cli);
            continue;
        }

        size_t content_len = 0;
        if (find_header_ci(hbuf, "Content-Length", clen_str, sizeof(clen_str))) {
            content_len = (size_t)strtoul(clen_str, NULL, 10);
        }
        if (content_len <= PYLOT_HDR_CHECK_LEN || content_len > ota0->size ||
            (expected_size > 0 && content_len != (size_t)expected_size)) {
            send_http_resp(cli, 413, "Payload Too Large",
                           "{\"error\":\"Invalid Content-Length for ota_0\"}");
            close(cli);
            continue;
        }

        /* Stream pre-buffered tail + socket bytes via shared pre-erase header validator. */
        pylot_ota_stream_t stream;
        pylot_ota_stream_init(&stream, ota0, content_len);

        size_t pre_len = hlen - (size_t)(body_start - hbuf);
        if (pre_len > content_len) {
            pre_len = content_len;
        }
        esp_err_t err = ESP_OK;
        if (pre_len > 0) {
            err = pylot_ota_stream_write(&stream, (const uint8_t *)body_start, pre_len);
        }

        while (err == ESP_OK) {
            size_t received = stream.began ? stream.written : stream.hdr_len;
            if (received >= content_len) {
                break;
            }
            feed_wdt();
            size_t want = content_len - received;
            if (want > PUSH_CHUNK_SIZE) {
                want = PUSH_CHUNK_SIZE;
            }
            int n = recv(cli, rx_buf, want, 0);
            if (n <= 0) {
                err = ESP_ERR_TIMEOUT;
                break;
            }
            err = pylot_ota_stream_write(&stream, rx_buf, (size_t)n);
        }

        if (!stream.began) {
            pylot_ota_stream_free_sha(&stream);
            if (err == ESP_ERR_OTA_VALIDATE_FAILED || err == ESP_ERR_TIMEOUT) {
                send_http_resp(cli, 422, "Unprocessable Entity",
                               "{\"error\":\"Invalid ESP-IDF OTA app header (expected *-ota.bin)\"}");
                close(cli);
                continue;
            }
            send_http_resp(cli, 500, "Internal Server Error",
                           "{\"error\":\"esp_ota_begin failed\"}");
            close(cli);
            *out_err = err;
            result = PUSH_RES_WRITE_FAILED;
            break;
        }

        char got_sha[PYLOT_SHA256_HEX_LEN + 1];
        pylot_ota_stream_finish_sha(&stream, got_sha);

        if (err != ESP_OK || stream.written != content_len ||
            !pylot_ota_const_time_eq(got_sha, norm_sha)) {
            pylot_ota_stream_abort(&stream);
            send_http_resp(cli, 422, "Unprocessable Entity",
                           "{\"error\":\"Firmware stream or SHA-256 verification failed\"}");
            close(cli);
            *out_err = (err != ESP_OK) ? err : ESP_ERR_OTA_VALIDATE_FAILED;
            result = PUSH_RES_WRITE_FAILED;
            break;
        }

        err = esp_ota_end(stream.handle);
        if (err == ESP_OK) {
            err = esp_ota_set_boot_partition(ota0);
        }
        if (err != ESP_OK) {
            send_http_resp(cli, 500, "Internal Server Error",
                           "{\"error\":\"Failed to finalize ota_0\"}");
            close(cli);
            *out_err = err;
            result = PUSH_RES_WRITE_FAILED;
            break;
        }

        char ok_json[192];
        snprintf(ok_json, sizeof(ok_json),
                 "{\"ok\":true,\"slot\":\"ota_0\",\"sha256\":\"%s\",\"rebooting\":true}", got_sha);
        send_http_resp(cli, 200, "OK", ok_json);
        vTaskDelay(pdMS_TO_TICKS(300));
        close(cli);
        *out_err = ESP_OK;
        result = PUSH_RES_OK;
        break;
    }

    free(io_buf);
    close(srv);
    return result;
}

static void enter_fatal_sleep(int32_t err_code) {
    ESP_LOGE(TAG, "Recovery fatal (err=%ld); entering 60s deep sleep cycle", (long)err_code);
    nvs_save_state(PYLOT_OTA_RECOVERY_FATAL, PYLOT_OTA_MAX_RETRIES, err_code);
    esp_deep_sleep(FATAL_SLEEP_US);
}

static void enter_fatal_or_rescue(const esp_partition_t *ota0, const recovery_cfg_t *rc,
                                  int32_t err_code) {
    if (ota0 != NULL && rc != NULL && rc->auth_key[0] != '\0') {
        ESP_LOGW(TAG, "No usable LKG URL; opening key-authenticated :8266 Rescue Push window");
        esp_err_t rerr = ESP_OK;
        push_result_t rres = run_push_receiver(ota0, rc, true, &rerr);
        if (rres == PUSH_RES_OK) {
            nvs_save_state(PYLOT_OTA_VERIFYING, 0, ESP_OK);
            esp_restart();
        }
    }
    enter_fatal_sleep(err_code);
}

void app_main(void) {
    /* 1. Verify we are strictly running from `ota_1` and locate explicit `ota_0`. */
    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *ota0 =
        esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_OTA_0, NULL);
    if (running == NULL || running->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_1 || ota0 == NULL) {
        ESP_LOGE(TAG, "Partition invariant violated (expected running=ota_1 and target=ota_0)");
        esp_deep_sleep(FATAL_SLEEP_US);
    }

    /* 2. Self-validate Recovery so future `update_recovery()` writes confirm cleanly. */
    (void)esp_ota_mark_app_valid_cancel_rollback();

    /* 3. Init NVS without wiping user config unless NVS pages are truly corrupt. */
    esp_err_t nerr = nvs_flash_init();
    if (nerr == ESP_ERR_NVS_NO_FREE_PAGES || nerr == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        nerr = nvs_flash_init();
    }
    ESP_ERROR_CHECK(nerr);

    static recovery_cfg_t rc;
    load_recovery_cfg(&rc);
    ESP_LOGW(TAG, "PylotOS Recovery booted: state=%s retry=%u", pylot_ota_state_name(rc.state),
             (unsigned)rc.retry_cnt);

    /* 4. Handle bootloader rollback or unexpected boot into Recovery. */
    bool need_rescue_only = false;
    if (rc.state == PYLOT_OTA_VERIFYING) {
        ESP_LOGW(TAG, "New ota_0 rolled back before confirm_boot; switching to LKG fallback");
        if (rc.lkg_url[0] != '\0' && rc.lkg_sha[0] != '\0') {
            rc.state = PYLOT_OTA_FALLBACK_LKG;
            rc.retry_cnt = 0;
            nvs_save_state(rc.state, 0, ESP_ERR_OTA_ROLLBACK_FAILED);
        } else if (rc.auth_key[0] != '\0') {
            need_rescue_only = true;
        } else {
            enter_fatal_sleep(ESP_ERR_OTA_ROLLBACK_FAILED);
        }
    } else if (rc.state == PYLOT_OTA_IDLE) {
        if (rc.lkg_url[0] != '\0' && rc.lkg_sha[0] != '\0') {
            rc.state = PYLOT_OTA_FALLBACK_LKG;
            rc.retry_cnt = 0;
            nvs_save_state(rc.state, 0, ESP_ERR_OTA_VALIDATE_FAILED);
        } else if (rc.auth_key[0] != '\0') {
            need_rescue_only = true;
        } else {
            enter_fatal_sleep(ESP_ERR_OTA_VALIDATE_FAILED);
        }
    } else if (rc.state == PYLOT_OTA_RECOVERY_FATAL) {
        /* On deep-sleep wake, retry LKG if available, else authenticated Rescue Push. */
        if (rc.lkg_url[0] != '\0' && rc.lkg_sha[0] != '\0') {
            rc.state = PYLOT_OTA_FALLBACK_LKG;
            rc.retry_cnt = 0;
        } else if (rc.target_url[0] != '\0' && rc.target_sha[0] != '\0') {
            rc.state = PYLOT_OTA_PULL_PENDING;
            rc.retry_cnt = 0;
        } else if (rc.auth_key[0] != '\0') {
            need_rescue_only = true;
        } else {
            enter_fatal_sleep(ESP_ERR_NOT_FOUND);
        }
    }

    /* 5. Connect to Wi-Fi STA. */
    if (!connect_wifi(&rc)) {
        uint8_t next_retry = (uint8_t)(rc.retry_cnt + 1u);
        if (rc.state == PYLOT_OTA_PUSH_PENDING) {
            /* `ota_0` was never touched; restore main OS so user isn't stranded. */
            nvs_save_state(PYLOT_OTA_IDLE, 0, ESP_ERR_WIFI_NOT_CONNECT);
            (void)esp_ota_set_boot_partition(ota0);
            esp_restart();
        }
        if (next_retry >= PYLOT_OTA_MAX_RETRIES) {
            enter_fatal_sleep(ESP_ERR_WIFI_NOT_CONNECT);
        }
        nvs_save_state(rc.state, next_retry, ESP_ERR_WIFI_NOT_CONNECT);
        esp_restart();
    }

    if (need_rescue_only) {
        enter_fatal_or_rescue(ota0, &rc, ESP_ERR_OTA_ROLLBACK_FAILED);
    }

    /* 6. Execute staged Hybrid Push or HTTPS Pull into `ota_0`. */
    if (rc.state == PYLOT_OTA_PUSH_PENDING) {
        esp_err_t perr = ESP_OK;
        push_result_t pres = run_push_receiver(ota0, &rc, false, &perr);
        if (pres == PUSH_RES_OK) {
            nvs_save_state(PYLOT_OTA_VERIFYING, 0, ESP_OK);
            esp_restart();
        } else if (pres == PUSH_RES_IDLE_TIMEOUT) {
            /* Untouched `ota_0`: return cleanly to main firmware. */
            nvs_save_state(PYLOT_OTA_IDLE, 0, perr);
            (void)esp_ota_set_boot_partition(ota0);
            esp_restart();
        } else {
            if (rc.lkg_url[0] != '\0' && rc.lkg_sha[0] != '\0') {
                nvs_save_state(PYLOT_OTA_FALLBACK_LKG, 0, perr);
                esp_restart();
            }
            enter_fatal_or_rescue(ota0, &rc, perr);
        }
    }

    const char *dl_url = (rc.state == PYLOT_OTA_FALLBACK_LKG) ? rc.lkg_url : rc.target_url;
    const char *dl_sha = (rc.state == PYLOT_OTA_FALLBACK_LKG) ? rc.lkg_sha : rc.target_sha;
#ifdef PYLOTOS_OTA_PUBKEY_PEM
    const char *dl_sig = (rc.state == PYLOT_OTA_FALLBACK_LKG) ? NULL : rc.target_sig;
#else
    const char *dl_sig = NULL;
#endif
    esp_err_t oerr = run_pull_ota(ota0, dl_url, dl_sha, dl_sig);
    if (oerr == ESP_OK) {
        nvs_save_state(PYLOT_OTA_VERIFYING, 0, ESP_OK);
        esp_restart();
    }

    uint8_t next_retry = (uint8_t)(rc.retry_cnt + 1u);
    if (next_retry >= PYLOT_OTA_MAX_RETRIES) {
        if (rc.state == PYLOT_OTA_PULL_PENDING && rc.lkg_url[0] != '\0' && rc.lkg_sha[0] != '\0') {
            nvs_save_state(PYLOT_OTA_FALLBACK_LKG, 0, oerr);
            esp_restart();
        }
        enter_fatal_or_rescue(ota0, &rc, oerr);
    }
    nvs_save_state(rc.state, next_retry, oerr);
    esp_restart();
}
