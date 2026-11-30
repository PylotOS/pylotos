/**
 * @file acme_helpers.h
 * @brief Portable, zero-dependency C helpers for ACME v2 (RFC 8555), ES256 JWS,
 *        X.509 SAN DER encoding, JSON extraction, and UTC epoch conversion.
 *
 * Kept header-only and free of ESP-IDF dependencies so host unit tests can
 * compile and exercise every cryptographic/protocol helper natively with gcc.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Encode `in[0..in_len)` as unpadded RFC 4648 Base64URL into `out`.
 * @return Number of characters written (excluding NUL), or 0 if `out_cap` is too small.
 */
static inline size_t sys_web_b64url_encode(const uint8_t *in, size_t in_len,
                                           char *out, size_t out_cap) {
    static const char lut[64] =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    size_t need = ((in_len * 4u) + 2u) / 3u;
    if (out == NULL || out_cap < need + 1u) {
        return 0;
    }
    size_t i = 0;
    size_t o = 0;
    while (i + 3u <= in_len) {
        uint32_t v = ((uint32_t)in[i] << 16) | ((uint32_t)in[i + 1u] << 8) | (uint32_t)in[i + 2u];
        out[o++] = lut[(v >> 18) & 0x3Fu];
        out[o++] = lut[(v >> 12) & 0x3Fu];
        out[o++] = lut[(v >> 6) & 0x3Fu];
        out[o++] = lut[v & 0x3Fu];
        i += 3u;
    }
    size_t rem = in_len - i;
    if (rem == 1u) {
        uint32_t v = (uint32_t)in[i] << 16;
        out[o++] = lut[(v >> 18) & 0x3Fu];
        out[o++] = lut[(v >> 12) & 0x3Fu];
    } else if (rem == 2u) {
        uint32_t v = ((uint32_t)in[i] << 16) | ((uint32_t)in[i + 1u] << 8);
        out[o++] = lut[(v >> 18) & 0x3Fu];
        out[o++] = lut[(v >> 12) & 0x3Fu];
        out[o++] = lut[(v >> 6) & 0x3Fu];
    }
    out[o] = '\0';
    return o;
}

/**
 * @brief Convert an ASN.1 DER-encoded ECDSA P-256 signature (`SEQUENCE { INTEGER r, INTEGER s }`)
 *        into the fixed 64-byte IEEE P1363 raw `r || s` representation required by JWS `ES256`.
 */
static inline bool sys_web_ecdsa_der_to_rs(const uint8_t *der, size_t der_len, uint8_t out_rs[64]) {
    if (der == NULL || out_rs == NULL || der_len < 8u || der[0] != 0x30u) {
        return false;
    }
    size_t pos = 1u;
    size_t seq_len = der[pos++];
    if ((seq_len & 0x80u) != 0u) {
        size_t nlen = seq_len & 0x7Fu;
        if (nlen == 0u || nlen > 2u || pos + nlen > der_len) {
            return false;
        }
        seq_len = 0u;
        for (size_t i = 0; i < nlen; ++i) {
            seq_len = (seq_len << 8) | der[pos++];
        }
    }
    if (pos + seq_len > der_len) {
        return false;
    }

    memset(out_rs, 0, 64u);
    for (int part = 0; part < 2; ++part) {
        if (pos + 2u > der_len || der[pos++] != 0x02u) {
            return false;
        }
        size_t ilen = der[pos++];
        if (pos + ilen > der_len) {
            return false;
        }
        const uint8_t *src = &der[pos];
        pos += ilen;
        /* Strip leading ASN.1 sign-extension zero bytes */
        while (ilen > 0u && *src == 0x00u) {
            src++;
            ilen--;
        }
        if (ilen > 32u) {
            return false;
        }
        memcpy(&out_rs[(size_t)part * 32u + (32u - ilen)], src, ilen);
    }
    return true;
}

/**
 * @brief Build an ASN.1 DER `SubjectAlternativeName` extension value (`SEQUENCE { [2] dNSName }`)
 *        for a single DNS hostname (max 120 bytes).
 * @return Encoded byte length, or 0 on error.
 */
static inline size_t sys_web_build_san_der(const char *domain, uint8_t *out, size_t out_cap) {
    if (domain == NULL || out == NULL) {
        return 0;
    }
    size_t dlen = strlen(domain);
    if (dlen == 0u || dlen > 120u) {
        return 0;
    }
    size_t inner_len = 2u + dlen;
    size_t total_len = 2u + inner_len;
    if (out_cap < total_len) {
        return 0;
    }
    out[0] = 0x30u; /* SEQUENCE */
    out[1] = (uint8_t)inner_len;
    out[2] = 0x82u; /* Context-specific primitive [2] dNSName */
    out[3] = (uint8_t)dlen;
    memcpy(&out[4], domain, dlen);
    return total_len;
}

/**
 * @brief Extract a JSON string value for key `"<key>"` from a JSON object buffer.
 *
 * Performs lightweight zero-heap scanning with basic `\"` and `\\` unescaping.
 * Suitable for ACME directory, order, and authorization payloads.
 */
static inline bool sys_web_json_get_str(const char *json, const char *key,
                                        char *out, size_t out_cap) {
    if (json == NULL || key == NULL || out == NULL || out_cap == 0u) {
        return false;
    }
    size_t klen = strlen(key);
    const char *p = json;
    while (*p != '\0') {
        if (*p == '"') {
            p++;
            const char *ks = p;
            while (*p != '\0' && *p != '"') {
                if (*p == '\\' && p[1] != '\0') {
                    p += 2;
                } else {
                    p++;
                }
            }
            size_t found_len = (size_t)(p - ks);
            if (*p != '"') {
                return false;
            }
            p++; /* skip closing quote */
            /* Skip whitespace */
            while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
                p++;
            }
            if (*p == ':' && found_len == klen && memcmp(ks, key, klen) == 0) {
                p++;
                while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
                    p++;
                }
                if (*p != '"') {
                    return false;
                }
                p++;
                size_t o = 0;
                while (*p != '\0' && *p != '"') {
                    char c = *p++;
                    if (c == '\\' && *p != '\0') {
                        char esc = *p++;
                        if (esc == 'n') c = '\n';
                        else if (esc == 'r') c = '\r';
                        else if (esc == 't') c = '\t';
                        else c = esc;
                    }
                    if (o + 1u < out_cap) {
                        out[o++] = c;
                    }
                }
                out[o] = '\0';
                return (*p == '"');
            }
        } else {
            p++;
        }
    }
    return false;
}

/**
 * @brief Find the first string value inside a JSON array `"<key>": ["..."]`.
 */
static inline bool sys_web_json_get_first_array_str(const char *json, const char *key,
                                                    char *out, size_t out_cap) {
    if (json == NULL || key == NULL || out == NULL || out_cap == 0u) {
        return false;
    }
    size_t klen = strlen(key);
    const char *p = json;
    while (*p != '\0') {
        if (*p == '"') {
            p++;
            const char *ks = p;
            while (*p != '\0' && *p != '"') {
                if (*p == '\\' && p[1] != '\0') p += 2;
                else p++;
            }
            size_t flen = (size_t)(p - ks);
            if (*p != '"') return false;
            p++;
            while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
            if (*p == ':' && flen == klen && memcmp(ks, key, klen) == 0) {
                p++;
                while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
                if (*p != '[') return false;
                p++;
                while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
                if (*p != '"') return false;
                p++;
                size_t o = 0;
                while (*p != '\0' && *p != '"') {
                    char c = *p++;
                    if (c == '\\' && *p != '\0') c = *p++;
                    if (o + 1u < out_cap) out[o++] = c;
                }
                out[o] = '\0';
                return (*p == '"');
            }
        } else {
            p++;
        }
    }
    return false;
}

/**
 * @brief Convert a UTC Gregorian date/time to Unix epoch seconds (timezone-independent).
 *
 * Uses Howard Hinnant's civil-from-days algorithm, valid across all X.509 years.
 */
static inline int64_t sys_web_utc_to_epoch(int year, int mon, int day,
                                           int hour, int min, int sec) {
    int64_t y = (int64_t)year - (mon <= 2 ? 1 : 0);
    int64_t era = (y >= 0 ? y : y - 399) / 400;
    int64_t yoe = y - era * 400;
    int64_t m = (int64_t)mon;
    int64_t doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + (int64_t)day - 1;
    int64_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    int64_t days = era * 146097 + doe - 719468;
    return days * 86400 + (int64_t)hour * 3600 + (int64_t)min * 60 + (int64_t)sec;
}

#ifdef __cplusplus
}
#endif
