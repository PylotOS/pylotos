/**
 * @file mod_sys_web.c
 * @brief MicroPython C module (`import sys_web`) bridging Core 1 Python UI to
 *        the native C dual-core HTTP (`:80`) / HTTPS (`:443`) WebServer and
 *        Let's Encrypt (ACME v2) auto-renewal engine running on Core 0.
 */

#include <string.h>

#include "py/obj.h"
#include "py/runtime.h"
#include "sys_web_internal.h"

static void dict_put(mp_obj_t dict, const char *key, mp_obj_t val) {
    mp_obj_dict_store(dict, mp_obj_new_str(key, strlen(key)), val);
}

static bool dict_get_str(mp_obj_t dict, const char *key, char *out, size_t cap) {
    mp_obj_t k = mp_obj_new_str(key, strlen(key));
    mp_map_elem_t *elem = mp_map_lookup(mp_obj_dict_get_map(dict), k, MP_MAP_LOOKUP);
    if (elem == NULL || elem->value == mp_const_none) {
        return false;
    }
    const char *s = mp_obj_str_get_str(elem->value);
    strncpy(out, s, cap - 1u);
    out[cap - 1u] = '\0';
    return true;
}

static bool dict_get_bool(mp_obj_t dict, const char *key, bool fallback) {
    mp_obj_t k = mp_obj_new_str(key, strlen(key));
    mp_map_elem_t *elem = mp_map_lookup(mp_obj_dict_get_map(dict), k, MP_MAP_LOOKUP);
    if (elem == NULL || elem->value == mp_const_none) {
        return fallback;
    }
    return mp_obj_is_true(elem->value);
}

static int dict_get_int(mp_obj_t dict, const char *key, int fallback) {
    mp_obj_t k = mp_obj_new_str(key, strlen(key));
    mp_map_elem_t *elem = mp_map_lookup(mp_obj_dict_get_map(dict), k, MP_MAP_LOOKUP);
    if (elem == NULL || elem->value == mp_const_none) {
        return fallback;
    }
    return mp_obj_get_int(elem->value);
}

static mp_obj_t sys_web_py_start(size_t n_args, const mp_obj_t *args) {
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
        cfg.http_enabled = dict_get_bool(args[0], "http_enabled", true);
        cfg.http_port = (uint16_t)dict_get_int(args[0], "http_port", 80);
        cfg.https_enabled = dict_get_bool(args[0], "https_enabled", false);
        cfg.https_port = (uint16_t)dict_get_int(args[0], "https_port", 443);
        cfg.redirect_https = dict_get_bool(args[0], "redirect_https", false);
        cfg.allow_self_signed = dict_get_bool(args[0], "allow_self_signed", true);
        (void)dict_get_str(args[0], "auth_token", cfg.auth_token, sizeof(cfg.auth_token));
    }
    esp_err_t err = sys_web_server_start(&cfg);
    return mp_obj_new_bool(err == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_start_obj, 0, 1, sys_web_py_start);

static mp_obj_t sys_web_py_stop(void) {
    sys_acme_stop();
    (void)sys_web_server_stop();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_stop_obj, sys_web_py_stop);

static mp_obj_t sys_web_py_status(void) {
    sys_web_status_t st;
    sys_web_server_get_status(&st);
    mp_obj_t d = mp_obj_new_dict(16);
    dict_put(d, "dual_core", mp_obj_new_bool(PYLOT_IS_DUAL_CORE != 0));
    dict_put(d, "net_core", MP_OBJ_NEW_SMALL_INT(PYLOT_NET_CORE_ID));
    dict_put(d, "http_running", mp_obj_new_bool(st.http_running));
    dict_put(d, "https_running", mp_obj_new_bool(st.https_running));
    dict_put(d, "http_port", MP_OBJ_NEW_SMALL_INT(st.http_port));
    dict_put(d, "https_port", MP_OBJ_NEW_SMALL_INT(st.https_port));
    dict_put(d, "admin_http_running", mp_obj_new_bool(st.admin_http_running));
    dict_put(d, "admin_https_running", mp_obj_new_bool(st.admin_https_running));
    dict_put(d, "admin_http_port", MP_OBJ_NEW_SMALL_INT(st.admin_http_port));
    dict_put(d, "admin_https_port", MP_OBJ_NEW_SMALL_INT(st.admin_https_port));
    dict_put(d, "has_cert", mp_obj_new_bool(st.has_cert));
    dict_put(d, "cert_self_signed", mp_obj_new_bool(st.cert_self_signed));
    dict_put(d, "cert_days_left", mp_obj_new_int(st.cert_days_left));
    dict_put(d, "cert_subject", mp_obj_new_str(st.cert_subject, strlen(st.cert_subject)));
    dict_put(d, "ui_rev", mp_obj_new_int_from_uint(st.ui_rev));
    dict_put(d, "req_count", mp_obj_new_int_from_uint(st.req_count));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_status_obj, sys_web_py_status);

static mp_obj_t sys_web_py_admin_start(size_t n_args, const mp_obj_t *args) {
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
        cfg.http_enabled = dict_get_bool(args[0], "http_enabled", true);
        cfg.http_port = (uint16_t)dict_get_int(args[0], "http_port", 8080);
        cfg.https_enabled = dict_get_bool(args[0], "https_enabled", false);
        cfg.https_port = (uint16_t)dict_get_int(args[0], "https_port", 8443);
        cfg.redirect_https = dict_get_bool(args[0], "redirect_https", false);
        cfg.allow_self_signed = dict_get_bool(args[0], "allow_self_signed", true);
    }
    return mp_obj_new_bool(sys_admin_server_start(&cfg) == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_admin_start_obj, 0, 1, sys_web_py_admin_start);

static mp_obj_t sys_web_py_admin_stop(void) {
    (void)sys_admin_server_stop();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_admin_stop_obj, sys_web_py_admin_stop);

static mp_obj_t sys_web_py_admin_poll_req(void) {
    sys_admin_rpc_req_t req;
    if (!sys_admin_poll_rpc(&req)) {
        return mp_const_none;
    }
    mp_obj_t items[5] = {
        mp_obj_new_int_from_uint(req.req_id),
        mp_obj_new_str(req.method, strlen(req.method)),
        mp_obj_new_str(req.path, strlen(req.path)),
        mp_obj_new_str(req.token, strlen(req.token)),
        mp_obj_new_str(req.body, strlen(req.body)),
    };
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_admin_poll_req_obj, sys_web_py_admin_poll_req);

static mp_obj_t sys_web_py_admin_reply(mp_obj_t rid_obj, mp_obj_t status_obj, mp_obj_t body_obj) {
    uint32_t rid = (uint32_t)mp_obj_get_int(rid_obj);
    int st = mp_obj_get_int(status_obj);
    mp_buffer_info_t bi;
    mp_get_buffer_raise(body_obj, &bi, MP_BUFFER_READ);
    return mp_obj_new_bool(sys_admin_reply_rpc(rid, st, (const char *)bi.buf, bi.len));
}
static MP_DEFINE_CONST_FUN_OBJ_3(sys_web_py_admin_reply_obj, sys_web_py_admin_reply);

static mp_obj_t sys_web_py_ssh_start(size_t n_args, const mp_obj_t *args) {
    sys_ssh_cfg_t scfg;
    memset(&scfg, 0, sizeof(scfg));
    scfg.enabled = true;
    scfg.port = 22;
    strcpy(scfg.username, "admin");
    if (n_args >= 1 && args[0] != mp_const_none) {
        if (!mp_obj_is_type(args[0], &mp_type_dict)) {
            mp_raise_TypeError(MP_ERROR_TEXT("ssh cfg must be a dict"));
        }
        scfg.enabled = dict_get_bool(args[0], "enabled", true);
        scfg.port = (uint16_t)dict_get_int(args[0], "port", 22);
        (void)dict_get_str(args[0], "username", scfg.username, sizeof(scfg.username));
        (void)dict_get_str(args[0], "password", scfg.password, sizeof(scfg.password));
        (void)dict_get_str(args[0], "pubkey", scfg.pubkey, sizeof(scfg.pubkey));
    }
    return mp_obj_new_bool(sys_ssh_start(&scfg) == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_ssh_start_obj, 0, 1, sys_web_py_ssh_start);

static mp_obj_t sys_web_py_ssh_stop(void) {
    (void)sys_ssh_stop();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_stop_obj, sys_web_py_ssh_stop);

static mp_obj_t sys_web_py_ssh_status(void) {
    sys_ssh_status_t st;
    sys_ssh_get_status(&st);
    mp_obj_t d = mp_obj_new_dict(6);
    dict_put(d, "enabled", mp_obj_new_bool(st.enabled));
    dict_put(d, "running", mp_obj_new_bool(st.running));
    dict_put(d, "port", MP_OBJ_NEW_SMALL_INT(st.port));
    dict_put(d, "connected", mp_obj_new_bool(st.connected));
    dict_put(d, "peer", mp_obj_new_str(st.peer, strlen(st.peer)));
    dict_put(d, "auth_failures", mp_obj_new_int_from_uint(st.auth_failures));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_status_obj, sys_web_py_ssh_status);

static mp_obj_t sys_web_py_ssh_connected(void) {
    return mp_obj_new_bool(sys_ssh_is_connected());
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_connected_obj, sys_web_py_ssh_connected);

static mp_obj_t sys_web_py_ssh_read(size_t n_args, const mp_obj_t *args) {
    size_t want = (n_args >= 1) ? (size_t)mp_obj_get_int(args[0]) : 64u;
    if (want > 256u) want = 256u;
    uint8_t buf[256];
    size_t n = sys_ssh_read(buf, want);
    return mp_obj_new_bytes(buf, n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_ssh_read_obj, 0, 1, sys_web_py_ssh_read);

static mp_obj_t sys_web_py_ssh_write(mp_obj_t data_obj) {
    mp_buffer_info_t bi;
    mp_get_buffer_raise(data_obj, &bi, MP_BUFFER_READ);
    size_t written = sys_ssh_write((const uint8_t *)bi.buf, bi.len);
    return mp_obj_new_int_from_uint(written);
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_web_py_ssh_write_obj, sys_web_py_ssh_write);

static mp_obj_t sys_web_py_ssh_win_size(void) {
    uint16_t cols = 80, rows = 24;
    sys_ssh_get_win_size(&cols, &rows);
    mp_obj_t items[2] = { MP_OBJ_NEW_SMALL_INT(cols), MP_OBJ_NEW_SMALL_INT(rows) };
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_win_size_obj, sys_web_py_ssh_win_size);

static mp_obj_t sys_web_py_ssh_close_session(void) {
    sys_ssh_close_session();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_ssh_close_session_obj, sys_web_py_ssh_close_session);

static mp_obj_t sys_web_py_publish_ui(mp_obj_t rev_obj, mp_obj_t payload_obj) {
    uint32_t rev = (uint32_t)mp_obj_get_int(rev_obj);
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(payload_obj, &bufinfo, MP_BUFFER_READ);
    esp_err_t err = sys_web_publish_ui_state(rev, (const char *)bufinfo.buf, bufinfo.len);
    return mp_obj_new_bool(err == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_web_py_publish_ui_obj, sys_web_py_publish_ui);

static mp_obj_t sys_web_py_poll_event(void) {
    char buf[PYLOT_UI_EVT_MAX_BYTES];
    if (!sys_web_poll_ui_event(buf, sizeof(buf))) {
        return mp_const_none;
    }
    return mp_obj_new_str(buf, strlen(buf));
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_poll_event_obj, sys_web_py_poll_event);

static mp_obj_t sys_web_py_generate_self_signed(size_t n_args, const mp_obj_t *args) {
    const char *cn = (n_args >= 1 && args[0] != mp_const_none) ? mp_obj_str_get_str(args[0]) : "pylotos.local";
    return mp_obj_new_bool(sys_web_generate_self_signed(cn) == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(sys_web_py_generate_self_signed_obj, 0, 1,
                                           sys_web_py_generate_self_signed);

static mp_obj_t sys_web_py_install_cert(mp_obj_t cert_obj, mp_obj_t key_obj) {
    mp_buffer_info_t cbuf, kbuf;
    mp_get_buffer_raise(cert_obj, &cbuf, MP_BUFFER_READ);
    mp_get_buffer_raise(key_obj, &kbuf, MP_BUFFER_READ);
    esp_err_t err = sys_web_install_cert_pem(
        (const char *)cbuf.buf, cbuf.len, (const char *)kbuf.buf, kbuf.len, false, true);
    return mp_obj_new_bool(err == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_2(sys_web_py_install_cert_obj, sys_web_py_install_cert);

static mp_obj_t sys_web_py_acme_configure(mp_obj_t cfg_obj) {
    if (!mp_obj_is_type(cfg_obj, &mp_type_dict)) {
        mp_raise_TypeError(MP_ERROR_TEXT("acme cfg must be a dict"));
    }
    sys_acme_cfg_t acfg;
    memset(&acfg, 0, sizeof(acfg));
    acfg.enabled = dict_get_bool(cfg_obj, "enabled", false);
    acfg.staging = dict_get_bool(cfg_obj, "staging", false);
    (void)dict_get_str(cfg_obj, "domain", acfg.domain, sizeof(acfg.domain));
    (void)dict_get_str(cfg_obj, "email", acfg.email, sizeof(acfg.email));
    if (!dict_get_str(cfg_obj, "challenge", acfg.challenge, sizeof(acfg.challenge))) {
        strcpy(acfg.challenge, "dns-01");
    }
    (void)dict_get_str(cfg_obj, "dns_provider", acfg.dns_provider, sizeof(acfg.dns_provider));
    (void)dict_get_str(cfg_obj, "dns_token", acfg.dns_token, sizeof(acfg.dns_token));
    (void)dict_get_str(cfg_obj, "dns_zone_id", acfg.dns_zone_id, sizeof(acfg.dns_zone_id));
    (void)dict_get_str(cfg_obj, "dns_webhook", acfg.dns_webhook, sizeof(acfg.dns_webhook));
    return mp_obj_new_bool(sys_acme_configure(&acfg) == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_1(sys_web_py_acme_configure_obj, sys_web_py_acme_configure);

static mp_obj_t sys_web_py_acme_renew_now(void) {
    return mp_obj_new_bool(sys_acme_trigger_renew() == ESP_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_0(sys_web_py_acme_renew_now_obj, sys_web_py_acme_renew_now);

static mp_obj_t sys_web_py_acme_status(void) {
    sys_acme_status_t st;
    sys_acme_get_status(&st);
    mp_obj_t d = mp_obj_new_dict(9);
    dict_put(d, "enabled", mp_obj_new_bool(st.enabled));
    dict_put(d, "running", mp_obj_new_bool(st.running));
    dict_put(d, "staging", mp_obj_new_bool(st.staging));
    dict_put(d, "state", mp_obj_new_str(st.state, strlen(st.state)));
    dict_put(d, "domain", mp_obj_new_str(st.domain, strlen(st.domain)));
    dict_put(d, "challenge", mp_obj_new_str(st.challenge, strlen(st.challenge)));
    dict_put(d, "dns_provider", mp_obj_new_str(st.dns_provider, strlen(st.dns_provider)));
    dict_put(d, "last_error", mp_obj_new_str(st.last_error, strlen(st.last_error)));
    dict_put(d, "days_left", mp_obj_new_int(st.days_left));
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
