/**
 * @file pylot_ota_nvs.h
 * @brief Shared NVS contract, state machine enums, and header validators for
 *        PylotOS Unified Asymmetric Recovery-OTA (`asym-v1`).
 *
 * Included by:
 * - `cmodules/sys_ota/mod_sys_ota.c` (main PylotOS MicroPython firmware in `ota_0`)
 * - `cmodules/sys_web/web_server.c`  (Core 0 Admin HTTP/HTTPS staging endpoint)
 * - `recovery/main/recovery_main.c`  (ultra-minimal pure-C Recovery in `ota_1`)
 *
 * All helper functions in this header are dependency-free C11 `static inline`
 * utilities so they can also be unit-tested directly on the host with `gcc`.
 */

#pragma once

#include <ctype.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* Shared NVS namespaces and keys */
#define PYLOT_OTA_NVS_NS           "pylot_ota"
#define PYLOT_CFG_NVS_NS           "pylotos"
#define PYLOT_CFG_NVS_KEY          "cfg"
#define PYLOT_OTA_SCHEMA           "asym-v1"
#define PYLOT_OTA_PUSH_PORT_DEF    8266u
#define PYLOT_OTA_MAX_RETRIES      5u
#define PYLOT_OTA_SAFE_BOOT_LIMIT  3u
#define PYLOT_OTA_PUSH_TIMEOUT_SEC 90u

/* NVS keys within `PYLOT_OTA_NVS_NS` (all <= 15 chars per ESP-IDF NVS limit) */
#define PYLOT_NVS_KEY_STATE      "ota_state"
#define PYLOT_NVS_KEY_RETRY      "retry_cnt"
#define PYLOT_NVS_KEY_BOOT_FAILS "boot_fails"
#define PYLOT_NVS_KEY_LAST_ERR   "last_err"
#define PYLOT_NVS_KEY_TARGET_URL "target_url"
#define PYLOT_NVS_KEY_TARGET_SHA "target_sha"
#define PYLOT_NVS_KEY_TARGET_SIG "target_sig"
#define PYLOT_NVS_KEY_TARGET_SZ  "target_size"
#define PYLOT_NVS_KEY_PUSH_TOK   "push_token"
#define PYLOT_NVS_KEY_PUSH_PORT  "push_port"
#define PYLOT_NVS_KEY_LKG_URL    "lkg_url"
#define PYLOT_NVS_KEY_LKG_SHA    "lkg_sha"
#define PYLOT_NVS_KEY_WIFI_SSID  "wifi_ssid"
#define PYLOT_NVS_KEY_WIFI_PASS  "wifi_pass"
#define PYLOT_NVS_KEY_WIFI2_SSID "wifi2_ssid"
#define PYLOT_NVS_KEY_WIFI2_PASS "wifi2_pass"
#define PYLOT_NVS_KEY_HOSTNAME   "hostname"
#define PYLOT_NVS_KEY_IP_MODE    "ip_mode"
#define PYLOT_NVS_KEY_IP_ADDR    "ip_addr"
#define PYLOT_NVS_KEY_IP_MASK    "ip_mask"
#define PYLOT_NVS_KEY_IP_GW       "ip_gw"
#define PYLOT_NVS_KEY_IP_DNS1     "ip_dns1"
#define PYLOT_NVS_KEY_OTA_CHANNEL "ota_channel"
#define PYLOT_NVS_KEY_OTA_BRANCH  "ota_branch"
#define PYLOT_NVS_KEY_APP_BRANCH  "app_branch"
#define PYLOT_OTA_BRANCH_MAX      64u

/* ESP-IDF application image header invariants */
#define PYLOT_ESP_IMAGE_MAGIC    0xE9u
#define PYLOT_ESP_APP_DESC_MAGIC 0xABCD5432u
#define PYLOT_HDR_CHECK_LEN      36u
#define PYLOT_SHA256_HEX_LEN     64u
#define PYLOT_SIG_HEX_LEN        128u
#define PYLOT_SIG_DOMAIN_PREFIX  "pylotos-ota-v1:"
#define PYLOT_PUSH_TOKEN_MAX     64u

/**
 * @brief Unified two-stage Asymmetric Recovery-OTA state machine values.
 */
typedef enum {
    PYLOT_OTA_IDLE = 0,           /**< Normal operation on `ota_0`. */
    PYLOT_OTA_PULL_PENDING = 1,   /**< Recovery (`ota_1`) pulls `target_url` into `ota_0`. */
    PYLOT_OTA_PUSH_PENDING = 2,   /**< Recovery (`ota_1`) accepts token-auth TCP push on `:8266`. */
    PYLOT_OTA_VERIFYING = 3,      /**< Fresh `ota_0` booted; awaiting health-gated confirm. */
    PYLOT_OTA_FALLBACK_LKG = 4,   /**< New `ota_0` failed; Recovery restores `lkg_url` into `ota_0`. */
    PYLOT_OTA_RECOVERY_FATAL = 5, /**< Persistent network/LKG failure; 60s deep-sleep retry loop. */
} pylot_ota_state_t;

/**
 * @brief Return a stable lowercase string name for a `pylot_ota_state_t` value.
 */
static inline const char *pylot_ota_state_name(uint8_t state) {
    switch ((pylot_ota_state_t)state) {
        case PYLOT_OTA_IDLE:
            return "idle";
        case PYLOT_OTA_PULL_PENDING:
            return "pull_pending";
        case PYLOT_OTA_PUSH_PENDING:
            return "push_pending";
        case PYLOT_OTA_VERIFYING:
            return "verifying";
        case PYLOT_OTA_FALLBACK_LKG:
            return "fallback_lkg";
        case PYLOT_OTA_RECOVERY_FATAL:
            return "recovery_fatal";
        default:
            return "unknown";
    }
}

/**
 * @brief Validate and lowercase a fixed-length hexadecimal string.
 */
static inline bool pylot_ota_normalize_hex_n(const char *src, char *dst, size_t expected_len) {
    if (src == NULL || dst == NULL) {
        return false;
    }
    if (strlen(src) != expected_len) {
        return false;
    }
    for (size_t i = 0; i < expected_len; ++i) {
        unsigned char ch = (unsigned char)src[i];
        if (!isxdigit(ch)) {
            return false;
        }
        dst[i] = (char)tolower(ch);
    }
    dst[expected_len] = '\0';
    return true;
}

/**
 * @brief Validate and lowercase a 64-character hexadecimal SHA-256 string.
 */
static inline bool pylot_ota_normalize_sha256_hex(const char *src,
                                                  char dst[PYLOT_SHA256_HEX_LEN + 1]) {
    return pylot_ota_normalize_hex_n(src, dst, PYLOT_SHA256_HEX_LEN);
}

/**
 * @brief Validate and lowercase a 128-character ECDSA-P256 raw `r||s` hex signature.
 */
static inline bool pylot_ota_normalize_sig_hex(const char *src,
                                               char dst[PYLOT_SIG_HEX_LEN + 1]) {
    return pylot_ota_normalize_hex_n(src, dst, PYLOT_SIG_HEX_LEN);
}

/**
 * @brief Encode a 128-character ECDSA-P256 `r||s` hex signature to ASN.1 DER for `mbedtls_pk_verify`.
 */
static inline bool pylot_ota_rs_hex_to_der(const char *sig_hex, uint8_t der_out[72],
                                           size_t *der_len) {
    char norm[PYLOT_SIG_HEX_LEN + 1];
    if (der_out == NULL || der_len == NULL || !pylot_ota_normalize_sig_hex(sig_hex, norm)) {
        return false;
    }
    uint8_t rs[64];
    for (size_t i = 0; i < 64; ++i) {
        unsigned int hi = (unsigned int)(norm[i * 2] <= '9' ? norm[i * 2] - '0'
                                                            : norm[i * 2] - 'a' + 10);
        unsigned int lo = (unsigned int)(norm[i * 2 + 1] <= '9' ? norm[i * 2 + 1] - '0'
                                                                : norm[i * 2 + 1] - 'a' + 10);
        rs[i] = (uint8_t)((hi << 4) | lo);
    }
    size_t pos = 2;
    for (int part = 0; part < 2; ++part) {
        const uint8_t *p = &rs[part * 32];
        size_t off = 0;
        while (off < 31 && p[off] == 0) {
            ++off;
        }
        size_t plen = 32 - off;
        bool pad = (p[off] & 0x80u) != 0;
        der_out[pos++] = 0x02u;
        der_out[pos++] = (uint8_t)(plen + (pad ? 1u : 0u));
        if (pad) {
            der_out[pos++] = 0x00u;
        }
        memcpy(&der_out[pos], &p[off], plen);
        pos += plen;
    }
    der_out[0] = 0x30u;
    der_out[1] = (uint8_t)(pos - 2u);
    *der_len = pos;
    return true;
}

/**
 * @brief Convert a 32-byte raw SHA-256 digest to a 64-character lowercase hex string.
 */
static inline void pylot_ota_digest_to_hex(const uint8_t digest[32],
                                           char out[PYLOT_SHA256_HEX_LEN + 1]) {
    static const char hex_chars[] = "0123456789abcdef";
    for (size_t i = 0; i < 32; ++i) {
        out[i * 2] = hex_chars[(digest[i] >> 4) & 0x0Fu];
        out[i * 2 + 1] = hex_chars[digest[i] & 0x0Fu];
    }
    out[PYLOT_SHA256_HEX_LEN] = '\0';
}

/**
 * @brief Constant-time byte comparison for tokens and SHA-256 hex digests.
 */
static inline bool pylot_ota_const_time_eq(const char *a, const char *b) {
    if (a == NULL || b == NULL) {
        return false;
    }
    size_t la = strlen(a);
    size_t lb = strlen(b);
    if (la == 0 || la != lb) {
        return false;
    }
    uint8_t diff = 0;
    for (size_t i = 0; i < la; ++i) {
        diff |= (uint8_t)a[i] ^ (uint8_t)b[i];
    }
    return diff == 0;
}

/**
 * @brief Verify the first 36 bytes of an ESP-IDF OTA application image (`*-ota.bin`).
 *
 * Rejects merged `*-full.bin` bootloader images before `esp_ota_begin()` erases `ota_0`.
 *
 * @param buf Pointer to at least `PYLOT_HDR_CHECK_LEN` (36) bytes.
 * @param len Number of valid bytes available in `buf`.
 * @return true when both image magic (`0xE9`) and `esp_app_desc_t` magic (`0xABCD5432`) match.
 */
static inline bool pylot_ota_validate_app_header(const uint8_t *buf, size_t len) {
    if (buf == NULL || len < PYLOT_HDR_CHECK_LEN) {
        return false;
    }
    if (buf[0] != PYLOT_ESP_IMAGE_MAGIC) {
        return false;
    }
    uint32_t app_magic = (uint32_t)buf[32] | ((uint32_t)buf[33] << 8) |
                         ((uint32_t)buf[34] << 16) | ((uint32_t)buf[35] << 24);
    return app_magic == PYLOT_ESP_APP_DESC_MAGIC;
}

/**
 * @brief Minimal zero-allocation extractor for flat JSON string properties.
 *
 * Used by `recovery_main.c` as a fallback to read Wi-Fi / static IP credentials directly
 * from the Web Flasher's `"pylotos":"cfg"` JSON blob if `ota_0` crashed before mirroring
 * credentials into `"pylot_ota"`.
 *
 * @param json    NUL-terminated JSON object string.
 * @param key     Property name to look up (ASCII).
 * @param out     Destination buffer (always NUL-terminated when `out_cap > 0`).
 * @param out_cap Capacity of `out` in bytes.
 * @return true if `key` was found with a string value (possibly empty), false otherwise.
 */
static inline bool pylot_ota_json_extract_str(const char *json, const char *key, char *out,
                                              size_t out_cap) {
    if (json == NULL || key == NULL || out == NULL || out_cap == 0) {
        return false;
    }
    out[0] = '\0';
    size_t klen = strlen(key);
    if (klen == 0) {
        return false;
    }

    const char *p = json;
    while (*p != '\0') {
        if (*p != '"') {
            ++p;
            continue;
        }
        const char *kstart = p + 1;
        const char *q = kstart;
        while (*q != '\0' && *q != '"') {
            if (*q == '\\' && q[1] != '\0') {
                q += 2;
                continue;
            }
            ++q;
        }
        if (*q != '"') {
            return false;
        }
        bool key_match = ((size_t)(q - kstart) == klen) && (memcmp(kstart, key, klen) == 0);
        p = q + 1;
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
            ++p;
        }
        if (*p != ':') {
            continue;
        }
        ++p;
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
            ++p;
        }
        if (!key_match) {
            /* Skip string value safely so values containing `"key":` cannot spoof keys. */
            if (*p == '"') {
                ++p;
                while (*p != '\0' && *p != '"') {
                    if (*p == '\\' && p[1] != '\0') {
                        p += 2;
                        continue;
                    }
                    ++p;
                }
                if (*p == '"') {
                    ++p;
                }
            }
            continue;
        }
        if (*p != '"') {
            return false;
        }
        ++p;
        size_t oidx = 0;
        while (*p != '\0' && *p != '"') {
            char ch = *p++;
            if (ch == '\\' && *p != '\0') {
                char esc = *p++;
                switch (esc) {
                    case '"':
                    case '\\':
                    case '/':
                        ch = esc;
                        break;
                    case 'n':
                        ch = '\n';
                        break;
                    case 'r':
                        ch = '\r';
                        break;
                    case 't':
                        ch = '\t';
                        break;
                    default:
                        ch = esc;
                        break;
                }
            }
            if (oidx + 1 < out_cap) {
                out[oidx++] = ch;
            }
        }
        if (*p != '"') {
            out[0] = '\0';
            return false;
        }
        out[oidx] = '\0';
        return true;
    }
    return false;
}

/**
 * @brief Extract an unsigned 32-bit integer property from flat JSON (`"size": 12345`).
 *
 * @param json NUL-terminated JSON object string.
 * @param key  Property name to look up (ASCII).
 * @param out  Destination uint32_t pointer.
 * @return true if `key` was found with a valid decimal integer value.
 */
static inline bool pylot_ota_json_extract_u32(const char *json, const char *key, uint32_t *out) {
    if (json == NULL || key == NULL || out == NULL) {
        return false;
    }
    size_t klen = strlen(key);
    if (klen == 0) {
        return false;
    }
    const char *p = json;
    while (*p != '\0') {
        if (*p != '"') {
            ++p;
            continue;
        }
        const char *kstart = p + 1;
        const char *q = kstart;
        while (*q != '\0' && *q != '"') {
            if (*q == '\\' && q[1] != '\0') {
                q += 2;
                continue;
            }
            ++q;
        }
        if (*q != '"') {
            return false;
        }
        bool match = ((size_t)(q - kstart) == klen) && (memcmp(kstart, key, klen) == 0);
        p = q + 1;
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
            ++p;
        }
        if (*p != ':') {
            continue;
        }
        ++p;
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
            ++p;
        }
        if (!match) {
            if (*p == '"') {
                ++p;
                while (*p != '\0' && *p != '"') {
                    if (*p == '\\' && p[1] != '\0') {
                        p += 2;
                        continue;
                    }
                    ++p;
                }
                if (*p == '"') {
                    ++p;
                }
            }
            continue;
        }
        if (!isdigit((unsigned char)*p)) {
            return false;
        }
        uint64_t val = 0;
        while (isdigit((unsigned char)*p)) {
            val = val * 10ULL + (uint64_t)(*p - '0');
            if (val > 0xFFFFFFFFULL) {
                return false;
            }
            ++p;
        }
        *out = (uint32_t)val;
        return true;
    }
    return false;
}

/**
 * @brief Extract the effective LAN OTA / Rescue authentication key from `"pylotos":"cfg"` JSON.
 *
 * Matches `Config.effective_admin_pass()` in Python: prefers `"ota_key"` when non-empty,
 * falling back to `"admin_pass"`.
 */
static inline bool pylot_ota_extract_auth_key(const char *cfg_json, char *out, size_t out_cap) {
    if (out == NULL || out_cap == 0) {
        return false;
    }
    out[0] = '\0';
    if (cfg_json == NULL) {
        return false;
    }
    if (pylot_ota_json_extract_str(cfg_json, "ota_key", out, out_cap) && out[0] != '\0') {
        return true;
    }
    out[0] = '\0';
    if (pylot_ota_json_extract_str(cfg_json, "admin_pass", out, out_cap) && out[0] != '\0') {
        return true;
    }
    out[0] = '\0';
    return false;
}

/**
 * @brief Format `"<nonce>:<key>:<subject>"` into `out` for SHA-256 challenge-response auth.
 */
static inline bool pylot_ota_build_auth_preimage(const char *nonce, const char *key,
                                                 const char *subject, char *out, size_t out_cap) {
    if (nonce == NULL || key == NULL || subject == NULL || out == NULL || out_cap == 0) {
        return false;
    }
    size_t ln = strlen(nonce);
    size_t lk = strlen(key);
    size_t ls = strlen(subject);
    if (ln == 0 || lk == 0 || ln + 1u + lk + 1u + ls + 1u > out_cap) {
        out[0] = '\0';
        return false;
    }
    memcpy(out, nonce, ln);
    out[ln] = ':';
    memcpy(out + ln + 1u, key, lk);
    out[ln + 1u + lk] = ':';
    memcpy(out + ln + 1u + lk + 1u, subject, ls);
    out[ln + 1u + lk + 1u + ls] = '\0';
    return true;
}

/**
 * @brief Parse a strict dotted-quad IPv4 address string (`"192.168.1.50"`) into 4 octets.
 */
static inline bool pylot_ota_parse_ipv4(const char *str, uint8_t out[4]) {
    if (str == NULL || out == NULL || str[0] == '\0') {
        return false;
    }
    const char *p = str;
    for (int part = 0; part < 4; ++part) {
        if (!isdigit((unsigned char)*p)) {
            return false;
        }
        unsigned int val = 0;
        int digits = 0;
        while (isdigit((unsigned char)*p)) {
            val = val * 10u + (unsigned int)(*p - '0');
            if (val > 255u || ++digits > 3) {
                return false;
            }
            ++p;
        }
        out[part] = (uint8_t)val;
        if (part < 3) {
            if (*p != '.') {
                return false;
            }
            ++p;
        }
    }
    return *p == '\0';
}

/**
 * @brief Shared 10-field Wi-Fi / static IPv4 configuration mirrored between
 *        `"pylotos":"cfg"` JSON and `"pylot_ota"` NVS keys.
 */
typedef struct {
    char wifi_ssid[33];
    char wifi_pass[65];
    char wifi2_ssid[33];
    char wifi2_pass[65];
    char hostname[33];
    char ip_mode[16];
    char ip_addr[20];
    char ip_mask[20];
    char ip_gw[20];
    char ip_dns1[20];
} pylot_ota_wifi_cfg_t;

typedef struct {
    const char *key;
    uint16_t offset;
    uint16_t size;
} pylot_ota_wifi_field_t;

/**
 * @brief Return the descriptor table mapping the 10 Wi-Fi/IP keys to `pylot_ota_wifi_cfg_t`.
 *
 * Kept inside a `static inline` function (never file-scope `static const`) so strict
 * `-Wall -Wextra -Werror -pedantic` host C11 builds never warn when unused.
 */
static inline const pylot_ota_wifi_field_t *pylot_ota_wifi_fields(size_t *out_count) {
    static const pylot_ota_wifi_field_t k_fields[] = {
        { PYLOT_NVS_KEY_WIFI_SSID,  (uint16_t)offsetof(pylot_ota_wifi_cfg_t, wifi_ssid),  sizeof(((pylot_ota_wifi_cfg_t *)0)->wifi_ssid) },
        { PYLOT_NVS_KEY_WIFI_PASS,  (uint16_t)offsetof(pylot_ota_wifi_cfg_t, wifi_pass),  sizeof(((pylot_ota_wifi_cfg_t *)0)->wifi_pass) },
        { PYLOT_NVS_KEY_WIFI2_SSID, (uint16_t)offsetof(pylot_ota_wifi_cfg_t, wifi2_ssid), sizeof(((pylot_ota_wifi_cfg_t *)0)->wifi2_ssid) },
        { PYLOT_NVS_KEY_WIFI2_PASS, (uint16_t)offsetof(pylot_ota_wifi_cfg_t, wifi2_pass), sizeof(((pylot_ota_wifi_cfg_t *)0)->wifi2_pass) },
        { PYLOT_NVS_KEY_HOSTNAME,   (uint16_t)offsetof(pylot_ota_wifi_cfg_t, hostname),   sizeof(((pylot_ota_wifi_cfg_t *)0)->hostname) },
        { PYLOT_NVS_KEY_IP_MODE,    (uint16_t)offsetof(pylot_ota_wifi_cfg_t, ip_mode),    sizeof(((pylot_ota_wifi_cfg_t *)0)->ip_mode) },
        { PYLOT_NVS_KEY_IP_ADDR,    (uint16_t)offsetof(pylot_ota_wifi_cfg_t, ip_addr),    sizeof(((pylot_ota_wifi_cfg_t *)0)->ip_addr) },
        { PYLOT_NVS_KEY_IP_MASK,    (uint16_t)offsetof(pylot_ota_wifi_cfg_t, ip_mask),    sizeof(((pylot_ota_wifi_cfg_t *)0)->ip_mask) },
        { PYLOT_NVS_KEY_IP_GW,      (uint16_t)offsetof(pylot_ota_wifi_cfg_t, ip_gw),      sizeof(((pylot_ota_wifi_cfg_t *)0)->ip_gw) },
        { PYLOT_NVS_KEY_IP_DNS1,    (uint16_t)offsetof(pylot_ota_wifi_cfg_t, ip_dns1),    sizeof(((pylot_ota_wifi_cfg_t *)0)->ip_dns1) },
    };
    if (out_count != NULL) {
        *out_count = sizeof(k_fields) / sizeof(k_fields[0]);
    }
    return k_fields;
}

/**
 * @brief Populate a `pylot_ota_wifi_cfg_t` struct from a flat `"pylotos":"cfg"` JSON blob.
 */
static inline void pylot_ota_wifi_cfg_from_json(const char *json, pylot_ota_wifi_cfg_t *cfg) {
    if (json == NULL || cfg == NULL) {
        return;
    }
    size_t n = 0;
    const pylot_ota_wifi_field_t *f = pylot_ota_wifi_fields(&n);
    for (size_t i = 0; i < n; ++i) {
        (void)pylot_ota_json_extract_str(json, f[i].key, (char *)cfg + f[i].offset, f[i].size);
    }
}

#if defined(ESP_PLATFORM) || defined(CONFIG_IDF_TARGET)
#include <stdlib.h>

#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "mbedtls/sha256.h"
#include "nvs.h"

#ifdef PYLOTOS_OTA_PUBKEY_PEM
#include "mbedtls/md.h"
#include "mbedtls/pk.h"
#endif

/**
 * @brief Safely read a NUL-terminated string from NVS, clearing `dst` on error/missing key.
 */
static inline void pylot_ota_nvs_get_str_safe(nvs_handle_t h, const char *key, char *dst,
                                              size_t cap) {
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
 * @brief Load all 10 mirrored Wi-Fi/IP keys from an open `pylot_ota` NVS handle.
 */
static inline void pylot_ota_wifi_cfg_load_nvs(nvs_handle_t h, pylot_ota_wifi_cfg_t *cfg) {
    if (cfg == NULL) {
        return;
    }
    size_t n = 0;
    const pylot_ota_wifi_field_t *f = pylot_ota_wifi_fields(&n);
    for (size_t i = 0; i < n; ++i) {
        pylot_ota_nvs_get_str_safe(h, f[i].key, (char *)cfg + f[i].offset, f[i].size);
    }
}

/**
 * @brief Save all 10 Wi-Fi/IP keys into an open `pylot_ota` NVS handle.
 */
static inline void pylot_ota_wifi_cfg_save_nvs(nvs_handle_t h, const pylot_ota_wifi_cfg_t *cfg) {
    if (cfg == NULL) {
        return;
    }
    size_t n = 0;
    const pylot_ota_wifi_field_t *f = pylot_ota_wifi_fields(&n);
    for (size_t i = 0; i < n; ++i) {
        (void)nvs_set_str(h, f[i].key, (const char *)cfg + f[i].offset);
    }
}

/**
 * @brief Read `"pylotos":"cfg"` JSON from NVS and extract the 10 Wi-Fi/IP fields.
 */
static inline bool pylot_ota_wifi_cfg_load_cfg_json_nvs(pylot_ota_wifi_cfg_t *cfg) {
    if (cfg == NULL) {
        return false;
    }
    bool loaded = false;
    nvs_handle_t cfg_h = 0;
    if (nvs_open(PYLOT_CFG_NVS_NS, NVS_READONLY, &cfg_h) == ESP_OK) {
        size_t jlen = 0;
        if (nvs_get_str(cfg_h, PYLOT_CFG_NVS_KEY, NULL, &jlen) == ESP_OK && jlen > 2 &&
            jlen <= 4096) {
            char *jbuf = (char *)malloc(jlen);
            if (jbuf != NULL && nvs_get_str(cfg_h, PYLOT_CFG_NVS_KEY, jbuf, &jlen) == ESP_OK) {
                pylot_ota_wifi_cfg_from_json(jbuf, cfg);
                loaded = true;
            }
            free(jbuf);
        }
        nvs_close(cfg_h);
    }
    return loaded;
}

#ifdef PYLOTOS_OTA_PUBKEY_PEM
/**
 * @brief Verify a 128-char IEEE P1363 `r||s` ECDSA-P256 hex signature over
 *        `PYLOT_SIG_DOMAIN_PREFIX + sha_hex` against `pubkey_pem`.
 */
static inline bool pylot_ota_verify_ecdsa_sig(const char sha_hex[PYLOT_SHA256_HEX_LEN + 1],
                                              const char *sig_hex, const char *pubkey_pem) {
    uint8_t der[72];
    size_t der_len = 0;
    if (sha_hex == NULL || sig_hex == NULL || pubkey_pem == NULL ||
        !pylot_ota_rs_hex_to_der(sig_hex, der, &der_len)) {
        return false;
    }
    char msg[sizeof(PYLOT_SIG_DOMAIN_PREFIX) + PYLOT_SHA256_HEX_LEN];
    memcpy(msg, PYLOT_SIG_DOMAIN_PREFIX, sizeof(PYLOT_SIG_DOMAIN_PREFIX) - 1u);
    memcpy(msg + sizeof(PYLOT_SIG_DOMAIN_PREFIX) - 1u, sha_hex, PYLOT_SHA256_HEX_LEN);

    uint8_t msg_hash[32];
    mbedtls_sha256((const unsigned char *)msg,
                   (sizeof(PYLOT_SIG_DOMAIN_PREFIX) - 1u) + PYLOT_SHA256_HEX_LEN, msg_hash, 0);

    mbedtls_pk_context pk;
    mbedtls_pk_init(&pk);
    int rc = mbedtls_pk_parse_public_key(&pk, (const unsigned char *)pubkey_pem,
                                         strlen(pubkey_pem) + 1u);
    if (rc == 0) {
        rc = mbedtls_pk_verify(&pk, MBEDTLS_MD_SHA256, msg_hash, sizeof(msg_hash), der, der_len);
    }
    mbedtls_pk_free(&pk);
    return rc == 0;
}
#endif /* PYLOTOS_OTA_PUBKEY_PEM */

/**
 * @brief Unified pre-erase 36-byte header validator + streaming SHA-256 + `esp_ota_write` engine.
 *
 * Shared across `mod_sys_ota.c` (`update_recovery`, `flash_recovery_*`) and
 * `recovery_main.c` (`run_pull_ota`, `run_push_receiver`).
 */
typedef struct {
    const esp_partition_t *part;
    esp_ota_handle_t handle;
    mbedtls_sha256_context sha;
    size_t max_size;
    size_t written;
    uint8_t hdr[PYLOT_HDR_CHECK_LEN];
    size_t hdr_len;
    bool began;
    bool sha_active;
} pylot_ota_stream_t;

static inline void pylot_ota_stream_init(pylot_ota_stream_t *s, const esp_partition_t *part,
                                         size_t max_size) {
    memset(s, 0, sizeof(*s));
    s->part = part;
    size_t part_sz = (part != NULL) ? (size_t)part->size : 0u;
    s->max_size = (max_size > 0u && max_size < part_sz) ? max_size : part_sz;
    mbedtls_sha256_init(&s->sha);
    mbedtls_sha256_starts(&s->sha, 0);
    s->sha_active = true;
}

static inline void pylot_ota_stream_free_sha(pylot_ota_stream_t *s) {
    if (s != NULL && s->sha_active) {
        mbedtls_sha256_free(&s->sha);
        s->sha_active = false;
    }
}

static inline esp_err_t pylot_ota_stream_write(pylot_ota_stream_t *s, const uint8_t *data,
                                               size_t len) {
    if (s == NULL || s->part == NULL || (data == NULL && len > 0u)) {
        return ESP_ERR_INVALID_ARG;
    }
    if (len == 0u) {
        return ESP_OK;
    }
    if (s->hdr_len < PYLOT_HDR_CHECK_LEN) {
        size_t take = PYLOT_HDR_CHECK_LEN - s->hdr_len;
        if (take > len) {
            take = len;
        }
        memcpy(s->hdr + s->hdr_len, data, take);
        s->hdr_len += take;
        if (s->hdr_len < PYLOT_HDR_CHECK_LEN) {
            return ESP_OK;
        }
        if (!pylot_ota_validate_app_header(s->hdr, s->hdr_len)) {
            return ESP_ERR_OTA_VALIDATE_FAILED;
        }
        if (s->hdr_len > s->max_size) {
            return ESP_ERR_INVALID_SIZE;
        }
        esp_err_t berr = esp_ota_begin(s->part, OTA_WITH_SEQUENTIAL_WRITES, &s->handle);
        if (berr != ESP_OK) {
            return berr;
        }
        s->began = true;
        mbedtls_sha256_update(&s->sha, s->hdr, s->hdr_len);
        esp_err_t w0 = esp_ota_write(s->handle, s->hdr, s->hdr_len);
        if (w0 != ESP_OK) {
            return w0;
        }
        s->written += s->hdr_len;
        data += take;
        len -= take;
        if (len == 0u) {
            return ESP_OK;
        }
    }
    if (!s->began) {
        return ESP_ERR_INVALID_STATE;
    }
    if (len > s->max_size - s->written) {
        return ESP_ERR_INVALID_SIZE;
    }
    mbedtls_sha256_update(&s->sha, data, len);
    esp_err_t werr = esp_ota_write(s->handle, data, len);
    if (werr != ESP_OK) {
        return werr;
    }
    s->written += len;
    return ESP_OK;
}

static inline void pylot_ota_stream_finish_sha(pylot_ota_stream_t *s,
                                               char out_hex[PYLOT_SHA256_HEX_LEN + 1]) {
    uint8_t digest[32] = { 0 };
    if (s != NULL && s->sha_active) {
        mbedtls_sha256_finish(&s->sha, digest);
        pylot_ota_stream_free_sha(s);
    }
    pylot_ota_digest_to_hex(digest, out_hex);
}

static inline void pylot_ota_stream_abort(pylot_ota_stream_t *s) {
    if (s == NULL) {
        return;
    }
    if (s->began) {
        (void)esp_ota_abort(s->handle);
        s->began = false;
    }
    pylot_ota_stream_free_sha(s);
}
#endif /* defined(ESP_PLATFORM) || defined(CONFIG_IDF_TARGET) */

/* =========================================================================
 * Release Channel & CalVer (YYYY.M.P) Numeric Comparison Helpers (RFC §3.3)
 * ========================================================================= */

typedef struct {
    uint16_t year;
    uint8_t month;
    uint16_t patch;
    uint8_t channel_rank; /* 0 = devel, 1 = beta, 2 = stable */
    uint32_t pre_num;     /* YYYYMMDD for devel, N for beta, 0 for stable */
} pylot_calver_key_t;

static inline bool pylot_ota_normalize_channel(const char *raw, char out[8]) {
    if (out == NULL) {
        return false;
    }
    if (raw == NULL || raw[0] == '\0') {
        memcpy(out, "stable", 7u);
        return true;
    }
    char tmp[12];
    size_t n = 0;
    while (raw[n] != '\0' && n + 1u < sizeof(tmp)) {
        tmp[n] = (char)tolower((unsigned char)raw[n]);
        ++n;
    }
    tmp[n] = '\0';
    if (strcmp(tmp, "stable") == 0) {
        memcpy(out, "stable", 7u);
        return true;
    }
    if (strcmp(tmp, "beta") == 0) {
        memcpy(out, "beta", 5u);
        return true;
    }
    if (strcmp(tmp, "devel") == 0 || strcmp(tmp, "dev") == 0) {
        memcpy(out, "devel", 6u);
        return true;
    }
    if (strcmp(tmp, "custom") == 0) {
        memcpy(out, "custom", 7u);
        return true;
    }
    return false;
}

static inline bool pylot_ota_sanitize_branch(const char *raw,
                                             char out[PYLOT_OTA_BRANCH_MAX + 1u]) {
    if (out == NULL || raw == NULL) {
        return false;
    }
    size_t len = strlen(raw);
    if (len == 0u || len > PYLOT_OTA_BRANCH_MAX) {
        return false;
    }
    if (raw[0] == '/' || raw[len - 1u] == '/') {
        return false;
    }
    size_t seg_len = 0u;
    for (size_t i = 0u; i < len; ++i) {
        unsigned char c = (unsigned char)raw[i];
        if (c == '/') {
            if (seg_len == 0u || (seg_len == 1u && raw[i - 1u] == '.')) {
                return false;
            }
            seg_len = 0u;
            continue;
        }
        if (c == '.' && i + 1u < len && raw[i + 1u] == '.') {
            return false;
        }
        bool ok = (isalnum(c) != 0) || c == '.' || c == '_' || c == '-';
        if (!ok) {
            return false;
        }
        ++seg_len;
    }
    if (seg_len == 0u || (seg_len == 1u && raw[len - 1u] == '.')) {
        return false;
    }
    memcpy(out, raw, len);
    out[len] = '\0';
    return true;
}

/**
 * @brief Immutable LKG Anchor Rule (RFC v2 §5.3):
 *        Return true ONLY when `channel` is `stable` or `beta`, `target_url`
 *        is a verified `https://` release binary URL, and `target_sha` is valid
 *        64-hex SHA-256. `devel`, `custom`, and local LAN Push (`target_url == ""`)
 *        must NEVER overwrite `lkg_url` / `lkg_sha`.
 */
static inline bool pylot_ota_can_promote_lkg(const char *channel, const char *target_url,
                                             const char *target_sha) {
    if (channel == NULL || target_url == NULL || target_sha == NULL) {
        return false;
    }
    if (strcmp(channel, "stable") != 0 && strcmp(channel, "beta") != 0) {
        return false;
    }
    if (strncmp(target_url, "https://", 8u) != 0 || target_url[8] == '\0') {
        return false;
    }
    char norm_sha[PYLOT_SHA256_HEX_LEN + 1u];
    return pylot_ota_normalize_sha256_hex(target_sha, norm_sha);
}

static inline bool pylot_calver_parse_u32(const char **p, uint32_t *out, bool reject_leading_zero) {
    const char *s = *p;
    if (s == NULL || !isdigit((unsigned char)*s)) {
        return false;
    }
    if (reject_leading_zero && s[0] == '0' && isdigit((unsigned char)s[1])) {
        return false;
    }
    uint32_t val = 0;
    while (isdigit((unsigned char)*s)) {
        val = (val * 10u) + (uint32_t)(*s - '0');
        ++s;
    }
    *p = s;
    *out = val;
    return true;
}

static inline bool pylot_calver_parse(const char *ver, pylot_calver_key_t *out) {
    if (ver == NULL || out == NULL) {
        return false;
    }
    memset(out, 0, sizeof(*out));
    const char *p = ver;
    bool legacy_v = false;
    if (*p == 'v' || *p == 'V') {
        legacy_v = true;
        ++p;
    }
    uint32_t y = 0, m = 0, pat = 0;
    if (!pylot_calver_parse_u32(&p, &y, false) || *p != '.') {
        return false;
    }
    ++p;
    if (!pylot_calver_parse_u32(&p, &m, y >= 2000u) || *p != '.') {
        return false;
    }
    ++p;
    if (!pylot_calver_parse_u32(&p, &pat, false)) {
        return false;
    }
    if (y >= 2000u && (legacy_v || m < 1u || m > 12u)) {
        return false;
    }
    out->year = (uint16_t)y;
    out->month = (uint8_t)m;
    out->patch = (uint16_t)pat;

    if (*p == '\0' || *p == '+') {
        out->channel_rank = 2u;
        out->pre_num = 0u;
        return true;
    }
    if (p[0] == 'b' && isdigit((unsigned char)p[1])) {
        ++p;
        uint32_t bn = 0;
        if (!pylot_calver_parse_u32(&p, &bn, false)) {
            return false;
        }
        out->channel_rank = 1u;
        out->pre_num = bn;
        return (*p == '\0' || *p == '+');
    }
    if (strncmp(p, ".dev", 4u) == 0 && isdigit((unsigned char)p[4])) {
        p += 4;
        uint32_t dn = 0;
        if (!pylot_calver_parse_u32(&p, &dn, false)) {
            return false;
        }
        out->channel_rank = 0u;
        out->pre_num = dn;
        return (*p == '\0' || *p == '+');
    }
    if (*p == '-') {
        ++p;
        out->channel_rank = (strstr(p, "beta") != NULL) ? 1u : 0u;
        while (*p != '\0' && !isdigit((unsigned char)*p)) {
            ++p;
        }
        uint32_t ln = 0;
        if (isdigit((unsigned char)*p)) {
            (void)pylot_calver_parse_u32(&p, &ln, false);
        }
        out->pre_num = ln;
        return true;
    }
    return false;
}

static inline int pylot_calver_compare(const char *a, const char *b) {
    pylot_calver_key_t ka, kb;
    bool oka = pylot_calver_parse(a, &ka);
    bool okb = pylot_calver_parse(b, &kb);
    if (!oka || !okb) {
        int sc = strcmp(a ? a : "", b ? b : "");
        return (sc < 0) ? -1 : (sc > 0 ? 1 : 0);
    }
    if (ka.year != kb.year) return (ka.year < kb.year) ? -1 : 1;
    if (ka.month != kb.month) return (ka.month < kb.month) ? -1 : 1;
    if (ka.patch != kb.patch) return (ka.patch < kb.patch) ? -1 : 1;
    if (ka.channel_rank != kb.channel_rank) return (ka.channel_rank < kb.channel_rank) ? -1 : 1;
    if (ka.pre_num != kb.pre_num) return (ka.pre_num < kb.pre_num) ? -1 : 1;
    return 0;
}

