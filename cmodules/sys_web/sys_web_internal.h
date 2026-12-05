/**
 * @file sys_web_internal.h
 * @brief Internal dual-core architecture definitions for `cmodules/sys_web`.
 *
 * Pinning strategy:
 * - Dual-core ESP32 / ESP32-S3 (`CONFIG_FREERTOS_UNICORE == 0`):
 *   - Core 0 (`PRO_CPU`): Wi-Fi/LwIP + native C HTTP (`:80`) / HTTPS (`:443`) + ACME v2 auto-renew task.
 *   - Core 1 (`APP_CPU`): MicroPython VM (`pylotos.ui`), DMA LCD rendering, `:8266` JSON API.
 * - Single-core ESP32-C3 / ESP32-C6 (`CONFIG_FREERTOS_UNICORE == 1`):
 *   - Core 0 handles both cooperatively via FreeRTOS priorities (`tskNO_AFFINITY` / `0`).
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/pk.h"
#include "sdkconfig.h"

#ifdef __cplusplus
extern "C" {
#endif

#if defined(CONFIG_FREERTOS_UNICORE) && CONFIG_FREERTOS_UNICORE
#define PYLOT_NET_CORE_ID 0
#define PYLOT_IS_DUAL_CORE 0
#else
#define PYLOT_NET_CORE_ID 0 /* PRO_CPU: keeps Core 1 (APP_CPU) free for MicroPython + LCD DMA */
#define PYLOT_IS_DUAL_CORE 1
#endif

#define PYLOT_TLS_NVS_NS       "pylotos_tls"
#define PYLOT_UI_EVT_MAX_BYTES 512
#define PYLOT_UI_EVT_QUEUE_LEN 16
#define PYLOT_MAX_UI_JSON_BYTES 32768
#define PYLOT_CERT_PEM_MAX     6144
#define PYLOT_KEY_PEM_MAX      1024

typedef struct {
    bool http_enabled;
    uint16_t http_port;
    bool https_enabled;
    uint16_t https_port;
    bool redirect_https;
    bool allow_self_signed;
    char auth_token[65];
} sys_web_cfg_t;

typedef struct {
    bool enabled;
    bool staging;
    char domain[128];
    char email[128];
    char challenge[16];     /* "dns-01" | "http-01" */
    char dns_provider[24];  /* "duckdns" | "cloudflare" | "webhook" */
    char dns_token[192];    /* Write-only API token / bearer secret */
    char dns_zone_id[64];   /* Optional Cloudflare zone_id or webhook URL */
    char dns_webhook[192];  /* Optional webhook endpoint for custom DNS-01 */
} sys_acme_cfg_t;

#define PYLOT_ADMIN_RPC_BODY_MAX  4096
#define PYLOT_ADMIN_RPC_RESP_MAX  16384
#define PYLOT_SSH_RING_BYTES      2048

typedef struct {
    bool http_enabled;
    uint16_t http_port;
    bool https_enabled;
    uint16_t https_port;
    bool redirect_https;
    bool allow_self_signed;
} sys_admin_cfg_t;

typedef struct {
    bool enabled;
    uint16_t port;
    char username[32];
    char password[96];
    char pubkey[256];
} sys_ssh_cfg_t;

typedef struct {
    bool enabled;
    bool running;
    uint16_t port;
    bool connected;
    char peer[48];
    uint32_t auth_failures;
} sys_ssh_status_t;

typedef struct {
    bool http_running;
    bool https_running;
    uint16_t http_port;
    uint16_t https_port;
    bool admin_http_running;
    bool admin_https_running;
    uint16_t admin_http_port;
    uint16_t admin_https_port;
    bool has_cert;
    bool cert_self_signed;
    int32_t cert_days_left;
    int64_t cert_not_after;
    char cert_subject[128];
    uint32_t ui_rev;
    uint32_t req_count;
} sys_web_status_t;

typedef struct {
    bool enabled;
    bool running;
    bool staging;
    char state[24];      /* "idle" | "waiting_ntp" | "issuing" | "valid" | "error" */
    char domain[128];
    char challenge[16];
    char dns_provider[24];
    char last_error[160];
    int32_t days_left;
    int64_t last_attempt_epoch;
} sys_acme_status_t;

typedef struct {
    uint32_t req_id;
    char method[8];
    char path[64];
    char token[65];
    size_t body_len;
    char body[]; /* NUL-terminated, exact size body_len + 1 */
} sys_admin_rpc_req_t;

/* --- Web Server & Admin Server (web_server.c) --- */
esp_err_t sys_web_server_start(const sys_web_cfg_t *cfg);
esp_err_t sys_web_server_stop(void);
esp_err_t sys_admin_server_start(const sys_admin_cfg_t *cfg);
esp_err_t sys_admin_server_stop(void);
sys_admin_rpc_req_t *sys_admin_take_rpc(void);
bool sys_admin_reply_rpc(uint32_t req_id, int status_code, const char *json, size_t len);
void sys_web_server_get_status(sys_web_status_t *out);
esp_err_t sys_web_publish_ui_state(uint32_t rev, const char *json, size_t len);
bool sys_web_poll_ui_event(char *out_buf, size_t out_cap);

/* --- TLS Certificate, Shared ECDSA P-256 & HTTP-01 Challenge Bridge (web_server.c) --- */
void sys_web_set_http01_challenge(const char *token, const char *key_auth);
void sys_web_clear_http01_challenge(void);
esp_err_t sys_web_install_cert_pem(const char *cert_pem, size_t cert_len,
                                   const char *key_pem, size_t key_len,
                                   bool self_signed, bool save_nvs);
bool sys_web_load_cert_from_nvs(void);
bool sys_web_inspect_active_cert(int32_t *out_days_left, int64_t *out_not_after,
                                 char *out_subject, size_t subj_cap, bool *out_self_signed);
esp_err_t sys_web_generate_self_signed(const char *common_name);
bool sys_web_load_or_create_ec_key(const char *nvs_key, mbedtls_pk_context *pk,
                                   mbedtls_ctr_drbg_context *drbg);
bool sys_web_ec_pubkey_uncompressed(mbedtls_pk_context *pk, uint8_t out_q[65]);
bool sys_web_ec_sign_rs(mbedtls_pk_context *pk, mbedtls_ctr_drbg_context *drbg,
                        const uint8_t digest[32], uint8_t out_rs[64]);

/* --- ACME v2 Let's Encrypt Auto-Renewal Engine (acme_client.c) --- */
esp_err_t sys_acme_configure(const sys_acme_cfg_t *cfg);
esp_err_t sys_acme_trigger_renew(void);
void sys_acme_stop(void);
void sys_acme_get_status(sys_acme_status_t *out);

/* --- Native C SSHv2 Server on Core 0 (sshd.c) --- */
esp_err_t sys_ssh_start(const sys_ssh_cfg_t *cfg);
esp_err_t sys_ssh_stop(void);
void sys_ssh_get_status(sys_ssh_status_t *out);
bool sys_ssh_is_connected(void);
size_t sys_ssh_read(uint8_t *out, size_t max_len);
size_t sys_ssh_write(const uint8_t *data, size_t len);
void sys_ssh_get_win_size(uint16_t *cols, uint16_t *rows);
void sys_ssh_close_session(void);

#ifdef __cplusplus
}
#endif
