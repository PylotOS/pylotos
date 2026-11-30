/**
 * @file acme_client.c
 * @brief Native C Let's Encrypt (ACME v2 / RFC 8555) client & continuous auto-renewal daemon.
 *
 * Pinned to Core 0 (`PRO_CPU` on dual-core ESP32/ESP32-S3) so ECDSA P-256 key generation,
 * TLS communication with Let's Encrypt, DNS-01/HTTP-01 validation, and 30-day automatic
 * certificate renewal never block MicroPython UI rendering on Core 1.
 */

#include "sys_web_internal.h"
#include "acme_helpers.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "freertos/idf_additions.h"
#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "mbedtls/ctr_drbg.h"
#include "mbedtls/ecp.h"
#include "mbedtls/entropy.h"
#include "mbedtls/oid.h"
#include "mbedtls/pk.h"
#include "mbedtls/sha256.h"
#include "mbedtls/version.h"
#include "mbedtls/x509_csr.h"

static const char *TAG = "pylotos_acme";

#define ACME_DIR_PROD    "https://acme-v02.api.letsencrypt.org/directory"
#define ACME_DIR_STAGING "https://acme-staging-v02.api.letsencrypt.org/directory"
#define ACME_RENEW_DAYS  30
#define ACME_CHECK_MS    (6u * 3600u * 1000u)
#define ACME_HTTP_MAX    12288

static SemaphoreHandle_t s_acme_lock = NULL;
static TaskHandle_t s_acme_task = NULL;
static volatile bool s_acme_stop_req = false;
static volatile bool s_acme_force_req = false;

static sys_acme_cfg_t s_acme_cfg;
static sys_acme_status_t s_acme_st = {
    .enabled = false,
    .running = false,
    .staging = false,
    .state = "idle",
    .days_left = -1,
};

typedef struct {
    char *buf;
    size_t len;
    size_t cap;
    char nonce[128];
    char location[256];
} acme_http_resp_t;

static void ensure_acme_lock(void) {
    if (s_acme_lock == NULL) {
        s_acme_lock = xSemaphoreCreateMutex();
    }
}

static void set_acme_state(const char *state, const char *err_msg) {
    ensure_acme_lock();
    xSemaphoreTake(s_acme_lock, portMAX_DELAY);
    strncpy(s_acme_st.state, state ? state : "idle", sizeof(s_acme_st.state) - 1u);
    s_acme_st.state[sizeof(s_acme_st.state) - 1u] = '\0';
    if (err_msg != NULL) {
        strncpy(s_acme_st.last_error, err_msg, sizeof(s_acme_st.last_error) - 1u);
        s_acme_st.last_error[sizeof(s_acme_st.last_error) - 1u] = '\0';
    }
    xSemaphoreGive(s_acme_lock);
}

static esp_err_t acme_http_evt(esp_http_client_event_t *evt) {
    acme_http_resp_t *r = (acme_http_resp_t *)evt->user_data;
    if (r == NULL) {
        return ESP_OK;
    }
    if (evt->event_id == HTTP_EVENT_ON_HEADER && evt->header_key && evt->header_value) {
        if (strcasecmp(evt->header_key, "Replay-Nonce") == 0) {
            strncpy(r->nonce, evt->header_value, sizeof(r->nonce) - 1u);
            r->nonce[sizeof(r->nonce) - 1u] = '\0';
        } else if (strcasecmp(evt->header_key, "Location") == 0) {
            strncpy(r->location, evt->header_value, sizeof(r->location) - 1u);
            r->location[sizeof(r->location) - 1u] = '\0';
        }
    } else if (evt->event_id == HTTP_EVENT_ON_DATA && evt->data && evt->data_len > 0) {
        if (r->buf != NULL && r->len + (size_t)evt->data_len < r->cap) {
            memcpy(r->buf + r->len, evt->data, (size_t)evt->data_len);
            r->len += (size_t)evt->data_len;
            r->buf[r->len] = '\0';
        }
    }
    return ESP_OK;
}

static int acme_http_request(const char *url, esp_http_client_method_t method,
                             const char *content_type, const char *auth_hdr,
                             const char *accept_hdr, const char *body,
                             acme_http_resp_t *resp) {
    resp->len = 0;
    resp->nonce[0] = '\0';
    resp->location[0] = '\0';
    if (resp->buf != NULL && resp->cap > 0) {
        resp->buf[0] = '\0';
    }

    esp_http_client_config_t cfg = {
        .url = url,
        .method = method,
        .crt_bundle_attach = esp_crt_bundle_attach,
        .timeout_ms = 20000,
        .buffer_size = 2048,
        .buffer_size_tx = 2048,
        .user_agent = "PylotOS-ACME/1.0",
        .event_handler = acme_http_evt,
        .user_data = resp,
    };
    esp_http_client_handle_t cli = esp_http_client_init(&cfg);
    if (cli == NULL) {
        return -1;
    }
    if (content_type != NULL) {
        (void)esp_http_client_set_header(cli, "Content-Type", content_type);
    }
    if (auth_hdr != NULL && auth_hdr[0] != '\0') {
        (void)esp_http_client_set_header(cli, "Authorization", auth_hdr);
    }
    if (accept_hdr != NULL) {
        (void)esp_http_client_set_header(cli, "Accept", accept_hdr);
    }
    if (body != NULL) {
        (void)esp_http_client_set_post_field(cli, body, (int)strlen(body));
    }

    esp_err_t err = esp_http_client_perform(cli);
    int status = (err == ESP_OK) ? esp_http_client_get_status_code(cli) : -1;
    esp_http_client_cleanup(cli);
    return status;
}

/* Load persistent ECDSA P-256 ACME account key from NVS, or generate and save a new one */
static bool load_or_create_account_key(mbedtls_pk_context *pk, mbedtls_ctr_drbg_context *drbg) {
    nvs_handle_t h;
    char pem[PYLOT_KEY_PEM_MAX];
    size_t plen = sizeof(pem);
    bool loaded = false;

    if (nvs_open(PYLOT_TLS_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_str(h, "acct_key", pem, &plen) == ESP_OK && plen > 64) {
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
        return true;
    }

    mbedtls_pk_free(pk);
    mbedtls_pk_init(pk);
    if (mbedtls_pk_setup(pk, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) != 0 ||
        mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(*pk),
                            mbedtls_ctr_drbg_random, drbg) != 0) {
        return false;
    }
    memset(pem, 0, sizeof(pem));
    if (mbedtls_pk_write_key_pem(pk, (unsigned char *)pem, sizeof(pem)) != 0) {
        return false;
    }
    if (nvs_open(PYLOT_TLS_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
        (void)nvs_set_str(h, "acct_key", pem);
        (void)nvs_commit(h);
        nvs_close(h);
    }
    return true;
}

/* Build canonical RFC 7638 JWK & Base64URL SHA-256 thumbprint for ECDSA P-256 public key */
static bool build_jwk_and_thumbprint(mbedtls_pk_context *pk, char *jwk_out, size_t jwk_cap,
                                     char *thumb_out, size_t thumb_cap) {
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
    char xb64[64], yb64[64];
    if (sys_web_b64url_encode(pt + 1u, 32u, xb64, sizeof(xb64)) == 0 ||
        sys_web_b64url_encode(pt + 33u, 32u, yb64, sizeof(yb64)) == 0) {
        return false;
    }
    int jn = snprintf(jwk_out, jwk_cap,
                      "{\"crv\":\"P-256\",\"kty\":\"EC\",\"x\":\"%s\",\"y\":\"%s\"}",
                      xb64, yb64);
    if (jn <= 0 || (size_t)jn >= jwk_cap) {
        return false;
    }
    uint8_t hash[32];
    if (mbedtls_sha256((const unsigned char *)jwk_out, (size_t)jn, hash, 0) != 0) {
        return false;
    }
    return sys_web_b64url_encode(hash, 32u, thumb_out, thumb_cap) > 0;
}

/* Sign and POST an ACME v2 ES256 JWS request; updates `nonce_io` from Replay-Nonce header */
static int acme_jws_post(const char *url, const char *payload_json,
                         const char *kid, const char *jwk_json,
                         char *nonce_io, size_t nonce_cap,
                         mbedtls_pk_context *acct_pk, mbedtls_ctr_drbg_context *drbg,
                         acme_http_resp_t *resp, const char *accept_hdr) {
    char *prot_raw = (char *)malloc(768);
    char *prot_b64 = (char *)malloc(1024);
    size_t pay_len = payload_json ? strlen(payload_json) : 0u;
    size_t pay_b64_cap = ((pay_len * 4u) / 3u) + 16u;
    char *pay_b64 = (char *)malloc(pay_b64_cap);
    char *jws_body = (char *)malloc(pay_b64_cap + 1400u);
    int status = -1;

    if (!prot_raw || !prot_b64 || !pay_b64 || !jws_body) {
        goto done;
    }

    if (kid != NULL && kid[0] != '\0') {
        snprintf(prot_raw, 768,
                 "{\"alg\":\"ES256\",\"kid\":\"%s\",\"nonce\":\"%s\",\"url\":\"%s\"}",
                 kid, nonce_io, url);
    } else {
        snprintf(prot_raw, 768,
                 "{\"alg\":\"ES256\",\"jwk\":%s,\"nonce\":\"%s\",\"url\":\"%s\"}",
                 jwk_json, nonce_io, url);
    }

    size_t pl = sys_web_b64url_encode((const uint8_t *)prot_raw, strlen(prot_raw), prot_b64, 1024);
    size_t bl = 0;
    if (pay_len > 0) {
        bl = sys_web_b64url_encode((const uint8_t *)payload_json, pay_len, pay_b64, pay_b64_cap);
    } else {
        pay_b64[0] = '\0';
    }
    if (pl == 0) {
        goto done;
    }

    /* Hash `prot_b64 + "." + pay_b64` streamingly with SHA-256 */
    uint8_t digest[32];
    mbedtls_sha256_context sha;
    mbedtls_sha256_init(&sha);
    mbedtls_sha256_starts(&sha, 0);
    mbedtls_sha256_update(&sha, (const unsigned char *)prot_b64, pl);
    mbedtls_sha256_update(&sha, (const unsigned char *)".", 1);
    if (bl > 0) {
        mbedtls_sha256_update(&sha, (const unsigned char *)pay_b64, bl);
    }
    mbedtls_sha256_finish(&sha, digest);
    mbedtls_sha256_free(&sha);

    uint8_t sig_der[128];
    size_t sig_der_len = 0;
#if MBEDTLS_VERSION_MAJOR >= 3
    if (mbedtls_pk_sign(acct_pk, MBEDTLS_MD_SHA256, digest, 32,
                        sig_der, sizeof(sig_der), &sig_der_len,
                        mbedtls_ctr_drbg_random, drbg) != 0) {
        goto done;
    }
#else
    if (mbedtls_pk_sign(acct_pk, MBEDTLS_MD_SHA256, digest, 32,
                        sig_der, &sig_der_len, mbedtls_ctr_drbg_random, drbg) != 0) {
        goto done;
    }
#endif
    uint8_t sig_rs[64];
    if (!sys_web_ecdsa_der_to_rs(sig_der, sig_der_len, sig_rs)) {
        goto done;
    }
    char sig_b64[128];
    if (sys_web_b64url_encode(sig_rs, 64u, sig_b64, sizeof(sig_b64)) == 0) {
        goto done;
    }

    snprintf(jws_body, pay_b64_cap + 1400u,
             "{\"protected\":\"%s\",\"payload\":\"%s\",\"signature\":\"%s\"}",
             prot_b64, pay_b64, sig_b64);

    status = acme_http_request(url, HTTP_METHOD_POST, "application/jose+json",
                               NULL, accept_hdr, jws_body, resp);
    if (resp->nonce[0] != '\0') {
        strncpy(nonce_io, resp->nonce, nonce_cap - 1u);
        nonce_io[nonce_cap - 1u] = '\0';
    }

done:
    free(prot_raw);
    free(prot_b64);
    free(pay_b64);
    free(jws_body);
    return status;
}

/* Locate a specific challenge object ("http-01" or "dns-01") inside an ACME authz JSON */
static bool find_acme_challenge(const char *authz_json, const char *want_type,
                                char *url_out, size_t url_cap,
                                char *tok_out, size_t tok_cap) {
    char needle[40];
    snprintf(needle, sizeof(needle), "\"%s\"", want_type);
    const char *hit = strstr(authz_json, needle);
    if (hit == NULL) {
        return false;
    }
    /* Walk back to opening '{' of this challenge object */
    const char *obj_start = hit;
    while (obj_start > authz_json && *obj_start != '{') {
        obj_start--;
    }
    const char *obj_end = strchr(hit, '}');
    if (obj_end == NULL || obj_end <= obj_start) {
        return false;
    }
    size_t len = (size_t)(obj_end - obj_start + 1);
    char *slice = (char *)malloc(len + 1u);
    if (slice == NULL) {
        return false;
    }
    memcpy(slice, obj_start, len);
    slice[len] = '\0';
    bool ok = sys_web_json_get_str(slice, "url", url_out, url_cap) &&
              sys_web_json_get_str(slice, "token", tok_out, tok_cap);
    free(slice);
    return ok;
}

/* DNS-01 TXT record update & cleanup for DuckDNS, Cloudflare, and generic HTTPS Webhook */
static bool dns01_apply(const sys_acme_cfg_t *cfg, const char *txt_value, bool cleanup,
                        char *cf_record_id, size_t cf_id_cap, acme_http_resp_t *resp) {
    if (strcasecmp(cfg->dns_provider, "duckdns") == 0) {
        char sub[128];
        strncpy(sub, cfg->domain, sizeof(sub) - 1u);
        sub[sizeof(sub) - 1u] = '\0';
        char *sfx = strstr(sub, ".duckdns.org");
        if (sfx != NULL) {
            *sfx = '\0';
        }
        char url[512];
        if (cleanup) {
            snprintf(url, sizeof(url),
                     "https://www.duckdns.org/update?domains=%s&token=%s&txt=&clear=true",
                     sub, cfg->dns_token);
        } else {
            snprintf(url, sizeof(url),
                     "https://www.duckdns.org/update?domains=%s&token=%s&txt=%s",
                     sub, cfg->dns_token, txt_value);
        }
        int st = acme_http_request(url, HTTP_METHOD_GET, NULL, NULL, NULL, NULL, resp);
        return (st == 200 && resp->buf && strstr(resp->buf, "OK") != NULL);
    }

    if (strcasecmp(cfg->dns_provider, "cloudflare") == 0 && cfg->dns_zone_id[0] != '\0') {
        char auth[224];
        snprintf(auth, sizeof(auth), "Bearer %s", cfg->dns_token);
        char url[256];
        if (cleanup) {
            if (cf_record_id == NULL || cf_record_id[0] == '\0') {
                return true;
            }
            snprintf(url, sizeof(url),
                     "https://api.cloudflare.com/client/v4/zones/%s/dns_records/%s",
                     cfg->dns_zone_id, cf_record_id);
            int st = acme_http_request(url, HTTP_METHOD_DELETE, "application/json", auth, NULL, NULL, resp);
            return (st >= 200 && st < 300);
        }
        snprintf(url, sizeof(url),
                 "https://api.cloudflare.com/client/v4/zones/%s/dns_records",
                 cfg->dns_zone_id);
        char body[384];
        snprintf(body, sizeof(body),
                 "{\"type\":\"TXT\",\"name\":\"_acme-challenge.%s\",\"content\":\"%s\",\"ttl\":120}",
                 cfg->domain, txt_value);
        int st = acme_http_request(url, HTTP_METHOD_POST, "application/json", auth, NULL, body, resp);
        if (st >= 200 && st < 300 && cf_record_id != NULL && resp->buf != NULL) {
            (void)sys_web_json_get_str(resp->buf, "id", cf_record_id, cf_id_cap);
            return true;
        }
        return false;
    }

    if (strcasecmp(cfg->dns_provider, "webhook") == 0 && cfg->dns_webhook[0] != '\0') {
        char auth[224] = { 0 };
        if (cfg->dns_token[0] != '\0') {
            snprintf(auth, sizeof(auth), "Bearer %s", cfg->dns_token);
        }
        char body[384];
        snprintf(body, sizeof(body),
                 "{\"action\":\"%s\",\"domain\":\"%s\",\"record\":\"_acme-challenge.%s\",\"value\":\"%s\"}",
                 cleanup ? "cleanup" : "present", cfg->domain, cfg->domain, txt_value);
        int st = acme_http_request(cfg->dns_webhook, HTTP_METHOD_POST, "application/json",
                                   auth[0] ? auth : NULL, NULL, body, resp);
        return (st >= 200 && st < 300);
    }

    return false;
}

static bool run_acme_issuance(const sys_acme_cfg_t *cfg) {
    if (cfg->domain[0] == '\0') {
        set_acme_state("error", "acme_domain is empty");
        return false;
    }
    set_acme_state("issuing", "");

    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context drbg;
    mbedtls_pk_context acct_pk;
    mbedtls_pk_context dom_pk;
    mbedtls_x509write_csr csr;
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&drbg);
    mbedtls_pk_init(&acct_pk);
    mbedtls_pk_init(&dom_pk);
    mbedtls_x509write_csr_init(&csr);

    bool ok = false;
    bool http01_active = false;
    bool dns01_active = false;
    char cf_rec_id[64] = { 0 };
    char dns_txt[64] = { 0 };

    acme_http_resp_t resp;
    memset(&resp, 0, sizeof(resp));
    resp.buf = (char *)malloc(ACME_HTTP_MAX);
    resp.cap = ACME_HTTP_MAX;
    if (resp.buf == NULL) {
        set_acme_state("error", "OOM allocating ACME buffer");
        goto cleanup;
    }

    static const char *pers = "pylotos_acme_v2";
    if (mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy,
                              (const unsigned char *)pers, strlen(pers)) != 0 ||
        !load_or_create_account_key(&acct_pk, &drbg)) {
        set_acme_state("error", "Failed to initialize ACME account key");
        goto cleanup;
    }

    char jwk[256], thumb[64];
    if (!build_jwk_and_thumbprint(&acct_pk, jwk, sizeof(jwk), thumb, sizeof(thumb))) {
        set_acme_state("error", "Failed to compute JWK thumbprint");
        goto cleanup;
    }

    /* 1. Fetch ACME directory */
    const char *dir_url = cfg->staging ? ACME_DIR_STAGING : ACME_DIR_PROD;
    if (acme_http_request(dir_url, HTTP_METHOD_GET, NULL, NULL, NULL, NULL, &resp) != 200) {
        set_acme_state("error", "ACME directory fetch failed");
        goto cleanup;
    }
    char url_nonce[160] = { 0 }, url_acct[160] = { 0 }, url_order[160] = { 0 };
    if (!sys_web_json_get_str(resp.buf, "newNonce", url_nonce, sizeof(url_nonce)) ||
        !sys_web_json_get_str(resp.buf, "newAccount", url_acct, sizeof(url_acct)) ||
        !sys_web_json_get_str(resp.buf, "newOrder", url_order, sizeof(url_order))) {
        set_acme_state("error", "Invalid ACME directory JSON");
        goto cleanup;
    }

    /* 2. Acquire initial Replay-Nonce */
    char nonce[128] = { 0 };
    int st = acme_http_request(url_nonce, HTTP_METHOD_HEAD, NULL, NULL, NULL, NULL, &resp);
    if ((st != 200 && st != 204) || resp.nonce[0] == '\0') {
        set_acme_state("error", "Failed to obtain Replay-Nonce");
        goto cleanup;
    }
    strncpy(nonce, resp.nonce, sizeof(nonce) - 1u);

    /* 3. Register / lookup ACME account */
    char acct_payload[256];
    if (cfg->email[0] != '\0') {
        snprintf(acct_payload, sizeof(acct_payload),
                 "{\"termsOfServiceAgreed\":true,\"contact\":[\"mailto:%s\"]}", cfg->email);
    } else {
        snprintf(acct_payload, sizeof(acct_payload), "{\"termsOfServiceAgreed\":true}");
    }
    st = acme_jws_post(url_acct, acct_payload, NULL, jwk, nonce, sizeof(nonce),
                       &acct_pk, &drbg, &resp, NULL);
    if ((st != 200 && st != 201) || resp.location[0] == '\0') {
        set_acme_state("error", "ACME newAccount failed");
        goto cleanup;
    }
    char kid[256];
    strncpy(kid, resp.location, sizeof(kid) - 1u);
    kid[sizeof(kid) - 1u] = '\0';

    /* 4. Create certificate order */
    char order_payload[256];
    snprintf(order_payload, sizeof(order_payload),
             "{\"identifiers\":[{\"type\":\"dns\",\"value\":\"%s\"}]}", cfg->domain);
    st = acme_jws_post(url_order, order_payload, kid, NULL, nonce, sizeof(nonce),
                       &acct_pk, &drbg, &resp, NULL);
    if (st != 201) {
        set_acme_state("error", "ACME newOrder rejected");
        goto cleanup;
    }
    char order_url[256] = { 0 }, finalize_url[256] = { 0 }, authz_url[256] = { 0 };
    strncpy(order_url, resp.location, sizeof(order_url) - 1u);
    if (!sys_web_json_get_str(resp.buf, "finalize", finalize_url, sizeof(finalize_url)) ||
        !sys_web_json_get_first_array_str(resp.buf, "authorizations", authz_url, sizeof(authz_url))) {
        set_acme_state("error", "Missing finalize/authz URLs");
        goto cleanup;
    }

    /* 5. Fetch authorization & complete HTTP-01 or DNS-01 challenge */
    st = acme_jws_post(authz_url, "", kid, NULL, nonce, sizeof(nonce),
                       &acct_pk, &drbg, &resp, NULL);
    if (st != 200) {
        set_acme_state("error", "ACME authz fetch failed");
        goto cleanup;
    }
    char auth_status[32] = { 0 };
    (void)sys_web_json_get_str(resp.buf, "status", auth_status, sizeof(auth_status));
    if (strcmp(auth_status, "valid") != 0) {
        const char *want = (strcasecmp(cfg->challenge, "http-01") == 0) ? "http-01" : "dns-01";
        char chal_url[256] = { 0 }, chal_tok[128] = { 0 };
        if (!find_acme_challenge(resp.buf, want, chal_url, sizeof(chal_url),
                                 chal_tok, sizeof(chal_tok))) {
            set_acme_state("error", "Requested ACME challenge unavailable");
            goto cleanup;
        }
        char key_auth[256];
        snprintf(key_auth, sizeof(key_auth), "%s.%s", chal_tok, thumb);

        if (strcmp(want, "http-01") == 0) {
            sys_web_set_http01_challenge(chal_tok, key_auth);
            http01_active = true;
        } else {
            uint8_t ka_hash[32];
            (void)mbedtls_sha256((const unsigned char *)key_auth, strlen(key_auth), ka_hash, 0);
            (void)sys_web_b64url_encode(ka_hash, 32u, dns_txt, sizeof(dns_txt));
            if (!dns01_apply(cfg, dns_txt, false, cf_rec_id, sizeof(cf_rec_id), &resp)) {
                set_acme_state("error", "DNS-01 TXT update failed");
                goto cleanup;
            }
            dns01_active = true;
            /* Allow DNS propagation before Let's Encrypt queries TXT record */
            vTaskDelay(pdMS_TO_TICKS(15000));
        }

        st = acme_jws_post(chal_url, "{}", kid, NULL, nonce, sizeof(nonce),
                           &acct_pk, &drbg, &resp, NULL);
        if (st < 200 || st >= 300) {
            set_acme_state("error", "ACME challenge trigger failed");
            goto cleanup;
        }

        bool valid = false;
        for (int tries = 0; tries < 20 && !s_acme_stop_req; ++tries) {
            vTaskDelay(pdMS_TO_TICKS(3000));
            st = acme_jws_post(authz_url, "", kid, NULL, nonce, sizeof(nonce),
                               &acct_pk, &drbg, &resp, NULL);
            if (st == 200 &&
                sys_web_json_get_str(resp.buf, "status", auth_status, sizeof(auth_status))) {
                if (strcmp(auth_status, "valid") == 0) {
                    valid = true;
                    break;
                }
                if (strcmp(auth_status, "invalid") == 0) {
                    break;
                }
            }
        }
        if (!valid) {
            set_acme_state("error", "ACME authorization validation failed");
            goto cleanup;
        }
    }

    /* 6. Generate fresh domain ECDSA P-256 keypair + X.509 SAN CSR */
    if (mbedtls_pk_setup(&dom_pk, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) != 0 ||
        mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(dom_pk),
                            mbedtls_ctr_drbg_random, &drbg) != 0) {
        set_acme_state("error", "Domain key generation failed");
        goto cleanup;
    }
    char subj[160];
    snprintf(subj, sizeof(subj), "CN=%s", cfg->domain);
    mbedtls_x509write_csr_set_md_alg(&csr, MBEDTLS_MD_SHA256);
    mbedtls_x509write_csr_set_key(&csr, &dom_pk);
    (void)mbedtls_x509write_csr_set_subject_name(&csr, subj);
    uint8_t san_der[140];
    size_t san_len = sys_web_build_san_der(cfg->domain, san_der, sizeof(san_der));
    if (san_len > 0) {
#if MBEDTLS_VERSION_MAJOR >= 3
        (void)mbedtls_x509write_csr_set_extension(
            &csr, MBEDTLS_OID_SUBJECT_ALT_NAME, MBEDTLS_OID_SIZE(MBEDTLS_OID_SUBJECT_ALT_NAME),
            0, san_der, san_len);
#else
        (void)mbedtls_x509write_csr_set_extension(
            &csr, MBEDTLS_OID_SUBJECT_ALT_NAME, MBEDTLS_OID_SIZE(MBEDTLS_OID_SUBJECT_ALT_NAME),
            san_der, san_len);
#endif
    }

    uint8_t csr_der[1024];
    int csr_len = mbedtls_x509write_csr_der(&csr, csr_der, sizeof(csr_der),
                                            mbedtls_ctr_drbg_random, &drbg);
    if (csr_len <= 0) {
        set_acme_state("error", "CSR encoding failed");
        goto cleanup;
    }
    char csr_b64[1400];
    if (sys_web_b64url_encode(csr_der + sizeof(csr_der) - (size_t)csr_len, (size_t)csr_len,
                              csr_b64, sizeof(csr_b64)) == 0) {
        set_acme_state("error", "CSR base64url failed");
        goto cleanup;
    }

    /* 7. Finalize order and poll for issued certificate URL */
    char fin_payload[1500];
    snprintf(fin_payload, sizeof(fin_payload), "{\"csr\":\"%s\"}", csr_b64);
    st = acme_jws_post(finalize_url, fin_payload, kid, NULL, nonce, sizeof(nonce),
                       &acct_pk, &drbg, &resp, NULL);
    if (st < 200 || st >= 300) {
        set_acme_state("error", "ACME finalize rejected");
        goto cleanup;
    }
    char cert_url[256] = { 0 };
    if (!sys_web_json_get_str(resp.buf, "certificate", cert_url, sizeof(cert_url))) {
        for (int tries = 0; tries < 15 && !s_acme_stop_req; ++tries) {
            vTaskDelay(pdMS_TO_TICKS(2000));
            if (order_url[0] == '\0') break;
            st = acme_jws_post(order_url, "", kid, NULL, nonce, sizeof(nonce),
                               &acct_pk, &drbg, &resp, NULL);
            if (st == 200 &&
                sys_web_json_get_str(resp.buf, "certificate", cert_url, sizeof(cert_url))) {
                break;
            }
        }
    }
    if (cert_url[0] == '\0') {
        set_acme_state("error", "No certificate URL in finalized order");
        goto cleanup;
    }

    /* 8. Download full PEM certificate chain & hot-reload HTTPS server */
    st = acme_jws_post(cert_url, "", kid, NULL, nonce, sizeof(nonce),
                       &acct_pk, &drbg, &resp, "application/pem-certificate-chain");
    if (st != 200 || resp.len < 64) {
        set_acme_state("error", "Certificate PEM download failed");
        goto cleanup;
    }

    char dom_key_pem[PYLOT_KEY_PEM_MAX];
    memset(dom_key_pem, 0, sizeof(dom_key_pem));
    if (mbedtls_pk_write_key_pem(&dom_pk, (unsigned char *)dom_key_pem, sizeof(dom_key_pem)) != 0) {
        set_acme_state("error", "Domain key PEM export failed");
        goto cleanup;
    }

    if (sys_web_install_cert_pem(resp.buf, resp.len, dom_key_pem, strlen(dom_key_pem),
                                 false, true) != ESP_OK) {
        set_acme_state("error", "Failed to install renewed PEM certificate");
        goto cleanup;
    }

    ESP_LOGW(TAG, "Let's Encrypt certificate issued & hot-reloaded for %s", cfg->domain);
    set_acme_state("valid", "");
    ok = true;

cleanup:
    if (http01_active) {
        sys_web_clear_http01_challenge();
    }
    if (dns01_active && resp.buf != NULL) {
        (void)dns01_apply(cfg, dns_txt, true, cf_rec_id, sizeof(cf_rec_id), &resp);
    }
    free(resp.buf);
    mbedtls_x509write_csr_free(&csr);
    mbedtls_pk_free(&dom_pk);
    mbedtls_pk_free(&acct_pk);
    mbedtls_ctr_drbg_free(&drbg);
    mbedtls_entropy_free(&entropy);
    return ok;
}

static void acme_worker_task(void *arg) {
    (void)arg;
    uint32_t backoff_ms = 60000u;

    while (!s_acme_stop_req) {
        sys_acme_cfg_t local_cfg;
        ensure_acme_lock();
        xSemaphoreTake(s_acme_lock, portMAX_DELAY);
        local_cfg = s_acme_cfg;
        s_acme_st.running = true;
        xSemaphoreGive(s_acme_lock);

        if (!local_cfg.enabled || local_cfg.domain[0] == '\0') {
            set_acme_state("idle", NULL);
            (void)ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(5000));
            continue;
        }

        /* Ensure NTP UTC clock is synchronized before validating X.509 expiry */
        time_t now = time(NULL);
        if (now < 1700000000) {
            set_acme_state("waiting_ntp", "Waiting for NTP UTC time sync");
            (void)ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(10000));
            continue;
        }

        int32_t days_left = -1;
        bool is_ss = true;
        char subj[128] = { 0 };
        bool has_crt = sys_web_inspect_active_cert(&days_left, NULL, subj, sizeof(subj), &is_ss);
        bool domain_ok = (has_crt && strstr(subj, local_cfg.domain) != NULL);
        bool need_renew = s_acme_force_req || !has_crt || is_ss || !domain_ok ||
                          (days_left < ACME_RENEW_DAYS);

        xSemaphoreTake(s_acme_lock, portMAX_DELAY);
        s_acme_st.days_left = days_left;
        xSemaphoreGive(s_acme_lock);

        if (need_renew) {
            s_acme_force_req = false;
            xSemaphoreTake(s_acme_lock, portMAX_DELAY);
            s_acme_st.last_attempt_epoch = (int64_t)now;
            xSemaphoreGive(s_acme_lock);

            if (run_acme_issuance(&local_cfg)) {
                backoff_ms = 60000u;
                (void)sys_web_inspect_active_cert(&days_left, NULL, NULL, 0, NULL);
                xSemaphoreTake(s_acme_lock, portMAX_DELAY);
                s_acme_st.days_left = days_left;
                xSemaphoreGive(s_acme_lock);
                (void)ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(ACME_CHECK_MS));
            } else {
                (void)ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(backoff_ms));
                if (backoff_ms < 3600000u) {
                    backoff_ms = (backoff_ms * 3u > 3600000u) ? 3600000u : (backoff_ms * 3u);
                }
            }
        } else {
            set_acme_state("valid", "");
            (void)ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(ACME_CHECK_MS));
        }
    }

    ensure_acme_lock();
    xSemaphoreTake(s_acme_lock, portMAX_DELAY);
    s_acme_st.running = false;
    s_acme_task = NULL;
    xSemaphoreGive(s_acme_lock);
    vTaskDelete(NULL);
}

esp_err_t sys_acme_configure(const sys_acme_cfg_t *cfg) {
    if (cfg == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    ensure_acme_lock();
    xSemaphoreTake(s_acme_lock, portMAX_DELAY);
    s_acme_cfg = *cfg;
    s_acme_st.enabled = cfg->enabled;
    s_acme_st.staging = cfg->staging;
    strncpy(s_acme_st.domain, cfg->domain, sizeof(s_acme_st.domain) - 1u);
    strncpy(s_acme_st.challenge, cfg->challenge, sizeof(s_acme_st.challenge) - 1u);
    strncpy(s_acme_st.dns_provider, cfg->dns_provider, sizeof(s_acme_st.dns_provider) - 1u);

    if (cfg->enabled && s_acme_task == NULL) {
        s_acme_stop_req = false;
        BaseType_t ok = xTaskCreatePinnedToCore(
            acme_worker_task, "pylotos_acme", 10240, NULL, 3, &s_acme_task, PYLOT_NET_CORE_ID);
        if (ok != pdPASS) {
            s_acme_task = NULL;
            xSemaphoreGive(s_acme_lock);
            return ESP_ERR_NO_MEM;
        }
    } else if (s_acme_task != NULL) {
        xTaskNotifyGive(s_acme_task);
    }
    xSemaphoreGive(s_acme_lock);
    return ESP_OK;
}

esp_err_t sys_acme_trigger_renew(void) {
    ensure_acme_lock();
    xSemaphoreTake(s_acme_lock, portMAX_DELAY);
    s_acme_force_req = true;
    if (s_acme_task != NULL) {
        xTaskNotifyGive(s_acme_task);
    }
    xSemaphoreGive(s_acme_lock);
    return ESP_OK;
}

void sys_acme_stop(void) {
    s_acme_stop_req = true;
    ensure_acme_lock();
    xSemaphoreTake(s_acme_lock, portMAX_DELAY);
    if (s_acme_task != NULL) {
        xTaskNotifyGive(s_acme_task);
    }
    xSemaphoreGive(s_acme_lock);
}

void sys_acme_get_status(sys_acme_status_t *out) {
    if (out == NULL) {
        return;
    }
    ensure_acme_lock();
    xSemaphoreTake(s_acme_lock, portMAX_DELAY);
    *out = s_acme_st;
    xSemaphoreGive(s_acme_lock);
}
