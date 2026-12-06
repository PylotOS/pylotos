/**
 * @file mod_sys_web.c
 * @brief MicroPython C module (`import sys_web`) bridging Core 1 Python UI to
 *        the native C dual-core HTTP (`:80`) / HTTPS (`:443`) WebServer and
 *        Let's Encrypt (ACME v2) auto-renewal engine running on Core 0.
 */

#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#include "py/nlr.h"
#include "py/obj.h"
#include "py/runtime.h"
#include "sys_web_internal.h"

#ifndef PYLOTOS_MOD_WEB_UI
#define PYLOTOS_MOD_WEB_UI 1
#endif
#ifndef PYLOTOS_MOD_WEB_ADMIN
#define PYLOTOS_MOD_WEB_ADMIN 1
#endif
#ifndef PYLOTOS_MOD_ACME
#define PYLOTOS_MOD_ACME 1
#endif
#ifndef PYLOTOS_MOD_SSHD
#define PYLOTOS_MOD_SSHD 1
#endif

#if PYLOTOS_MOD_WEB_UI || PYLOTOS_MOD_WEB_ADMIN
#define PYLOT_HAS_HTTPD 1
#else
#define PYLOT_HAS_HTTPD 0
#endif

enum { DF_BOOL = 0, DF_U16, DF_I32, DF_U32, DF_STR };

typedef struct {
    const char *key;
    uint16_t off;
    uint16_t cap; /* sizeof(field) for DF_STR, 0 otherwise */
    uint8_t type;
} dict_field_t;

#define DF_B(st, fld)   { #fld, (uint16_t)offsetof(st, fld), 0u, DF_BOOL }
#define DF_U16F(st, fld){ #fld, (uint16_t)offsetof(st, fld), 0u, DF_U16 }
#define DF_I32F(st, fld){ #fld, (uint16_t)offsetof(st, fld), 0u, DF_I32 }
#define DF_U32F(st, fld){ #fld, (uint16_t)offsetof(st, fld), 0u, DF_U32 }
#define DF_S(st, fld)   { #fld, (uint16_t)offsetof(st, fld), (uint16_t)sizeof(((st *)0)->fld), DF_STR }

/* Compile-time proof that sys_admin_cfg_t shares identical prefix layout with sys_web_cfg_t */
_Static_assert(offsetof(sys_web_cfg_t, http_enabled) == offsetof(sys_admin_cfg_t, http_enabled), "cfg layout");
_Static_assert(offsetof(sys_web_cfg_t, http_port) == offsetof(sys_admin_cfg_t, http_port), "cfg layout");
_Static_assert(offsetof(sys_web_cfg_t, https_enabled) == offsetof(sys_admin_cfg_t, https_enabled), "cfg layout");
_Static_assert(offsetof(sys_web_cfg_t, https_port) == offsetof(sys_admin_cfg_t, https_port), "cfg layout");
_Static_assert(offsetof(sys_web_cfg_t, redirect_https) == offsetof(sys_admin_cfg_t, redirect_https), "cfg layout");
_Static_assert(offsetof(sys_web_cfg_t, allow_self_signed) == offsetof(sys_admin_cfg_t, allow_self_signed), "cfg layout");

static void dict_put(mp_obj_t dict, const char *key, mp_obj_t val) {
    mp_obj_dict_store(dict, mp_obj_new_str(key, strlen(key)), val);
}

static void dict_extract(mp_obj_t dict, void *dst, const dict_field_t *fields, size_t n) {
    mp_map_t *map = mp_obj_dict_get_map(dict);
    uint8_t *base = (uint8_t *)dst;
    for (size_t i = 0; i < n; ++i) {
        const dict_field_t *f = &fields[i];
        mp_obj_t k = mp_obj_new_str(f->key, strlen(f->key));
        mp_map_elem_t *elem = mp_map_lookup(map, k, MP_MAP_LOOKUP);
        if (elem == NULL || elem->value == mp_const_none) {
            continue;
        }
        uint8_t *ptr = base + f->off;
        if (f->type == DF_BOOL) {
            bool v = mp_obj_is_true(elem->value);
            memcpy(ptr, &v, sizeof(v));
        } else if (f->type == DF_U16) {
            uint16_t v = (uint16_t)mp_obj_get_int(elem->value);
            memcpy(ptr, &v, sizeof(v));
        } else if (f->type == DF_STR && f->cap > 0u) {
            const char *s = mp_obj_str_get_str(elem->value);
            strncpy((char *)ptr, s, (size_t)f->cap - 1u);
            ((char *)ptr)[f->cap - 1u] = '\0';
        }
    }
}

static void dict_pack(mp_obj_t dict, const void *src, const dict_field_t *fields, size_t n) {
    const uint8_t *base = (const uint8_t *)src;
    for (size_t i = 0; i < n; ++i) {
        const dict_field_t *f = &fields[i];
        const uint8_t *ptr = base + f->off;
        mp_obj_t val = mp_const_none;
        if (f->type == DF_BOOL) {
            bool v = false;
            memcpy(&v, ptr, sizeof(v));
            val = mp_obj_new_bool(v);
        } else if (f->type == DF_U16) {
            uint16_t v = 0;
            memcpy(&v, ptr, sizeof(v));
            val = MP_OBJ_NEW_SMALL_INT(v);
        } else if (f->type == DF_I32) {
            int32_t v = 0;
            memcpy(&v, ptr, sizeof(v));
            val = mp_obj_new_int(v);
        } else if (f->type == DF_U32) {
            uint32_t v = 0;
            memcpy(&v, ptr, sizeof(v));
            val = mp_obj_new_int_from_uint(v);
        } else if (f->type == DF_STR) {
            const char *s = (const char *)ptr;
            val = mp_obj_new_str(s, strlen(s));
        }
        dict_put(dict, f->key, val);
    }
}

#if PYLOT_HAS_HTTPD
static const dict_field_t k_web_cfg_fields[] = {
    DF_B(sys_web_cfg_t, http_enabled),
    DF_U16F(sys_web_cfg_t, http_port),
    DF_B(sys_web_cfg_t, https_enabled),
    DF_U16F(sys_web_cfg_t, https_port),
    DF_B(sys_web_cfg_t, redirect_https),
    DF_B(sys_web_cfg_t, allow_self_signed),
    DF_S(sys_web_cfg_t, auth_token),
};
#endif

static const dict_field_t k_web_status_fields[] = {
    DF_B(sys_web_status_t, http_running),
    DF_B(sys_web_status_t, https_running),
    DF_U16F(sys_web_status_t, http_port),
    DF_U16F(sys_web_status_t, https_port),
    DF_B(sys_web_status_t, admin_http_running),
    DF_B(sys_web_status_t, admin_https_running),
    DF_U16F(sys_web_status_t, admin_http_port),
    DF_U16F(sys_web_status_t, admin_https_port),
    DF_B(sys_web_status_t, has_cert),
    DF_B(sys_web_status_t, cert_self_signed),
    DF_I32F(sys_web_status_t, cert_days_left),
    DF_S(sys_web_status_t, cert_subject),
    DF_U32F(sys_web_status_t, ui_rev),
    DF_U32F(sys_web_status_t, req_count),
};

#if PYLOTOS_MOD_SSHD
static const dict_field_t k_ssh_cfg_fields[] = {
    DF_B(sys_ssh_cfg_t, enabled),
    DF_U16F(sys_ssh_cfg_t, port),
    DF_S(sys_ssh_cfg_t, username),
    DF_S(sys_ssh_cfg_t, password),
    DF_S(sys_ssh_cfg_t, pubkey),
};
#endif

static const dict_field_t k_ssh_status_fields[] = {
    DF_B(sys_ssh_status_t, enabled),
    DF_B(sys_ssh_status_t, running),
    DF_U16F(sys_ssh_status_t, port),
    DF_B(sys_ssh_status_t, connected),
    DF_S(sys_ssh_status_t, peer),
    DF_U32F(sys_ssh_status_t, auth_failures),
};

#if PYLOTOS_MOD_ACME
static const dict_field_t k_acme_cfg_fields[] = {
    DF_B(sys_acme_cfg_t, enabled),
    DF_B(sys_acme_cfg_t, staging),
    DF_S(sys_acme_cfg_t, domain),
    DF_S(sys_acme_cfg_t, email),
    DF_S(sys_acme_cfg_t, challenge),
    DF_S(sys_acme_cfg_t, dns_provider),
    DF_S(sys_acme_cfg_t, dns_token),
    DF_S(sys_acme_cfg_t, dns_zone_id),
    DF_S(sys_acme_cfg_t, dns_webhook),
};
#endif

static const dict_field_t k_acme_status_fields[] = {
    DF_B(sys_acme_status_t, enabled),
    DF_B(sys_acme_status_t, running),
    DF_B(sys_acme_status_t, staging),
    DF_S(sys_acme_status_t, state),
    DF_S(sys_acme_status_t, domain),
    DF_S(sys_acme_status_t, challenge),
    DF_S(sys_acme_status_t, dns_provider),
    DF_S(sys_acme_status_t, last_error),
    DF_I32F(sys_acme_status_t, days_left),
};

static mp_obj_t sys_web_py_start(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_MOD_WEB_UI
    sys_web_cfg_t cfg = {
        .http_enabled = true,
        .http_port = 80,
        .https_enabled = false,
        .https_port = 443,
        .redirect_https = false,
        .allow_self_signed = true,
        .auth_token = { 0 },
    };
    if (n_args >= 1 && args[0] != mp_const_none) {
        if (!mp_obj_is_type(args[0], &mp_type_dict)) {
            mp_raise_TypeError(MP_ERROR_TEXT("cfg must be a dict"));
        }
        dict_extract(args[0], &cfg, k_web_cfg_fields, MP_ARRAY_SIZE(k_web_cfg_fields));
    }
    return mp_obj_new_bool(sys_web_server_start(&cfg) == ESP_OK);
#else
    (void)n_args;
    (void)args;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_start_obj, 0, 1, sys_web_py_start);

static mp_obj_t sys_web_py_stop(void) {
#if PYLOTOS_MOD_ACME
    sys_acme_stop();
#endif
#if PYLOTOS_MOD_WEB_UI
    (void)sys_web_server_stop();
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_stop_obj, sys_web_py_stop);

static mp_obj_t sys_web_py_status(void) {
    sys_web_status_t st;
#if PYLOT_HAS_HTTPD
    sys_web_server_get_status(&st);
#else
    memset(&st, 0, sizeof(st));
    st.cert_days_left = -1;
#endif
    mp_obj_t d = mp_obj_new_dict(16);
    dict_put(d, "dual_core", mp_obj_new_bool(PYLOT_IS_DUAL_CORE != 0));
    dict_put(d, "net_core", MP_OBJ_NEW_SMALL_INT(PYLOT_NET_CORE_ID));
    dict_pack(d, &st, k_web_status_fields, MP_ARRAY_SIZE(k_web_status_fields));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_status_obj, sys_web_py_status);

static mp_obj_t sys_web_py_admin_start(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_MOD_WEB_ADMIN
    sys_admin_cfg_t cfg = {
        .http_enabled = true,
        .http_port = 8080,
        .https_enabled = false,
        .https_port = 8443,
        .redirect_https = false,
        .allow_self_signed = true,
    };
    if (n_args >= 1 && args[0] != mp_const_none) {
        if (!mp_obj_is_type(args[0], &mp_type_dict)) {
            mp_raise_TypeError(MP_ERROR_TEXT("admin cfg must be a dict"));
        }
        dict_extract(args[0], &cfg, k_web_cfg_fields, 6u);
    }
    return mp_obj_new_bool(sys_admin_server_start(&cfg) == ESP_OK);
#else
    (void)n_args;
    (void)args;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_admin_start_obj, 0, 1, sys_web_py_admin_start);

static mp_obj_t sys_web_py_admin_stop(void) {
#if PYLOTOS_MOD_WEB_ADMIN
    (void)sys_admin_server_stop();
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_admin_stop_obj, sys_web_py_admin_stop);

static mp_obj_t sys_web_py_admin_poll_req(void) {
#if PYLOTOS_MOD_WEB_ADMIN
    sys_admin_rpc_req_t *req = sys_admin_take_rpc();
    if (req == NULL) {
        return mp_const_none;
    }
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t items[5] = {
            mp_obj_new_int_from_uint(req->req_id),
            mp_obj_new_str(req->method, strlen(req->method)),
            mp_obj_new_str(req->path, strlen(req->path)),
            mp_obj_new_str(req->token, strlen(req->token)),
            mp_obj_new_str(req->body, req->body_len),
        };
        mp_obj_t tup = mp_obj_new_tuple(5, items);
        nlr_pop();
        free(req);
        return tup;
    } else {
        free(req);
        nlr_jump(nlr.ret_val);
    }
#else
    return mp_const_none;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_admin_poll_req_obj, sys_web_py_admin_poll_req);

static mp_obj_t sys_web_py_admin_reply(mp_obj_t rid_obj, mp_obj_t status_obj, mp_obj_t body_obj) {
#if PYLOTOS_MOD_WEB_ADMIN
    uint32_t rid = (uint32_t)mp_obj_get_int(rid_obj);
    int st = mp_obj_get_int(status_obj);
    mp_buffer_info_t bi;
    mp_get_buffer_raise(body_obj, &bi, MP_BUFFER_READ);
    return mp_obj_new_bool(sys_admin_reply_rpc(rid, st, (const char *)bi.buf, bi.len));
#else
    (void)rid_obj;
    (void)status_obj;
    (void)body_obj;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_3(sys_web_py_admin_reply_obj, sys_web_py_admin_reply);

static mp_obj_t sys_web_py_ssh_start(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_MOD_SSHD
    sys_ssh_cfg_t scfg;
    memset(&scfg, 0, sizeof(scfg));
    scfg.enabled = true;
    scfg.port = 22;
    strcpy(scfg.username, "admin");
    if (n_args >= 1 && args[0] != mp_const_none) {
        if (!mp_obj_is_type(args[0], &mp_type_dict)) {
            mp_raise_TypeError(MP_ERROR_TEXT("ssh cfg must be a dict"));
        }
        dict_extract(args[0], &scfg, k_ssh_cfg_fields, MP_ARRAY_SIZE(k_ssh_cfg_fields));
    }
    return mp_obj_new_bool(sys_ssh_start(&scfg) == ESP_OK);
#else
    (void)n_args;
    (void)args;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_ssh_start_obj, 0, 1, sys_web_py_ssh_start);

static mp_obj_t sys_web_py_ssh_stop(void) {
#if PYLOTOS_MOD_SSHD
    (void)sys_ssh_stop();
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_stop_obj, sys_web_py_ssh_stop);

static mp_obj_t sys_web_py_ssh_status(void) {
    sys_ssh_status_t st;
#if PYLOTOS_MOD_SSHD
    sys_ssh_get_status(&st);
#else
    memset(&st, 0, sizeof(st));
#endif
    mp_obj_t d = mp_obj_new_dict(6);
    dict_pack(d, &st, k_ssh_status_fields, MP_ARRAY_SIZE(k_ssh_status_fields));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_status_obj, sys_web_py_ssh_status);

static mp_obj_t sys_web_py_ssh_connected(void) {
#if PYLOTOS_MOD_SSHD
    return mp_obj_new_bool(sys_ssh_is_connected());
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_connected_obj, sys_web_py_ssh_connected);

static mp_obj_t sys_web_py_ssh_read(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_MOD_SSHD
    size_t want = (n_args >= 1) ? (size_t)mp_obj_get_int(args[0]) : 64u;
    if (want > 256u) want = 256u;
    uint8_t buf[256];
    size_t n = sys_ssh_read(buf, want);
    return mp_obj_new_bytes(buf, n);
#else
    (void)n_args;
    (void)args;
    return mp_const_empty_bytes;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_ssh_read_obj, 0, 1, sys_web_py_ssh_read);

static mp_obj_t sys_web_py_ssh_write(mp_obj_t data_obj) {
#if PYLOTOS_MOD_SSHD
    mp_buffer_info_t bi;
    mp_get_buffer_raise(data_obj, &bi, MP_BUFFER_READ);
    size_t written = sys_ssh_write((const uint8_t *)bi.buf, bi.len);
    return mp_obj_new_int_from_uint(written);
#else
    (void)data_obj;
    return MP_OBJ_NEW_SMALL_INT(0);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_web_py_ssh_write_obj, sys_web_py_ssh_write);

static mp_obj_t sys_web_py_ssh_win_size(void) {
    uint16_t cols = 80, rows = 24;
#if PYLOTOS_MOD_SSHD
    sys_ssh_get_win_size(&cols, &rows);
#endif
    mp_obj_t items[2] = { MP_OBJ_NEW_SMALL_INT(cols), MP_OBJ_NEW_SMALL_INT(rows) };
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_win_size_obj, sys_web_py_ssh_win_size);

static mp_obj_t sys_web_py_ssh_close_session(void) {
#if PYLOTOS_MOD_SSHD
    sys_ssh_close_session();
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_close_session_obj, sys_web_py_ssh_close_session);

static mp_obj_t sys_web_py_publish_ui(mp_obj_t rev_obj, mp_obj_t payload_obj) {
#if PYLOTOS_MOD_WEB_UI
    uint32_t rev = (uint32_t)mp_obj_get_int(rev_obj);
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(payload_obj, &bufinfo, MP_BUFFER_READ);
    esp_err_t err = sys_web_publish_ui_state(rev, (const char *)bufinfo.buf, bufinfo.len);
    return mp_obj_new_bool(err == ESP_OK);
#else
    (void)rev_obj;
    (void)payload_obj;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_web_py_publish_ui_obj, sys_web_py_publish_ui);

static mp_obj_t sys_web_py_poll_event(void) {
#if PYLOTOS_MOD_WEB_UI
    char buf[PYLOT_UI_EVT_MAX_BYTES];
    if (!sys_web_poll_ui_event(buf, sizeof(buf))) {
        return mp_const_none;
    }
    return mp_obj_new_str(buf, strlen(buf));
#else
    return mp_const_none;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_poll_event_obj, sys_web_py_poll_event);

static mp_obj_t sys_web_py_generate_self_signed(size_t n_args, const mp_obj_t *args) {
#if PYLOT_HAS_HTTPD
    const char *cn = (n_args >= 1 && args[0] != mp_const_none) ? mp_obj_str_get_str(args[0]) : "pylotos.local";
    return mp_obj_new_bool(sys_web_generate_self_signed(cn) == ESP_OK);
#else
    (void)n_args;
    (void)args;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_generate_self_signed_obj, 0, 1,
                                           sys_web_py_generate_self_signed);

static mp_obj_t sys_web_py_install_cert(mp_obj_t cert_obj, mp_obj_t key_obj) {
#if PYLOT_HAS_HTTPD
    mp_buffer_info_t cbuf, kbuf;
    mp_get_buffer_raise(cert_obj, &cbuf, MP_BUFFER_READ);
    mp_get_buffer_raise(key_obj, &kbuf, MP_BUFFER_READ);
    esp_err_t err = sys_web_install_cert_pem(
        (const char *)cbuf.buf, cbuf.len, (const char *)kbuf.buf, kbuf.len, false, true);
    return mp_obj_new_bool(err == ESP_OK);
#else
    (void)cert_obj;
    (void)key_obj;
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_web_py_install_cert_obj, sys_web_py_install_cert);

static mp_obj_t sys_web_py_acme_configure(mp_obj_t cfg_obj) {
    if (!mp_obj_is_type(cfg_obj, &mp_type_dict)) {
        mp_raise_TypeError(MP_ERROR_TEXT("acme cfg must be a dict"));
    }
#if PYLOTOS_MOD_ACME
    sys_acme_cfg_t acfg;
    memset(&acfg, 0, sizeof(acfg));
    strcpy(acfg.challenge, "dns-01");
    dict_extract(cfg_obj, &acfg, k_acme_cfg_fields, MP_ARRAY_SIZE(k_acme_cfg_fields));
    return mp_obj_new_bool(sys_acme_configure(&acfg) == ESP_OK);
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_web_py_acme_configure_obj, sys_web_py_acme_configure);

static mp_obj_t sys_web_py_acme_renew_now(void) {
#if PYLOTOS_MOD_ACME
    return mp_obj_new_bool(sys_acme_trigger_renew() == ESP_OK);
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_acme_renew_now_obj, sys_web_py_acme_renew_now);

static mp_obj_t sys_web_py_acme_status(void) {
    sys_acme_status_t st;
#if PYLOTOS_MOD_ACME
    sys_acme_get_status(&st);
#else
    memset(&st, 0, sizeof(st));
    strcpy(st.state, "disabled");
    st.days_left = -1;
#endif
    mp_obj_t d = mp_obj_new_dict(9);
    dict_pack(d, &st, k_acme_status_fields, MP_ARRAY_SIZE(k_acme_status_fields));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_acme_status_obj, sys_web_py_acme_status);

static const mp_rom_map_elem_t sys_web_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),              MP_ROM_QSTR(MP_QSTR_sys_web) },
    { MP_ROM_QSTR(MP_QSTR_start),                 MP_ROM_PTR(&sys_web_py_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop),                  MP_ROM_PTR(&sys_web_py_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_status),                MP_ROM_PTR(&sys_web_py_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_admin_start),           MP_ROM_PTR(&sys_web_py_admin_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_admin_stop),            MP_ROM_PTR(&sys_web_py_admin_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_admin_poll_req),        MP_ROM_PTR(&sys_web_py_admin_poll_req_obj) },
    { MP_ROM_QSTR(MP_QSTR_admin_reply),           MP_ROM_PTR(&sys_web_py_admin_reply_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_start),             MP_ROM_PTR(&sys_web_py_ssh_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_stop),              MP_ROM_PTR(&sys_web_py_ssh_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_status),            MP_ROM_PTR(&sys_web_py_ssh_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_connected),         MP_ROM_PTR(&sys_web_py_ssh_connected_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_read),              MP_ROM_PTR(&sys_web_py_ssh_read_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_write),             MP_ROM_PTR(&sys_web_py_ssh_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_win_size),          MP_ROM_PTR(&sys_web_py_ssh_win_size_obj) },
    { MP_ROM_QSTR(MP_QSTR_ssh_close_session),     MP_ROM_PTR(&sys_web_py_ssh_close_session_obj) },
    { MP_ROM_QSTR(MP_QSTR_publish_ui),            MP_ROM_PTR(&sys_web_py_publish_ui_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll_event),            MP_ROM_PTR(&sys_web_py_poll_event_obj) },
    { MP_ROM_QSTR(MP_QSTR_generate_self_signed),  MP_ROM_PTR(&sys_web_py_generate_self_signed_obj) },
    { MP_ROM_QSTR(MP_QSTR_install_cert),          MP_ROM_PTR(&sys_web_py_install_cert_obj) },
    { MP_ROM_QSTR(MP_QSTR_acme_configure),        MP_ROM_PTR(&sys_web_py_acme_configure_obj) },
    { MP_ROM_QSTR(MP_QSTR_acme_renew_now),        MP_ROM_PTR(&sys_web_py_acme_renew_now_obj) },
    { MP_ROM_QSTR(MP_QSTR_acme_status),           MP_ROM_PTR(&sys_web_py_acme_status_obj) },
};
static MP_DEFINE_CONST_DICT(sys_web_module_globals, sys_web_module_globals_table);

const mp_obj_module_t mp_module_sys_web = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&sys_web_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_sys_web, mp_module_sys_web);
