/**
 * @file sshd.c
 * @brief Lightweight native C SSHv2 server (RFC 4253/4252/4254/5656) on Core 0 (`:22`).
 *
 * Uses ESP-IDF's built-in `mbedtls` with zero external dependencies:
 * - KEX:      `ecdh-sha2-nistp256`
 * - Host key: `ecdsa-sha2-nistp256` (persisted in NVS namespace `pylotos_tls` key `ssh_hostkey`)
 * - Cipher:   `aes128-ctr`
 * - MAC:      `hmac-sha2-256`
 * - Auth:     `password` (unified `admin_pass`) and `publickey` (`ecdsa-sha2-nistp256`)
 * - Channel:  `session` -> `pty-req` / `window-change` / `shell` bridged via lock-safe
 *             RX/TX ring buffers to Core 1's windowed ANSI `AdminTUI`.
 */

#include "sys_web_internal.h"
#include "acme_helpers.h"
#include "ssh_helpers.h"

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "freertos/idf_additions.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "mbedtls/aes.h"
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/ecdh.h"
#include "mbedtls/ecdsa.h"
#include "mbedtls/ecp.h"
#include "mbedtls/entropy.h"
#include "mbedtls/md.h"
#include "mbedtls/pk.h"
#include "mbedtls/sha256.h"
#include "mbedtls/version.h"

static const char *TAG = "pylotos_ssh";
static const char *SSH_SERVER_ID = "SSH-2.0-PylotOS_1.0";

#define SSH_MAX_PKT_BYTES       4096
#define SSH_TASK_STACK          9216
#define SSH_MIN_DMA_FREE_BYTES  28672u
#define SSH_MIN_DMA_BLOCK_BYTES 18432u

typedef struct {
    uint8_t buf[PYLOT_SSH_RING_BYTES];
    size_t head;
    size_t tail;
    size_t count;
} ssh_ring_t;

typedef struct {
    int sock;
    bool enc_active;
    uint32_t rx_seq;
    uint32_t tx_seq;
    mbedtls_aes_context aes_rx;
    mbedtls_aes_context aes_tx;
    uint8_t iv_rx[16];
    uint8_t iv_tx[16];
    uint8_t sb_rx[16];
    uint8_t sb_tx[16];
    size_t off_rx;
    size_t off_tx;
    uint8_t mac_rx[32];
    uint8_t mac_tx[32];
    uint8_t session_id[32];
    bool has_session_id;
    bool authed;
    bool chan_open;
    uint32_t client_chan;
    uint32_t server_chan;
} ssh_conn_t;

static SemaphoreHandle_t s_ssh_lock = NULL;
static TaskHandle_t s_ssh_task = NULL;
static volatile bool s_ssh_stop_req = false;
static volatile bool s_ssh_close_sess_req = false;
static volatile bool s_ssh_connected = false;
static int s_listen_fd = -1;

static sys_ssh_cfg_t s_cfg = {
    .enabled = false,
    .port = 22,
    .username = "admin",
    .password = { 0 },
    .pubkey = { 0 },
};

static uint16_t s_win_cols = 80;
static uint16_t s_win_rows = 24;
static char s_peer_ip[48] = { 0 };
static uint32_t s_auth_failures = 0;

static ssh_ring_t s_rx_ring;
static ssh_ring_t s_tx_ring;

static void ensure_ssh_lock(void) {
    if (s_ssh_lock == NULL) {
        s_ssh_lock = xSemaphoreCreateMutex();
    }
}

static void ring_reset(ssh_ring_t *r) {
    r->head = 0;
    r->tail = 0;
    r->count = 0;
}

static size_t ring_push(ssh_ring_t *r, const uint8_t *src, size_t n) {
    size_t written = 0;
    while (written < n && r->count < PYLOT_SSH_RING_BYTES) {
        r->buf[r->head] = src[written++];
        r->head = (r->head + 1u) % PYLOT_SSH_RING_BYTES;
        r->count++;
    }
    return written;
}

static size_t ring_pop(ssh_ring_t *r, uint8_t *dst, size_t max_n) {
    size_t read_n = 0;
    while (read_n < max_n && r->count > 0) {
        dst[read_n++] = r->buf[r->tail];
        r->tail = (r->tail + 1u) % PYLOT_SSH_RING_BYTES;
        r->count--;
    }
    return read_n;
}

static bool sock_send_all(int fd, const uint8_t *buf, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        int r = send(fd, buf + sent, len - sent, 0);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            return false;
        }
        sent += (size_t)r;
    }
    return true;
}

static bool sock_recv_exact(int fd, uint8_t *buf, size_t len, int timeout_ms) {
    size_t got = 0;
    while (got < len) {
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(fd, &rfds);
        struct timeval tv;
        tv.tv_sec = timeout_ms / 1000;
        tv.tv_usec = (timeout_ms % 1000) * 1000;
        int sel = select(fd + 1, &rfds, NULL, NULL, &tv);
        if (sel <= 0) {
            return false;
        }
        int r = recv(fd, buf + got, len - got, 0);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            return false;
        }
        got += (size_t)r;
    }
    return true;
}

static bool compute_hmac_sha256(const uint8_t key[32], uint32_t seq,
                                const uint8_t *pkt, size_t pkt_len, uint8_t out[32]) {
    const mbedtls_md_info_t *md = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
    if (md == NULL) return false;
    mbedtls_md_context_t ctx;
    mbedtls_md_init(&ctx);
    bool ok = false;
    uint8_t seq_be[4] = {
        (uint8_t)((seq >> 24) & 0xFFu), (uint8_t)((seq >> 16) & 0xFFu),
        (uint8_t)((seq >> 8) & 0xFFu), (uint8_t)(seq & 0xFFu),
    };
    if (mbedtls_md_setup(&ctx, md, 1) == 0 &&
        mbedtls_md_hmac_starts(&ctx, key, 32) == 0 &&
        mbedtls_md_hmac_update(&ctx, seq_be, 4) == 0 &&
        mbedtls_md_hmac_update(&ctx, pkt, pkt_len) == 0 &&
        mbedtls_md_hmac_finish(&ctx, out) == 0) {
        ok = true;
    }
    mbedtls_md_free(&ctx);
    return ok;
}

static bool ssh_send_pkt(ssh_conn_t *c, const uint8_t *payload, size_t len) {
    uint8_t *raw = (uint8_t *)malloc(len + 96u);
    if (raw == NULL) return false;
    size_t bs = c->enc_active ? 16u : 8u;
    size_t framed = ssh_frame_packet(payload, len, bs, raw, len + 64u, (uint8_t)(c->tx_seq * 29u + 7u));
    if (framed == 0) {
        free(raw);
        return false;
    }
    uint8_t mac[32];
    if (c->enc_active) {
        if (!compute_hmac_sha256(c->mac_tx, c->tx_seq, raw, framed, mac)) {
            free(raw);
            return false;
        }
        if (mbedtls_aes_crypt_ctr(&c->aes_tx, framed, &c->off_tx, c->iv_tx, c->sb_tx, raw, raw) != 0) {
            free(raw);
            return false;
        }
        memcpy(raw + framed, mac, 32u);
        framed += 32u;
    }
    bool ok = sock_send_all(c->sock, raw, framed);
    c->tx_seq++;
    free(raw);
    return ok;
}

static bool ssh_recv_pkt(ssh_conn_t *c, uint8_t *payload_out, size_t cap, size_t *out_len, int timeout_ms) {
    uint8_t hdr[16];
    size_t hdr_n = c->enc_active ? 16u : 4u;
    if (!sock_recv_exact(c->sock, hdr, hdr_n, timeout_ms)) {
        return false;
    }
    if (c->enc_active) {
        if (mbedtls_aes_crypt_ctr(&c->aes_rx, hdr_n, &c->off_rx, c->iv_rx, c->sb_rx, hdr, hdr) != 0) {
            return false;
        }
    }
    uint32_t pkt_len = ((uint32_t)hdr[0] << 24) | ((uint32_t)hdr[1] << 16) |
                       ((uint32_t)hdr[2] << 8) | (uint32_t)hdr[3];
    if (pkt_len < 2u || pkt_len > SSH_MAX_PKT_BYTES) {
        return false;
    }
    size_t total = 4u + (size_t)pkt_len;
    if (total < hdr_n) {
        return false;
    }
    uint8_t *full = (uint8_t *)malloc(total);
    if (full == NULL) return false;
    memcpy(full, hdr, hdr_n);
    size_t rem = total - hdr_n;
    if (rem > 0) {
        if (!sock_recv_exact(c->sock, full + hdr_n, rem, 5000)) {
            free(full);
            return false;
        }
        if (c->enc_active) {
            if (mbedtls_aes_crypt_ctr(&c->aes_rx, rem, &c->off_rx, c->iv_rx, c->sb_rx,
                                      full + hdr_n, full + hdr_n) != 0) {
                free(full);
                return false;
            }
        }
    }
    if (c->enc_active) {
        uint8_t wire_mac[32], exp_mac[32];
        if (!sock_recv_exact(c->sock, wire_mac, 32u, 5000) ||
            !compute_hmac_sha256(c->mac_rx, c->rx_seq, full, total, exp_mac) ||
            !ssh_ct_eq(wire_mac, 32u, exp_mac, 32u)) {
            free(full);
            return false;
        }
    }
    c->rx_seq++;
    uint8_t pad_len = full[4];
    if ((size_t)pad_len + 1u > (size_t)pkt_len) {
        free(full);
        return false;
    }
    size_t pay_len = (size_t)pkt_len - 1u - (size_t)pad_len;
    if (pay_len > cap) {
        free(full);
        return false;
    }
    if (pay_len > 0) {
        memcpy(payload_out, full + 5u, pay_len);
    }
    *out_len = pay_len;
    free(full);
    return true;
}

static bool load_or_create_hostkey(mbedtls_pk_context *pk, mbedtls_ctr_drbg_context *drbg) {
    char pem[1024];
    size_t plen = sizeof(pem);
    nvs_handle_t h;
    if (nvs_open(PYLOT_TLS_NVS_NS, NVS_READONLY, &h) == ESP_OK) {
        esp_err_t err = nvs_get_str(h, "ssh_hostkey", pem, &plen);
        nvs_close(h);
        if (err == ESP_OK && plen > 64) {
            mbedtls_pk_init(pk);
#if MBEDTLS_VERSION_MAJOR >= 3
            if (mbedtls_pk_parse_key(pk, (const unsigned char *)pem, plen, NULL, 0,
                                     mbedtls_ctr_drbg_random, drbg) == 0) {
                return true;
            }
#else
            if (mbedtls_pk_parse_key(pk, (const unsigned char *)pem, plen, NULL, 0) == 0) {
                return true;
            }
#endif
            mbedtls_pk_free(pk);
        }
    }

    mbedtls_pk_init(pk);
    if (mbedtls_pk_setup(pk, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) != 0 ||
        mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(*pk),
                            mbedtls_ctr_drbg_random, drbg) != 0) {
        return false;
    }
    memset(pem, 0, sizeof(pem));
    if (mbedtls_pk_write_key_pem(pk, (unsigned char *)pem, sizeof(pem)) == 0) {
        if (nvs_open(PYLOT_TLS_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
            (void)nvs_set_str(h, "ssh_hostkey", pem);
            (void)nvs_commit(h);
            nvs_close(h);
        }
    }
    return true;
}

static void derive_ssh_key(const uint8_t *k_mpint, size_t k_mpint_len,
                           const uint8_t h[32], char letter, const uint8_t sid[32],
                           uint8_t out[32]) {
    mbedtls_sha256_context sha;
    mbedtls_sha256_init(&sha);
    mbedtls_sha256_starts(&sha, 0);
    mbedtls_sha256_update(&sha, k_mpint, k_mpint_len);
    mbedtls_sha256_update(&sha, h, 32);
    mbedtls_sha256_update(&sha, (const unsigned char *)&letter, 1);
    mbedtls_sha256_update(&sha, sid, 32);
    mbedtls_sha256_finish(&sha, out);
    mbedtls_sha256_free(&sha);
}

static bool build_kexinit_payload(uint8_t *buf, size_t cap, size_t *out_len,
                                  mbedtls_ctr_drbg_context *drbg) {
    ssh_buf_t b;
    ssh_buf_init(&b, buf, cap);
    uint8_t cookie[16];
    (void)mbedtls_ctr_drbg_random(drbg, cookie, sizeof(cookie));
    ssh_buf_put_u8(&b, SSH_MSG_KEXINIT);
    ssh_buf_put_bytes(&b, cookie, sizeof(cookie));
    ssh_buf_put_cstr(&b, "ecdh-sha2-nistp256");
    ssh_buf_put_cstr(&b, "ecdsa-sha2-nistp256");
    ssh_buf_put_cstr(&b, "aes128-ctr");
    ssh_buf_put_cstr(&b, "aes128-ctr");
    ssh_buf_put_cstr(&b, "hmac-sha2-256");
    ssh_buf_put_cstr(&b, "hmac-sha2-256");
    ssh_buf_put_cstr(&b, "none");
    ssh_buf_put_cstr(&b, "none");
    ssh_buf_put_cstr(&b, "");
    ssh_buf_put_cstr(&b, "");
    ssh_buf_put_bool(&b, false);
    ssh_buf_put_u32(&b, 0);
    if (b.overflow) return false;
    *out_len = b.len;
    return true;
}

static bool verify_ecdsa_pubkey_sig(const uint8_t *key_blob, size_t key_blob_len,
                                    const uint8_t *signed_data, size_t signed_len,
                                    const uint8_t *sig_blob, size_t sig_blob_len) {
    /* Parse RFC 5656 public key blob: string "ecdsa-sha2-nistp256" || string "nistp256" || string Q */
    ssh_rdr_t kr;
    ssh_rdr_init(&kr, key_blob, key_blob_len);
    const uint8_t *kt = NULL, *crv = NULL, *qptr = NULL;
    size_t kt_l = 0, crv_l = 0, q_l = 0;
    if (!ssh_rdr_get_str(&kr, &kt, &kt_l) ||
        !ssh_rdr_get_str(&kr, &crv, &crv_l) ||
        !ssh_rdr_get_str(&kr, &qptr, &q_l) ||
        q_l != 65u || qptr[0] != 0x04u) {
        return false;
    }
    /* Parse RFC 5656 signature blob: string "ecdsa-sha2-nistp256" || string (mpint r || mpint s) */
    ssh_rdr_t sr;
    ssh_rdr_init(&sr, sig_blob, sig_blob_len);
    const uint8_t *st = NULL, *inner = NULL;
    size_t st_l = 0, inner_l = 0;
    if (!ssh_rdr_get_str(&sr, &st, &st_l) || !ssh_rdr_get_str(&sr, &inner, &inner_l)) {
        return false;
    }
    ssh_rdr_t ir;
    ssh_rdr_init(&ir, inner, inner_l);
    const uint8_t *rb = NULL, *sb = NULL;
    size_t rl = 0, sl = 0;
    if (!ssh_rdr_get_str(&ir, &rb, &rl) || !ssh_rdr_get_str(&ir, &sb, &sl)) {
        return false;
    }

    uint8_t digest[32];
    if (mbedtls_sha256(signed_data, signed_len, digest, 0) != 0) {
        return false;
    }
    mbedtls_ecp_group grp;
    mbedtls_ecp_point Q;
    mbedtls_mpi r, s;
    mbedtls_ecp_group_init(&grp);
    mbedtls_ecp_point_init(&Q);
    mbedtls_mpi_init(&r);
    mbedtls_mpi_init(&s);
    bool ok = false;
    if (mbedtls_ecp_group_load(&grp, MBEDTLS_ECP_DP_SECP256R1) == 0 &&
        mbedtls_ecp_point_read_binary(&grp, &Q, qptr, q_l) == 0 &&
        mbedtls_mpi_read_binary(&r, rb, rl) == 0 &&
        mbedtls_mpi_read_binary(&s, sb, sl) == 0 &&
        mbedtls_ecdsa_verify(&grp, digest, 32, &Q, &r, &s) == 0) {
        ok = true;
    }
    mbedtls_mpi_free(&r);
    mbedtls_mpi_free(&s);
    mbedtls_ecp_point_free(&Q);
    mbedtls_ecp_group_free(&grp);
    return ok;
}

static bool perform_kex(ssh_conn_t *c, const char *client_id,
                        mbedtls_pk_context *host_pk, mbedtls_ctr_drbg_context *drbg) {
    uint8_t *i_s = (uint8_t *)malloc(512);
    uint8_t *i_c = (uint8_t *)malloc(2048);
    uint8_t *pkt = (uint8_t *)malloc(SSH_MAX_PKT_BYTES);
    bool ok = false;
    if (!i_s || !i_c || !pkt) goto done;

    size_t i_s_len = 0, i_c_len = 0, plen = 0;
    if (!build_kexinit_payload(i_s, 512, &i_s_len, drbg) || !ssh_send_pkt(c, i_s, i_s_len)) {
        goto done;
    }
    if (!ssh_recv_pkt(c, i_c, 2048, &i_c_len, 10000) || i_c_len < 17 || i_c[0] != SSH_MSG_KEXINIT) {
        goto done;
    }

    /* Receive SSH_MSG_KEX_ECDH_INIT (30) */
    if (!ssh_recv_pkt(c, pkt, SSH_MAX_PKT_BYTES, &plen, 10000) || plen < 5 || pkt[0] != SSH_MSG_KEX_ECDH_INIT) {
        goto done;
    }
    ssh_rdr_t rdr;
    ssh_rdr_init(&rdr, pkt + 1, plen - 1);
    const uint8_t *q_c = NULL;
    size_t q_c_len = 0;
    if (!ssh_rdr_get_str(&rdr, &q_c, &q_c_len) || q_c_len != 65u || q_c[0] != 0x04u) {
        goto done;
    }

    /* Generate ephemeral P-256 ECDH keypair and compute shared secret K */
    mbedtls_ecp_group grp;
    mbedtls_mpi d_s, z;
    mbedtls_ecp_point Q_s, Q_c;
    mbedtls_ecp_group_init(&grp);
    mbedtls_mpi_init(&d_s);
    mbedtls_mpi_init(&z);
    mbedtls_ecp_point_init(&Q_s);
    mbedtls_ecp_point_init(&Q_c);

    uint8_t q_s_bin[65], k_raw[32];
    size_t q_s_len = 0;
    bool ecdh_ok = (mbedtls_ecp_group_load(&grp, MBEDTLS_ECP_DP_SECP256R1) == 0 &&
                    mbedtls_ecp_point_read_binary(&grp, &Q_c, q_c, q_c_len) == 0 &&
                    mbedtls_ecdh_gen_public(&grp, &d_s, &Q_s, mbedtls_ctr_drbg_random, drbg) == 0 &&
                    mbedtls_ecp_point_write_binary(&grp, &Q_s, MBEDTLS_ECP_PF_UNCOMPRESSED,
                                                   &q_s_len, q_s_bin, sizeof(q_s_bin)) == 0 &&
                    mbedtls_ecdh_compute_shared(&grp, &z, &Q_c, &d_s, mbedtls_ctr_drbg_random, drbg) == 0 &&
                    mbedtls_mpi_write_binary(&z, k_raw, sizeof(k_raw)) == 0);
    mbedtls_ecp_point_free(&Q_c);
    mbedtls_ecp_point_free(&Q_s);
    mbedtls_mpi_free(&z);
    mbedtls_mpi_free(&d_s);
    mbedtls_ecp_group_free(&grp);
    if (!ecdh_ok || q_s_len != 65u) goto done;

    /* Extract host ECDSA P-256 uncompressed public point from DER */
    uint8_t hder[160];
    int hdlen = mbedtls_pk_write_pubkey_der(host_pk, hder, sizeof(hder));
    if (hdlen < 65) goto done;
    const uint8_t *hq = &hder[sizeof(hder) - 65u];
    if (hq[0] != 0x04u) goto done;

    uint8_t ks_buf[128];
    ssh_buf_t ksb;
    ssh_buf_init(&ksb, ks_buf, sizeof(ks_buf));
    ssh_buf_put_cstr(&ksb, "ecdsa-sha2-nistp256");
    ssh_buf_put_cstr(&ksb, "nistp256");
    ssh_buf_put_str(&ksb, hq, 65u);

    uint8_t k_mpint[40];
    ssh_buf_t kmb;
    ssh_buf_init(&kmb, k_mpint, sizeof(k_mpint));
    ssh_buf_put_mpint(&kmb, k_raw, sizeof(k_raw));

    /* Compute exchange hash H = SHA-256(V_C || V_S || I_C || I_S || K_S || Q_C || Q_S || K) */
    uint8_t *hbuf = (uint8_t *)malloc(i_c_len + i_s_len + 600u);
    if (hbuf == NULL) goto done;
    ssh_buf_t hb;
    ssh_buf_init(&hb, hbuf, i_c_len + i_s_len + 600u);
    ssh_buf_put_cstr(&hb, client_id);
    ssh_buf_put_cstr(&hb, SSH_SERVER_ID);
    ssh_buf_put_str(&hb, i_c, i_c_len);
    ssh_buf_put_str(&hb, i_s, i_s_len);
    ssh_buf_put_str(&hb, ks_buf, ksb.len);
    ssh_buf_put_str(&hb, q_c, q_c_len);
    ssh_buf_put_str(&hb, q_s_bin, q_s_len);
    ssh_buf_put_bytes(&hb, k_mpint, kmb.len);
    uint8_t H[32];
    int hrc = (!hb.overflow) ? mbedtls_sha256(hbuf, hb.len, H, 0) : -1;
    free(hbuf);
    if (hrc != 0) goto done;

    if (!c->has_session_id) {
        memcpy(c->session_id, H, 32u);
        c->has_session_id = true;
    }

    /* Sign H with persistent host ECDSA P-256 key */
    uint8_t sig_der[128], rs[64];
    size_t sig_der_len = 0;
#if MBEDTLS_VERSION_MAJOR >= 3
    if (mbedtls_pk_sign(host_pk, MBEDTLS_MD_SHA256, H, 32, sig_der, sizeof(sig_der),
                        &sig_der_len, mbedtls_ctr_drbg_random, drbg) != 0) {
        goto done;
    }
#else
    if (mbedtls_pk_sign(host_pk, MBEDTLS_MD_SHA256, H, 32, sig_der,
                        &sig_der_len, mbedtls_ctr_drbg_random, drbg) != 0) {
        goto done;
    }
#endif
    if (!sys_web_ecdsa_der_to_rs(sig_der, sig_der_len, rs)) goto done;

    uint8_t sig_inner[96], sig_wire[140];
    ssh_buf_t sib, swb;
    ssh_buf_init(&sib, sig_inner, sizeof(sig_inner));
    ssh_buf_put_mpint(&sib, rs, 32u);
    ssh_buf_put_mpint(&sib, rs + 32u, 32u);
    ssh_buf_init(&swb, sig_wire, sizeof(sig_wire));
    ssh_buf_put_cstr(&swb, "ecdsa-sha2-nistp256");
    ssh_buf_put_str(&swb, sig_inner, sib.len);

    /* Send SSH_MSG_KEX_ECDH_REPLY (31) + SSH_MSG_NEWKEYS (21) */
    uint8_t reply[512];
    ssh_buf_t rb;
    ssh_buf_init(&rb, reply, sizeof(reply));
    ssh_buf_put_u8(&rb, SSH_MSG_KEX_ECDH_REPLY);
    ssh_buf_put_str(&rb, ks_buf, ksb.len);
    ssh_buf_put_str(&rb, q_s_bin, q_s_len);
    ssh_buf_put_str(&rb, sig_wire, swb.len);
    if (rb.overflow || !ssh_send_pkt(c, reply, rb.len)) goto done;

    uint8_t nk = SSH_MSG_NEWKEYS;
    if (!ssh_send_pkt(c, &nk, 1u)) goto done;

    /* Wait for client SSH_MSG_NEWKEYS (21) */
    if (!ssh_recv_pkt(c, pkt, SSH_MAX_PKT_BYTES, &plen, 10000) || plen < 1 || pkt[0] != SSH_MSG_NEWKEYS) {
        goto done;
    }

    /* Derive RFC 4253 §7.2 traffic keys (A..F) */
    uint8_t ka[32], kb[32], kc[32], kd[32], ke[32], kf[32];
    derive_ssh_key(k_mpint, kmb.len, H, 'A', c->session_id, ka);
    derive_ssh_key(k_mpint, kmb.len, H, 'B', c->session_id, kb);
    derive_ssh_key(k_mpint, kmb.len, H, 'C', c->session_id, kc);
    derive_ssh_key(k_mpint, kmb.len, H, 'D', c->session_id, kd);
    derive_ssh_key(k_mpint, kmb.len, H, 'E', c->session_id, ke);
    derive_ssh_key(k_mpint, kmb.len, H, 'F', c->session_id, kf);

    memcpy(c->iv_rx, ka, 16u);
    memcpy(c->iv_tx, kb, 16u);
    mbedtls_aes_setkey_enc(&c->aes_rx, kc, 128);
    mbedtls_aes_setkey_enc(&c->aes_tx, kd, 128);
    memcpy(c->mac_rx, ke, 32u);
    memcpy(c->mac_tx, kf, 32u);
    c->off_rx = 0;
    c->off_tx = 0;
    c->enc_active = true;
    ok = true;

done:
    free(i_s);
    free(i_c);
    free(pkt);
    return ok;
}

static void handle_ssh_client(int client_fd, const char *peer,
                              mbedtls_pk_context *host_pk, mbedtls_ctr_drbg_context *drbg) {
    ssh_conn_t conn;
    memset(&conn, 0, sizeof(conn));
    conn.sock = client_fd;
    mbedtls_aes_init(&conn.aes_rx);
    mbedtls_aes_init(&conn.aes_tx);

    /* 1. Protocol version exchange */
    char banner[64];
    snprintf(banner, sizeof(banner), "%s\r\n", SSH_SERVER_ID);
    if (!sock_send_all(client_fd, (const uint8_t *)banner, strlen(banner))) {
        goto cleanup;
    }
    char client_id[256] = { 0 };
    size_t cid_len = 0;
    while (cid_len + 1u < sizeof(client_id)) {
        uint8_t ch = 0;
        if (!sock_recv_exact(client_fd, &ch, 1u, 10000)) goto cleanup;
        if (ch == '\n') break;
        if (ch != '\r') client_id[cid_len++] = (char)ch;
    }
    if (strncmp(client_id, "SSH-2.0-", 8) != 0) goto cleanup;

    /* 2. ECDH P-256 KEX + AES-128-CTR + HMAC-SHA2-256 activation */
    if (!perform_kex(&conn, client_id, host_pk, drbg)) goto cleanup;

    /* Snapshot auth credentials */
    sys_ssh_cfg_t local_cfg;
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    local_cfg = s_cfg;
    xSemaphoreGive(s_ssh_lock);

    char cfg_pk_type[48] = { 0 };
    uint8_t cfg_pk_blob[256];
    size_t cfg_pk_len = 0;
    bool has_pubkey = ssh_parse_authorized_key(
        local_cfg.pubkey, cfg_pk_type, sizeof(cfg_pk_type), cfg_pk_blob, sizeof(cfg_pk_blob), &cfg_pk_len);

    uint8_t *pkt = (uint8_t *)malloc(SSH_MAX_PKT_BYTES);
    if (pkt == NULL) goto cleanup;

    /* 3. Service request, userauth, and interactive PTY session loop */
    int auth_tries = 0;
    while (!s_ssh_stop_req && !s_ssh_close_sess_req) {
        /* Flush queued TX output from Core 1 AdminTUI when shell channel is open */
        if (conn.chan_open && s_ssh_connected) {
            uint8_t out_chunk[512];
            xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
            size_t n = ring_pop(&s_tx_ring, out_chunk, sizeof(out_chunk));
            xSemaphoreGive(s_ssh_lock);
            if (n > 0) {
                uint8_t *dpkt = (uint8_t *)malloc(n + 16u);
                if (dpkt != NULL) {
                    ssh_buf_t db;
                    ssh_buf_init(&db, dpkt, n + 16u);
                    ssh_buf_put_u8(&db, SSH_MSG_CHANNEL_DATA);
                    ssh_buf_put_u32(&db, conn.client_chan);
                    ssh_buf_put_str(&db, out_chunk, n);
                    bool sent = ssh_send_pkt(&conn, dpkt, db.len);
                    free(dpkt);
                    if (!sent) break;
                }
            }
        }

        /* Non-blocking check for incoming SSH packet */
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(client_fd, &rfds);
        struct timeval tv = { .tv_sec = 0, .tv_usec = 25000 };
        int sel = select(client_fd + 1, &rfds, NULL, NULL, &tv);
        if (sel < 0) break;
        if (sel == 0) continue;

        size_t plen = 0;
        if (!ssh_recv_pkt(&conn, pkt, SSH_MAX_PKT_BYTES, &plen, 5000) || plen == 0) {
            break;
        }
        uint8_t mtype = pkt[0];
        ssh_rdr_t rdr;
        ssh_rdr_init(&rdr, pkt + 1, plen - 1);

        if (mtype == SSH_MSG_DISCONNECT) {
            break;
        }
        if (mtype == SSH_MSG_IGNORE || mtype == SSH_MSG_DEBUG) {
            continue;
        }
        if (mtype == SSH_MSG_SERVICE_REQUEST) {
            const uint8_t *svc = NULL;
            size_t svcl = 0;
            if (ssh_rdr_get_str(&rdr, &svc, &svcl) && svcl == 12 && memcmp(svc, "ssh-userauth", 12) == 0) {
                uint8_t acc[32];
                ssh_buf_t ab;
                ssh_buf_init(&ab, acc, sizeof(acc));
                ssh_buf_put_u8(&ab, SSH_MSG_SERVICE_ACCEPT);
                ssh_buf_put_cstr(&ab, "ssh-userauth");
                if (!ssh_send_pkt(&conn, acc, ab.len)) break;
            }
            continue;
        }
        if (mtype == SSH_MSG_USERAUTH_REQUEST && !conn.authed) {
            const uint8_t *usr = NULL, *svc = NULL, *meth = NULL;
            size_t usrl = 0, svcl = 0, methl = 0;
            if (!ssh_rdr_get_str(&rdr, &usr, &usrl) ||
                !ssh_rdr_get_str(&rdr, &svc, &svcl) ||
                !ssh_rdr_get_str(&rdr, &meth, &methl)) {
                break;
            }
            bool user_ok = ssh_ct_eq(usr, usrl, local_cfg.username, strlen(local_cfg.username));
            bool auth_ok = false;

            if (user_ok && methl == 8 && memcmp(meth, "password", 8) == 0) {
                bool chg = false;
                const uint8_t *pw = NULL;
                size_t pwl = 0;
                if (ssh_rdr_get_bool(&rdr, &chg) && ssh_rdr_get_str(&rdr, &pw, &pwl) && !chg) {
                    if (local_cfg.password[0] != '\0' &&
                        ssh_ct_eq(pw, pwl, local_cfg.password, strlen(local_cfg.password))) {
                        auth_ok = true;
                    }
                }
            } else if (user_ok && has_pubkey && methl == 9 && memcmp(meth, "publickey", 9) == 0) {
                bool has_sig = false;
                const uint8_t *alg = NULL, *blob = NULL;
                size_t algl = 0, blobl = 0;
                if (ssh_rdr_get_bool(&rdr, &has_sig) &&
                    ssh_rdr_get_str(&rdr, &alg, &algl) &&
                    ssh_rdr_get_str(&rdr, &blob, &blobl) &&
                    ssh_ct_eq(alg, algl, cfg_pk_type, strlen(cfg_pk_type)) &&
                    ssh_ct_eq(blob, blobl, cfg_pk_blob, cfg_pk_len)) {
                    if (!has_sig) {
                        uint8_t pkok[384];
                        ssh_buf_t pb;
                        ssh_buf_init(&pb, pkok, sizeof(pkok));
                        ssh_buf_put_u8(&pb, SSH_MSG_USERAUTH_PK_OK);
                        ssh_buf_put_str(&pb, alg, algl);
                        ssh_buf_put_str(&pb, blob, blobl);
                        if (!ssh_send_pkt(&conn, pkok, pb.len)) break;
                        continue;
                    }
                    const uint8_t *sig = NULL;
                    size_t sigl = 0;
                    if (ssh_rdr_get_str(&rdr, &sig, &sigl)) {
                        uint8_t *sd = (uint8_t *)malloc(plen + 64u);
                        if (sd != NULL) {
                            ssh_buf_t sb;
                            ssh_buf_init(&sb, sd, plen + 64u);
                            ssh_buf_put_str(&sb, conn.session_id, 32u);
                            ssh_buf_put_u8(&sb, SSH_MSG_USERAUTH_REQUEST);
                            ssh_buf_put_str(&sb, usr, usrl);
                            ssh_buf_put_str(&sb, svc, svcl);
                            ssh_buf_put_cstr(&sb, "publickey");
                            ssh_buf_put_bool(&sb, true);
                            ssh_buf_put_str(&sb, alg, algl);
                            ssh_buf_put_str(&sb, blob, blobl);
                            if (!sb.overflow && verify_ecdsa_pubkey_sig(blob, blobl, sd, sb.len, sig, sigl)) {
                                auth_ok = true;
                            }
                            free(sd);
                        }
                    }
                }
            }

            if (auth_ok) {
                conn.authed = true;
                uint8_t okm = SSH_MSG_USERAUTH_SUCCESS;
                if (!ssh_send_pkt(&conn, &okm, 1u)) break;
                ESP_LOGW(TAG, "SSH admin authenticated from %s", peer);
            } else {
                if (!(methl == 4 && memcmp(meth, "none", 4) == 0)) {
                    s_auth_failures++;
                    auth_tries++;
                    vTaskDelay(pdMS_TO_TICKS(1000));
                }
                uint8_t fail[64];
                ssh_buf_t fb;
                ssh_buf_init(&fb, fail, sizeof(fail));
                ssh_buf_put_u8(&fb, SSH_MSG_USERAUTH_FAILURE);
                ssh_buf_put_cstr(&fb, has_pubkey ? "publickey,password" : "password");
                ssh_buf_put_bool(&fb, false);
                if (!ssh_send_pkt(&conn, fail, fb.len) || auth_tries >= 5) break;
            }
            continue;
        }
        if (!conn.authed) continue;

        if (mtype == SSH_MSG_CHANNEL_OPEN && !conn.chan_open) {
            const uint8_t *ctype = NULL;
            size_t ctypel = 0;
            uint32_t schan = 0, iwin = 0, maxp = 0;
            if (ssh_rdr_get_str(&rdr, &ctype, &ctypel) &&
                ssh_rdr_get_u32(&rdr, &schan) &&
                ssh_rdr_get_u32(&rdr, &iwin) &&
                ssh_rdr_get_u32(&rdr, &maxp)) {
                conn.chan_open = true;
                conn.client_chan = schan;
                conn.server_chan = 0;
                uint8_t conf[32];
                ssh_buf_t cb;
                ssh_buf_init(&cb, conf, sizeof(conf));
                ssh_buf_put_u8(&cb, SSH_MSG_CHANNEL_OPEN_CONFIRM);
                ssh_buf_put_u32(&cb, conn.client_chan);
                ssh_buf_put_u32(&cb, conn.server_chan);
                ssh_buf_put_u32(&cb, 65536u);
                ssh_buf_put_u32(&cb, 2048u);
                if (!ssh_send_pkt(&conn, conf, cb.len)) break;
            }
            continue;
        }
        if (mtype == SSH_MSG_CHANNEL_REQUEST && conn.chan_open) {
            uint32_t rchan = 0;
            const uint8_t *rtype = NULL;
            size_t rtypel = 0;
            bool want_reply = false;
            if (!ssh_rdr_get_u32(&rdr, &rchan) ||
                !ssh_rdr_get_str(&rdr, &rtype, &rtypel) ||
                !ssh_rdr_get_bool(&rdr, &want_reply)) {
                continue;
            }
            bool ok_req = false;
            if (rtypel == 7 && memcmp(rtype, "pty-req", 7) == 0) {
                const uint8_t *term = NULL;
                size_t terml = 0;
                uint32_t cols = 80, rows = 24;
                if (ssh_rdr_get_str(&rdr, &term, &terml) &&
                    ssh_rdr_get_u32(&rdr, &cols) &&
                    ssh_rdr_get_u32(&rdr, &rows)) {
                    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
                    s_win_cols = (cols >= 40 && cols <= 240) ? (uint16_t)cols : 80u;
                    s_win_rows = (rows >= 16 && rows <= 100) ? (uint16_t)rows : 24u;
                    xSemaphoreGive(s_ssh_lock);
                    ok_req = true;
                }
            } else if (rtypel == 13 && memcmp(rtype, "window-change", 13) == 0) {
                uint32_t cols = 80, rows = 24;
                if (ssh_rdr_get_u32(&rdr, &cols) && ssh_rdr_get_u32(&rdr, &rows)) {
                    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
                    s_win_cols = (cols >= 40 && cols <= 240) ? (uint16_t)cols : 80u;
                    s_win_rows = (rows >= 16 && rows <= 100) ? (uint16_t)rows : 24u;
                    xSemaphoreGive(s_ssh_lock);
                    ok_req = true;
                }
            } else if (rtypel == 5 && memcmp(rtype, "shell", 5) == 0) {
                xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
                ring_reset(&s_rx_ring);
                ring_reset(&s_tx_ring);
                strncpy(s_peer_ip, peer, sizeof(s_peer_ip) - 1u);
                s_ssh_connected = true;
                xSemaphoreGive(s_ssh_lock);
                ok_req = true;
            } else if (rtypel == 3 && memcmp(rtype, "env", 3) == 0) {
                ok_req = true;
            }
            if (want_reply) {
                uint8_t rsp[8];
                ssh_buf_t rb;
                ssh_buf_init(&rb, rsp, sizeof(rsp));
                ssh_buf_put_u8(&rb, ok_req ? SSH_MSG_CHANNEL_SUCCESS : SSH_MSG_CHANNEL_FAILURE);
                ssh_buf_put_u32(&rb, conn.client_chan);
                if (!ssh_send_pkt(&conn, rsp, rb.len)) break;
            }
            continue;
        }
        if (mtype == SSH_MSG_CHANNEL_DATA && conn.chan_open) {
            uint32_t rchan = 0;
            const uint8_t *data = NULL;
            size_t dlen = 0;
            if (ssh_rdr_get_u32(&rdr, &rchan) && ssh_rdr_get_str(&rdr, &data, &dlen) && dlen > 0) {
                xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
                (void)ring_push(&s_rx_ring, data, dlen);
                xSemaphoreGive(s_ssh_lock);
                /* Replenish client window */
                uint8_t wadj[12];
                ssh_buf_t wb;
                ssh_buf_init(&wb, wadj, sizeof(wadj));
                ssh_buf_put_u8(&wb, SSH_MSG_CHANNEL_WINDOW_ADJUST);
                ssh_buf_put_u32(&wb, conn.client_chan);
                ssh_buf_put_u32(&wb, (uint32_t)dlen);
                (void)ssh_send_pkt(&conn, wadj, wb.len);
            }
            continue;
        }
        if (mtype == SSH_MSG_CHANNEL_EOF || mtype == SSH_MSG_CHANNEL_CLOSE) {
            break;
        }
    }

    if (conn.chan_open && s_ssh_close_sess_req) {
        uint8_t cls[8];
        ssh_buf_t cb;
        ssh_buf_init(&cb, cls, sizeof(cls));
        ssh_buf_put_u8(&cb, SSH_MSG_CHANNEL_CLOSE);
        ssh_buf_put_u32(&cb, conn.client_chan);
        (void)ssh_send_pkt(&conn, cls, cb.len);
    }
    free(pkt);

cleanup:
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    s_ssh_connected = false;
    s_ssh_close_sess_req = false;
    s_peer_ip[0] = '\0';
    xSemaphoreGive(s_ssh_lock);
    mbedtls_aes_free(&conn.aes_rx);
    mbedtls_aes_free(&conn.aes_tx);
    close(client_fd);
}

static void ssh_server_task(void *arg) {
    (void)arg;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context drbg;
    mbedtls_pk_context host_pk;
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&drbg);
    mbedtls_pk_init(&host_pk);

    static const char *pers = "pylotos_sshd";
    if (mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy,
                              (const unsigned char *)pers, strlen(pers)) != 0 ||
        !load_or_create_hostkey(&host_pk, &drbg)) {
        ESP_LOGW(TAG, "SSH hostkey init failed");
        goto exit_task;
    }

    uint16_t port = s_cfg.port ? s_cfg.port : 22;
    int lfd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (lfd < 0) goto exit_task;
    int yes = 1;
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(lfd, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(lfd, 2) != 0) {
        ESP_LOGW(TAG, "SSH bind/listen failed on :%u", (unsigned)port);
        close(lfd);
        goto exit_task;
    }

    s_listen_fd = lfd;
    ESP_LOGW(TAG, "Native C SSHv2 server listening on :%u (Core %d)", (unsigned)port, PYLOT_NET_CORE_ID);

    while (!s_ssh_stop_req) {
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(lfd, &rfds);
        struct timeval tv = { .tv_sec = 0, .tv_usec = 250000 };
        int sel = select(lfd + 1, &rfds, NULL, NULL, &tv);
        if (sel <= 0) continue;

        struct sockaddr_in cli_addr;
        socklen_t cli_len = sizeof(cli_addr);
        int cfd = accept(lfd, (struct sockaddr *)&cli_addr, &cli_len);
        if (cfd < 0) continue;

        char peer[48] = { 0 };
        inet_ntoa_r(cli_addr.sin_addr, peer, sizeof(peer));
        handle_ssh_client(cfd, peer, &host_pk, &drbg);
    }

    close(lfd);
    s_listen_fd = -1;

exit_task:
    mbedtls_pk_free(&host_pk);
    mbedtls_ctr_drbg_free(&drbg);
    mbedtls_entropy_free(&entropy);
    s_ssh_task = NULL;
    vTaskDelete(NULL);
}

esp_err_t sys_ssh_start(const sys_ssh_cfg_t *cfg) {
    ensure_ssh_lock();
    if (cfg == NULL || !cfg->enabled) {
        return sys_ssh_stop();
    }
    bool need_restart = (s_ssh_task != NULL && s_cfg.port != cfg->port);
    if (need_restart) {
        (void)sys_ssh_stop();
    }
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    s_cfg = *cfg;
    if (s_cfg.port == 0) s_cfg.port = 22;
    if (s_cfg.username[0] == '\0') strcpy(s_cfg.username, "admin");
    xSemaphoreGive(s_ssh_lock);

    if (s_ssh_task == NULL) {
        size_t dma_free = heap_caps_get_free_size(MALLOC_CAP_DMA);
        size_t dma_blk = heap_caps_get_largest_free_block(MALLOC_CAP_DMA);
        if (dma_free < SSH_MIN_DMA_FREE_BYTES || dma_blk < SSH_MIN_DMA_BLOCK_BYTES) {
            ESP_LOGW(TAG,
                     "Skipping SSHv2 on :%u: low DMA RAM (free=%u, block=%u) - preserving Wi-Fi headroom",
                     (unsigned)s_cfg.port, (unsigned)dma_free, (unsigned)dma_blk);
            return ESP_ERR_NO_MEM;
        }
        s_ssh_stop_req = false;
        s_ssh_close_sess_req = false;
        BaseType_t ok = xTaskCreatePinnedToCore(
            ssh_server_task, "pylot_sshd", SSH_TASK_STACK, NULL, 4, &s_ssh_task, PYLOT_NET_CORE_ID);
        if (ok != pdPASS) {
            s_ssh_task = NULL;
            return ESP_ERR_NO_MEM;
        }
    }
    return ESP_OK;
}

esp_err_t sys_ssh_stop(void) {
    ensure_ssh_lock();
    s_ssh_stop_req = true;
    s_ssh_close_sess_req = true;
    for (int i = 0; i < 40 && s_ssh_task != NULL; ++i) {
        vTaskDelay(pdMS_TO_TICKS(25));
    }
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    s_cfg.enabled = false;
    s_ssh_connected = false;
    xSemaphoreGive(s_ssh_lock);
    return ESP_OK;
}

void sys_ssh_get_status(sys_ssh_status_t *out) {
    if (out == NULL) return;
    memset(out, 0, sizeof(*out));
    ensure_ssh_lock();
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    out->enabled = s_cfg.enabled;
    out->running = (s_ssh_task != NULL && s_listen_fd >= 0);
    out->port = s_cfg.port ? s_cfg.port : 22;
    out->connected = s_ssh_connected;
    strncpy(out->peer, s_peer_ip, sizeof(out->peer) - 1u);
    out->auth_failures = s_auth_failures;
    xSemaphoreGive(s_ssh_lock);
}

bool sys_ssh_is_connected(void) {
    return s_ssh_connected;
}

size_t sys_ssh_read(uint8_t *out, size_t max_len) {
    if (out == NULL || max_len == 0 || !s_ssh_connected) return 0u;
    ensure_ssh_lock();
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    size_t n = ring_pop(&s_rx_ring, out, max_len);
    xSemaphoreGive(s_ssh_lock);
    return n;
}

size_t sys_ssh_write(const uint8_t *data, size_t len) {
    if (data == NULL || len == 0 || !s_ssh_connected) return 0u;
    ensure_ssh_lock();
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    size_t n = ring_push(&s_tx_ring, data, len);
    xSemaphoreGive(s_ssh_lock);
    return n;
}

void sys_ssh_get_win_size(uint16_t *cols, uint16_t *rows) {
    ensure_ssh_lock();
    xSemaphoreTake(s_ssh_lock, portMAX_DELAY);
    if (cols != NULL) *cols = s_win_cols;
    if (rows != NULL) *rows = s_win_rows;
    xSemaphoreGive(s_ssh_lock);
}

void sys_ssh_close_session(void) {
    s_ssh_close_sess_req = true;
}
