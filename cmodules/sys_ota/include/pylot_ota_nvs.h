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
#define PYLOT_NVS_KEY_IP_GW      "ip_gw"
#define PYLOT_NVS_KEY_IP_DNS1    "ip_dns1"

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
