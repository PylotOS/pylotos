/**
 * @file ssh_helpers.h
 * @brief Portable, zero-dependency RFC 4251 / RFC 4253 SSHv2 binary framing,
 *        mpint encoding, name-list negotiation, and authorized_keys parser.
 *
 * Kept strictly ESP-IDF independent so it can be compiled and unit-tested
 * natively with `gcc -Wall -Wextra -Werror` on the host CI runner.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/* RFC 4253 / 4252 / 4254 SSHv2 Message Numbers */
#define SSH_MSG_DISCONNECT               1
#define SSH_MSG_IGNORE                   2
#define SSH_MSG_UNIMPLEMENTED            3
#define SSH_MSG_DEBUG                    4
#define SSH_MSG_SERVICE_REQUEST          5
#define SSH_MSG_SERVICE_ACCEPT           6
#define SSH_MSG_KEXINIT                  20
#define SSH_MSG_NEWKEYS                  21
#define SSH_MSG_KEX_ECDH_INIT            30
#define SSH_MSG_KEX_ECDH_REPLY           31
#define SSH_MSG_USERAUTH_REQUEST         50
#define SSH_MSG_USERAUTH_FAILURE         51
#define SSH_MSG_USERAUTH_SUCCESS         52
#define SSH_MSG_USERAUTH_PK_OK           60
#define SSH_MSG_GLOBAL_REQUEST           80
#define SSH_MSG_REQUEST_FAILURE          82
#define SSH_MSG_CHANNEL_OPEN             90
#define SSH_MSG_CHANNEL_OPEN_CONFIRM     91
#define SSH_MSG_CHANNEL_OPEN_FAILURE     92
#define SSH_MSG_CHANNEL_WINDOW_ADJUST    93
#define SSH_MSG_CHANNEL_DATA             94
#define SSH_MSG_CHANNEL_EOF              96
#define SSH_MSG_CHANNEL_CLOSE            97
#define SSH_MSG_CHANNEL_REQUEST          98
#define SSH_MSG_CHANNEL_SUCCESS          99
#define SSH_MSG_CHANNEL_FAILURE          100

typedef struct {
    uint8_t *data;
    size_t cap;
    size_t len;
    bool overflow;
} ssh_buf_t;

typedef struct {
    const uint8_t *data;
    size_t len;
    size_t pos;
    bool error;
} ssh_rdr_t;

static inline void ssh_buf_init(ssh_buf_t *b, uint8_t *storage, size_t cap) {
    b->data = storage;
    b->cap = cap;
    b->len = 0;
    b->overflow = false;
}

static inline bool ssh_buf_put_bytes(ssh_buf_t *b, const void *src, size_t n) {
    if (b->overflow || b->len + n > b->cap) {
        b->overflow = true;
        return false;
    }
    if (n > 0) {
        memcpy(b->data + b->len, src, n);
        b->len += n;
    }
    return true;
}

static inline bool ssh_buf_put_u8(ssh_buf_t *b, uint8_t v) {
    return ssh_buf_put_bytes(b, &v, 1u);
}

static inline bool ssh_buf_put_bool(ssh_buf_t *b, bool v) {
    return ssh_buf_put_u8(b, v ? 1u : 0u);
}

static inline bool ssh_buf_put_u32(ssh_buf_t *b, uint32_t v) {
    uint8_t tmp[4] = {
        (uint8_t)((v >> 24) & 0xFFu),
        (uint8_t)((v >> 16) & 0xFFu),
        (uint8_t)((v >> 8) & 0xFFu),
        (uint8_t)(v & 0xFFu),
    };
    return ssh_buf_put_bytes(b, tmp, 4u);
}

static inline bool ssh_buf_put_str(ssh_buf_t *b, const void *src, size_t n) {
    if (!ssh_buf_put_u32(b, (uint32_t)n)) {
        return false;
    }
    return ssh_buf_put_bytes(b, src, n);
}

static inline bool ssh_buf_put_cstr(ssh_buf_t *b, const char *s) {
    size_t n = (s != NULL) ? strlen(s) : 0u;
    return ssh_buf_put_str(b, s, n);
}

/**
 * Encode an unsigned big-endian integer as an RFC 4251 §5 `mpint`:
 * strips leading 0x00 bytes, and prepends 0x00 if the MSB is >= 0x80.
 */
static inline bool ssh_buf_put_mpint(ssh_buf_t *b, const uint8_t *be, size_t n) {
    while (n > 0 && be[0] == 0x00u) {
        be++;
        n--;
    }
    if (n == 0) {
        return ssh_buf_put_u32(b, 0u);
    }
    bool need_pad = (be[0] & 0x80u) != 0u;
    if (!ssh_buf_put_u32(b, (uint32_t)(n + (need_pad ? 1u : 0u)))) {
        return false;
    }
    if (need_pad && !ssh_buf_put_u8(b, 0x00u)) {
        return false;
    }
    return ssh_buf_put_bytes(b, be, n);
}

static inline void ssh_rdr_init(ssh_rdr_t *r, const uint8_t *data, size_t len) {
    r->data = data;
    r->len = len;
    r->pos = 0;
    r->error = false;
}

static inline bool ssh_rdr_get_u8(ssh_rdr_t *r, uint8_t *out) {
    if (r->error || r->pos + 1u > r->len) {
        r->error = true;
        return false;
    }
    if (out != NULL) {
        *out = r->data[r->pos];
    }
    r->pos += 1u;
    return true;
}

static inline bool ssh_rdr_get_bool(ssh_rdr_t *r, bool *out) {
    uint8_t v = 0;
    if (!ssh_rdr_get_u8(r, &v)) {
        return false;
    }
    if (out != NULL) {
        *out = (v != 0u);
    }
    return true;
}

static inline bool ssh_rdr_get_u32(ssh_rdr_t *r, uint32_t *out) {
    if (r->error || r->pos + 4u > r->len) {
        r->error = true;
        return false;
    }
    const uint8_t *p = r->data + r->pos;
    uint32_t v = ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
                 ((uint32_t)p[2] << 8) | (uint32_t)p[3];
    if (out != NULL) {
        *out = v;
    }
    r->pos += 4u;
    return true;
}

static inline bool ssh_rdr_get_str(ssh_rdr_t *r, const uint8_t **out_ptr, size_t *out_len) {
    uint32_t slen = 0;
    if (!ssh_rdr_get_u32(r, &slen)) {
        return false;
    }
    if (slen > r->len - r->pos) {
        r->error = true;
        return false;
    }
    if (out_ptr != NULL) {
        *out_ptr = r->data + r->pos;
    }
    if (out_len != NULL) {
        *out_len = (size_t)slen;
    }
    r->pos += (size_t)slen;
    return true;
}

/**
 * Constant-time equality for secrets, MACs, and public key blobs.
 */
static inline bool ssh_ct_eq(const void *a, size_t alen, const void *b, size_t blen) {
    if (alen != blen) {
        return false;
    }
    const uint8_t *pa = (const uint8_t *)a;
    const uint8_t *pb = (const uint8_t *)b;
    uint8_t diff = 0;
    for (size_t i = 0; i < alen; ++i) {
        diff |= (uint8_t)(pa[i] ^ pb[i]);
    }
    return diff == 0u;
}

/**
 * Check whether an RFC 4251 comma-separated name-list contains `item`.
 */
static inline bool ssh_namelist_has(const uint8_t *list, size_t list_len, const char *item) {
    if (list == NULL || item == NULL) {
        return false;
    }
    size_t ilen = strlen(item);
    if (ilen == 0) {
        return false;
    }
    size_t start = 0;
    while (start <= list_len) {
        size_t end = start;
        while (end < list_len && list[end] != (uint8_t)',') {
            end++;
        }
        if (end - start == ilen && memcmp(list + start, item, ilen) == 0) {
            return true;
        }
        if (end >= list_len) {
            break;
        }
        start = end + 1u;
    }
    return false;
}

/**
 * Frame an unencrypted RFC 4253 binary SSH packet:
 *   uint32 packet_length | byte padding_length | payload | padding
 * Guarantees total length is a multiple of `max(8, block_size)` and `padding_length >= 4`.
 */
static inline size_t ssh_frame_packet(const uint8_t *payload, size_t payload_len,
                                      size_t block_size, uint8_t *out, size_t out_cap,
                                      uint8_t pad_seed) {
    size_t align = (block_size > 8u) ? block_size : 8u;
    size_t unpadded = 5u + payload_len;
    size_t pad_len = align - (unpadded % align);
    if (pad_len < 4u) {
        pad_len += align;
    }
    size_t pkt_len = 1u + payload_len + pad_len;
    size_t total = 4u + pkt_len;
    if (total > out_cap || out == NULL) {
        return 0u;
    }
    out[0] = (uint8_t)((pkt_len >> 24) & 0xFFu);
    out[1] = (uint8_t)((pkt_len >> 16) & 0xFFu);
    out[2] = (uint8_t)((pkt_len >> 8) & 0xFFu);
    out[3] = (uint8_t)(pkt_len & 0xFFu);
    out[4] = (uint8_t)pad_len;
    if (payload_len > 0 && payload != NULL) {
        memcpy(out + 5u, payload, payload_len);
    }
    for (size_t i = 0; i < pad_len; ++i) {
        out[5u + payload_len + i] = (uint8_t)(pad_seed ^ (uint8_t)(i * 37u + 13u));
    }
    return total;
}

/**
 * Increment a 128-bit big-endian AES-CTR counter block.
 */
static inline void ssh_ctr_inc(uint8_t iv[16]) {
    for (int i = 15; i >= 0; --i) {
        if (++iv[i] != 0u) {
            break;
        }
    }
}

static inline int ssh_b64_val(uint8_t c) {
    if (c >= 'A' && c <= 'Z') return (int)(c - 'A');
    if (c >= 'a' && c <= 'z') return (int)(c - 'a' + 26);
    if (c >= '0' && c <= '9') return (int)(c - '0' + 52);
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

/**
 * Parse a single OpenSSH `authorized_keys` line (`<type> <base64-blob> [comment]`)
 * into algorithm type string and decoded binary key blob.
 */
static inline bool ssh_parse_authorized_key(const char *line, char *out_type, size_t type_cap,
                                            uint8_t *out_blob, size_t blob_cap,
                                            size_t *out_blob_len) {
    if (line == NULL || out_type == NULL || out_blob == NULL || out_blob_len == NULL) {
        return false;
    }
    while (*line == ' ' || *line == '\t') line++;
    const char *t_end = line;
    while (*t_end != '\0' && *t_end != ' ' && *t_end != '\t') t_end++;
    size_t tlen = (size_t)(t_end - line);
    if (tlen == 0 || tlen >= type_cap) {
        return false;
    }
    memcpy(out_type, line, tlen);
    out_type[tlen] = '\0';

    const char *b64 = t_end;
    while (*b64 == ' ' || *b64 == '\t') b64++;
    const char *b_end = b64;
    while (*b_end != '\0' && *b_end != ' ' && *b_end != '\t' && *b_end != '\r' && *b_end != '\n') {
        b_end++;
    }
    size_t blen = (size_t)(b_end - b64);
    if (blen < 8u || (blen % 4u) != 0u) {
        return false;
    }

    size_t o = 0;
    for (size_t i = 0; i < blen; i += 4u) {
        int v0 = ssh_b64_val((uint8_t)b64[i]);
        int v1 = ssh_b64_val((uint8_t)b64[i + 1u]);
        int v2 = (b64[i + 2u] == '=') ? 0 : ssh_b64_val((uint8_t)b64[i + 2u]);
        int v3 = (b64[i + 3u] == '=') ? 0 : ssh_b64_val((uint8_t)b64[i + 3u]);
        if (v0 < 0 || v1 < 0 || v2 < 0 || v3 < 0) {
            return false;
        }
        uint32_t v = ((uint32_t)v0 << 18) | ((uint32_t)v1 << 12) | ((uint32_t)v2 << 6) | (uint32_t)v3;
        if (o >= blob_cap) return false;
        out_blob[o++] = (uint8_t)((v >> 16) & 0xFFu);
        if (b64[i + 2u] != '=') {
            if (o >= blob_cap) return false;
            out_blob[o++] = (uint8_t)((v >> 8) & 0xFFu);
        }
        if (b64[i + 3u] != '=') {
            if (o >= blob_cap) return false;
            out_blob[o++] = (uint8_t)(v & 0xFFu);
        }
    }
    *out_blob_len = o;
    return o > 0u;
}

#ifdef __cplusplus
}
#endif
