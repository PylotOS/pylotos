/**
 * @file mod_hal_wireless.c
 * @brief MicroPython C bindings for PylotOS Wireless C HAL (`hal.net`, `hal.ble`, `hal.espnow`,
 *        `hal.rf`, `hal.nfc`, `hal.ir`, `hal.gnss`, `hal.ieee802154`), Core 0 DMA I2S audio,
 *        ULP coprocessor, USB OTG info, and CAN/TWAI.
 *
 * Strictly obeys the 3-layer boundary:
 * - Zero hardware register access here; delegates to `drivers/wireless/`, `drivers/audio/`,
 *   `drivers/ulp/`, and `drivers/bus/`.
 * - Uses `mp_stream_p_t` (`MP_STREAM_POLL`) + `mp_hal_wake_main_task_from_isr()` so `asyncio`
 *   wakes with zero GC heap allocations.
 * - Zero-copy Buffer Protocol (`mp_get_buffer_raise`) on every `recv_into` / `write` call.
 */

#include <stdint.h>
#include <string.h>

#include "esp_timer.h"
#include "hal_audio.h"
#include "hal_board.h"
#include "hal_can.h"
#include "hal_ulp.h"
#include "hal_wireless.h"
#include "py/misc.h"
#include "py/mperrno.h"
#include "py/mphal.h"
#include "py/obj.h"
#include "py/runtime.h"
#include "py/stream.h"
#include "sdkconfig.h"

#if (defined(PYLOTOS_ENABLE_RF_SX1262) && PYLOTOS_ENABLE_RF_SX1262) || \
    (defined(PYLOTOS_ENABLE_RF_CC1101) && PYLOTOS_ENABLE_RF_CC1101)
#define PYLOTOS_HAS_RF 1
#else
#define PYLOTOS_HAS_RF 0
#endif

#if defined(PYLOTOS_ENABLE_NFC) && PYLOTOS_ENABLE_NFC
#define PYLOTOS_HAS_NFC 1
#else
#define PYLOTOS_HAS_NFC 0
#endif

#if defined(PYLOTOS_ENABLE_GNSS) && PYLOTOS_ENABLE_GNSS
#define PYLOTOS_HAS_GNSS 1
#else
#define PYLOTOS_HAS_GNSS 0
#endif

#if defined(PYLOTOS_ENABLE_AUDIO_STREAM) && PYLOTOS_ENABLE_AUDIO_STREAM
#define PYLOTOS_HAS_AUDIO_STREAM 1
#else
#define PYLOTOS_HAS_AUDIO_STREAM 0
#endif

#if defined(PYLOTOS_ENABLE_ULP) && PYLOTOS_ENABLE_ULP
#define PYLOTOS_HAS_ULP 1
#else
#define PYLOTOS_HAS_ULP 0
#endif

#if defined(PYLOTOS_ENABLE_CAN) && PYLOTOS_ENABLE_CAN
#define PYLOTOS_HAS_LEGACY_CAN 1
#else
#define PYLOTOS_HAS_LEGACY_CAN 0
#endif

extern mp_obj_t hal_str(const char *s);
extern void hal_dict_put_cstr(mp_obj_t d, const char *k, mp_obj_t v);

/* Implement weak platform wakeup hook called from C HAL ISR / FreeRTOS callbacks */
void hal_wireless_platform_wake(bool from_isr) {
    if (from_isr) {
        mp_hal_wake_main_task_from_isr();
    } else {
        mp_hal_wake_main_task();
    }
}

/* Shared deterministic `esp_err_t` / `hal_werr_t` -> MicroPython exception mapping */
void hal_check_err(esp_err_t err) {
    if (err == ESP_OK) {
        return;
    }
    switch (err) {
        case ESP_ERR_INVALID_ARG:
            mp_raise_ValueError(MP_ERROR_TEXT("invalid HAL argument"));
        case ESP_ERR_TIMEOUT:
            mp_raise_OSError(MP_ETIMEDOUT);
        case HAL_ERR_PIN_CONFLICT:
        case ESP_ERR_INVALID_STATE:
            mp_raise_OSError(MP_EBUSY);
        case ESP_ERR_NOT_FOUND:
            mp_raise_OSError(MP_ENODEV);
        case ESP_ERR_NOT_SUPPORTED:
            mp_raise_OSError(MP_EOPNOTSUPP);
        case ESP_ERR_NO_MEM:
            mp_raise_OSError(MP_ENOMEM);
        case HAL_ERR_REGULATORY:
            mp_raise_OSError(MP_EPERM);
        default:
            mp_raise_OSError(MP_EIO);
    }
}

/* Shared compile-time stub objects reused across disabled wireless/wired sub-objects */
static mp_obj_t hal_stub_notsup_var(size_t n_args, const mp_obj_t *args) {
    (void)n_args; (void)args;
    mp_raise_OSError(MP_EOPNOTSUPP);
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_stub_notsup_obj, 0, 8, hal_stub_notsup_var);

static mp_obj_t hal_stub_notsup_kw(size_t n_args, const mp_obj_t *pos, mp_map_t *kw) {
    (void)n_args; (void)pos; (void)kw;
    mp_raise_OSError(MP_EOPNOTSUPP);
}
MP_DEFINE_CONST_FUN_OBJ_KW(hal_stub_notsup_kw_obj, 0, hal_stub_notsup_kw);

static mp_obj_t hal_stub_enodev_var(size_t n_args, const mp_obj_t *args) {
    (void)n_args; (void)args;
    mp_raise_OSError(MP_ENODEV);
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_stub_enodev_obj, 0, 8, hal_stub_enodev_var);

static mp_obj_t hal_stub_eio_var(size_t n_args, const mp_obj_t *args) {
    (void)n_args; (void)args;
    mp_raise_OSError(MP_EIO);
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_stub_eio_obj, 0, 4, hal_stub_eio_var);

static mp_obj_t hal_stub_true_0(void) {
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_stub_true_0_obj, hal_stub_true_0);

static mp_obj_t hal_stub_zero_var(size_t n_args, const mp_obj_t *args) {
    (void)n_args; (void)args;
    return MP_OBJ_NEW_SMALL_INT(0);
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_stub_zero_obj, 0, 4, hal_stub_zero_var);

#define dict_set_str hal_dict_put_cstr

/* --------------------------------------------------------------------------
 * Pollable C Stream Handle (`MP_STREAM_POLL`) for Zero-Alloc `asyncio` Wakeup
 * -------------------------------------------------------------------------- */

typedef struct {
    mp_obj_base_t base;
    hal_wdev_t *dev;
    hal_wdev_class_t wclass;
} hal_wstream_obj_t;

static mp_uint_t wstream_ioctl(mp_obj_t self_in, mp_uint_t request, uintptr_t arg, int *errcode) {
    hal_wstream_obj_t *self = MP_OBJ_TO_PTR(self_in);
    if (request == MP_STREAM_POLL) {
        mp_uint_t ret = 0;
        hal_wdev_t *dev = self->dev;
        if (!dev || !dev->active) {
            return (arg & MP_STREAM_POLL_HUP) ? MP_STREAM_POLL_HUP : 0;
        }
        if (dev->wclass == HAL_WCLASS_RF && dev->ops) {
            const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
            if (ops->poll_service) {
                (void)ops->poll_service(dev);
            }
        }
        uint32_t pf = dev->poll_flags;
        if ((arg & MP_STREAM_POLL_RD) && ((pf & MP_STREAM_POLL_RD) || hal_wring_count(&dev->rx_ring) > 0)) {
            ret |= MP_STREAM_POLL_RD;
        }
        if ((arg & MP_STREAM_POLL_WR) && (pf & MP_STREAM_POLL_WR)) {
            ret |= MP_STREAM_POLL_WR;
        }
        return ret;
    }
    *errcode = MP_EINVAL;
    return MP_STREAM_ERROR;
}

static mp_uint_t wstream_read(mp_obj_t self_in, void *buf, mp_uint_t size, int *errcode) {
    hal_wstream_obj_t *self = MP_OBJ_TO_PTR(self_in);
    if (!self->dev || !self->dev->active) {
        *errcode = MP_ENODEV;
        return MP_STREAM_ERROR;
    }
    int32_t n = hal_wring_pop_into(&self->dev->rx_ring, (uint8_t *)buf, size, NULL);
    if (n < 0) {
        *errcode = MP_EAGAIN;
        return MP_STREAM_ERROR;
    }
    if (hal_wring_count(&self->dev->rx_ring) == 0) {
        __sync_fetch_and_and(&self->dev->poll_flags, ~MP_STREAM_POLL_RD);
    }
    return (mp_uint_t)n;
}

static mp_obj_t wstream_del(mp_obj_t self_in) {
    hal_wstream_obj_t *self = MP_OBJ_TO_PTR(self_in);
    self->dev = NULL;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(wstream_del_obj, wstream_del);

static const mp_rom_map_elem_t wstream_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&wstream_del_obj) },
};
static MP_DEFINE_CONST_DICT(wstream_locals_dict, wstream_locals_table);

static const mp_stream_p_t wstream_p = {
    .read = wstream_read,
    .ioctl = wstream_ioctl,
};

MP_DEFINE_CONST_OBJ_TYPE(
    hal_wstream_type,
    MP_QSTR_WirelessStream,
    MP_TYPE_FLAG_NONE,
    protocol, &wstream_p,
    locals_dict, &wstream_locals_dict
);

static mp_obj_t make_wstream(hal_wdev_t *dev, hal_wdev_class_t wclass) {
    if (!dev || !dev->active) {
        mp_raise_OSError(MP_ENODEV);
    }
    hal_wstream_obj_t *o = mp_obj_malloc_with_finaliser(hal_wstream_obj_t, &hal_wstream_type);
    o->dev = dev;
    o->wclass = wclass;
    return MP_OBJ_FROM_PTR(o);
}

static mp_obj_t build_ring_stats(const hal_wdev_t *dev) {
    mp_obj_t d = mp_obj_new_dict(5);
    dict_set_str(d, "active", mp_obj_new_bool(dev && dev->active));
    dict_set_str(d, "tx_count", mp_obj_new_int_from_uint(dev ? dev->tx_count : 0));
    dict_set_str(d, "rx_total", mp_obj_new_int_from_uint(dev ? dev->rx_ring.rx_total : 0));
    dict_set_str(d, "rx_dropped", mp_obj_new_int_from_uint(dev ? dev->rx_ring.rx_dropped : 0));
    dict_set_str(d, "queued", mp_obj_new_int_from_uint(dev ? hal_wring_count(&dev->rx_ring) : 0));
    return d;
}

/* --------------------------------------------------------------------------
 * 1. `hal.net` — Coexistence & Wi-Fi 6 iTWT
 * -------------------------------------------------------------------------- */

static mp_obj_t net_coex(mp_obj_t pref_obj) {
    const char *s = mp_obj_str_get_str(pref_obj);
    int p = 0;
    if (strcmp(s, "wifi") == 0) p = 1;
    else if (strcmp(s, "ble") == 0 || strcmp(s, "bt") == 0) p = 2;
    hal_check_err(hal_net_set_coex_preference(p));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_1(net_coex_obj, net_coex);

static mp_obj_t net_twt(size_t n_args, const mp_obj_t *args) {
    bool en = mp_obj_is_true(args[0]);
    uint16_t wake_ms = (n_args >= 2) ? (uint16_t)mp_obj_get_int(args[1]) : 1000;
    uint8_t min_ms = (n_args >= 3) ? (uint8_t)mp_obj_get_int(args[2]) : 10;
    hal_check_err(hal_net_configure_twt(en, wake_ms, min_ms));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(net_twt_obj, 1, 3, net_twt);

static mp_obj_t net_status(void) {
    mp_obj_t d = mp_obj_new_dict(3);
    dict_set_str(d, "owner", mp_obj_new_str("os", 2));
#if CONFIG_SOC_WIFI_HE_SUPPORT
    dict_set_str(d, "wifi6_twt", mp_const_true);
#else
    dict_set_str(d, "wifi6_twt", mp_const_false);
#endif
#if CONFIG_ESP_COEX_SW_COEXIST_ENABLE
    dict_set_str(d, "coex", mp_const_true);
#else
    dict_set_str(d, "coex", mp_const_false);
#endif
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(net_status_obj, net_status);

extern const mp_obj_fun_builtin_var_t hal_net_attach_eth_obj;
extern const mp_obj_fun_builtin_fixed_t hal_net_detach_eth_obj;
extern const mp_obj_fun_builtin_fixed_t hal_net_attach_usb_ncm_obj;
extern const mp_obj_fun_builtin_fixed_t hal_net_set_priority_obj;
extern const mp_obj_fun_builtin_fixed_t hal_net_set_bridge_ifaces_obj;
extern const mp_obj_fun_builtin_var_t hal_net_set_static_ip_obj;
extern const mp_obj_fun_builtin_fixed_t hal_net_interfaces_obj;
extern const mp_obj_fun_builtin_fixed_t hal_net_active_route_obj;

static const mp_rom_map_elem_t hal_net_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),          MP_ROM_QSTR(MP_QSTR_net) },
    { MP_ROM_QSTR(MP_QSTR_coex),              MP_ROM_PTR(&net_coex_obj) },
    { MP_ROM_QSTR(MP_QSTR_twt),               MP_ROM_PTR(&net_twt_obj) },
    { MP_ROM_QSTR(MP_QSTR_status),            MP_ROM_PTR(&net_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_attach_eth),        MP_ROM_PTR(&hal_net_attach_eth_obj) },
    { MP_ROM_QSTR(MP_QSTR_detach_eth),        MP_ROM_PTR(&hal_net_detach_eth_obj) },
    { MP_ROM_QSTR(MP_QSTR_attach_usb_ncm),    MP_ROM_PTR(&hal_net_attach_usb_ncm_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_priority),      MP_ROM_PTR(&hal_net_set_priority_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_bridge_ifaces), MP_ROM_PTR(&hal_net_set_bridge_ifaces_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_static_ip),     MP_ROM_PTR(&hal_net_set_static_ip_obj) },
    { MP_ROM_QSTR(MP_QSTR_interfaces),        MP_ROM_PTR(&hal_net_interfaces_obj) },
    { MP_ROM_QSTR(MP_QSTR_active_route),      MP_ROM_PTR(&hal_net_active_route_obj) },
};
static MP_DEFINE_CONST_DICT(hal_net_dict, hal_net_globals);
const mp_obj_module_t hal_submod_net = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_net_dict,
};

/* --------------------------------------------------------------------------
 * 2. `hal.ble` — NimBLE 4.2/5.3 Coded PHY (Long Range)
 * -------------------------------------------------------------------------- */

static mp_obj_t ble_coded_phy(size_t n_args, const mp_obj_t *args) {
    bool en = mp_obj_is_true(args[0]);
    bool s8 = (n_args >= 2) ? mp_obj_is_true(args[1]) : true;
    hal_check_err(hal_ble_set_coded_phy(en, s8));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(ble_coded_phy_obj, 1, 2, ble_coded_phy);

static mp_obj_t ble_status(void) {
    mp_obj_t d = mp_obj_new_dict(3);
    dict_set_str(d, "stack", mp_obj_new_str("nimble", 6));
    dict_set_str(d, "coded_phy", mp_obj_new_bool(hal_ble_coded_phy_enabled()));
#if CONFIG_BT_NIMBLE_ENABLED
    dict_set_str(d, "enabled", mp_const_true);
#else
    dict_set_str(d, "enabled", mp_const_false);
#endif
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(ble_status_obj, ble_status);

static const mp_rom_map_elem_t hal_ble_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),  MP_ROM_QSTR(MP_QSTR_ble) },
    { MP_ROM_QSTR(MP_QSTR_coded_phy), MP_ROM_PTR(&ble_coded_phy_obj) },
    { MP_ROM_QSTR(MP_QSTR_status),    MP_ROM_PTR(&ble_status_obj) },
};
static MP_DEFINE_CONST_DICT(hal_ble_dict, hal_ble_globals);
const mp_obj_module_t hal_submod_ble = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_ble_dict,
};

/* --------------------------------------------------------------------------
 * 3. `hal.espnow` — Zero-copy ESP-NOW v1/v2
 * -------------------------------------------------------------------------- */

static mp_obj_t espnow_open_py(void) {
    hal_check_err(hal_espnow_open(HAL_OWNER_APP));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(espnow_open_obj, espnow_open_py);

static mp_obj_t espnow_close_py(void) {
    hal_check_err(hal_espnow_close());
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(espnow_close_obj, espnow_close_py);

static mp_obj_t espnow_add_peer_py(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t mac;
    mp_get_buffer_raise(args[0], &mac, MP_BUFFER_READ);
    if (mac.len != 6) {
        mp_raise_ValueError(MP_ERROR_TEXT("MAC must be 6 bytes"));
    }
    uint8_t ch = (n_args >= 2) ? (uint8_t)mp_obj_get_int(args[1]) : 0;
    const uint8_t *lmk = NULL;
    mp_buffer_info_t lmk_buf;
    if (n_args >= 3 && args[2] != mp_const_none) {
        mp_get_buffer_raise(args[2], &lmk_buf, MP_BUFFER_READ);
        if (lmk_buf.len != 16) {
            mp_raise_ValueError(MP_ERROR_TEXT("LMK must be 16 bytes"));
        }
        lmk = (const uint8_t *)lmk_buf.buf;
    }
    hal_check_err(hal_espnow_add_peer((const uint8_t *)mac.buf, ch, lmk));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(espnow_add_peer_obj, 1, 3, espnow_add_peer_py);

static mp_obj_t espnow_del_peer_py(mp_obj_t mac_obj) {
    mp_buffer_info_t mac;
    mp_get_buffer_raise(mac_obj, &mac, MP_BUFFER_READ);
    if (mac.len != 6) mp_raise_ValueError(MP_ERROR_TEXT("MAC must be 6 bytes"));
    hal_check_err(hal_espnow_del_peer((const uint8_t *)mac.buf));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_1(espnow_del_peer_obj, espnow_del_peer_py);

static mp_obj_t espnow_send_py(mp_obj_t mac_obj, mp_obj_t data_obj) {
    mp_buffer_info_t mac, data;
    mp_get_buffer_raise(mac_obj, &mac, MP_BUFFER_READ);
    mp_get_buffer_raise(data_obj, &data, MP_BUFFER_READ);
    if (mac.len != 6) mp_raise_ValueError(MP_ERROR_TEXT("MAC must be 6 bytes"));
    hal_check_err(hal_espnow_send((const uint8_t *)mac.buf, (const uint8_t *)data.buf, data.len));
    return mp_obj_new_int_from_uint(data.len);
}
static MP_DEFINE_CONST_FUN_OBJ_2(espnow_send_obj, espnow_send_py);

static mp_obj_t espnow_recv_into_py(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_WRITE);
    hal_wpkt_meta_t meta;
    int32_t n = hal_espnow_recv_into((uint8_t *)buf.buf, buf.len, &meta);
    if (n < 0) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    if (n_args >= 2 && args[1] != mp_const_none && mp_obj_is_type(args[1], &mp_type_dict)) {
        dict_set_str(args[1], "rssi", MP_OBJ_NEW_SMALL_INT(meta.rssi));
        dict_set_str(args[1], "channel", MP_OBJ_NEW_SMALL_INT(meta.flags));
        dict_set_str(args[1], "src", mp_obj_new_bytes(meta.src_addr, 6));
    }
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(espnow_recv_into_obj, 1, 2, espnow_recv_into_py);

static mp_obj_t espnow_stats_py(void) {
    return build_ring_stats(hal_espnow_dev());
}
static MP_DEFINE_CONST_FUN_OBJ_0(espnow_stats_obj, espnow_stats_py);

static mp_obj_t espnow_stream_py(void) {
    return make_wstream(hal_espnow_dev(), HAL_WCLASS_ESPNOW);
}
static MP_DEFINE_CONST_FUN_OBJ_0(espnow_stream_obj, espnow_stream_py);

static const mp_rom_map_elem_t hal_espnow_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),  MP_ROM_QSTR(MP_QSTR_espnow) },
    { MP_ROM_QSTR(MP_QSTR_open),      MP_ROM_PTR(&espnow_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_close),     MP_ROM_PTR(&espnow_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_add_peer),  MP_ROM_PTR(&espnow_add_peer_obj) },
    { MP_ROM_QSTR(MP_QSTR_del_peer),  MP_ROM_PTR(&espnow_del_peer_obj) },
    { MP_ROM_QSTR(MP_QSTR_send),      MP_ROM_PTR(&espnow_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_recv_into), MP_ROM_PTR(&espnow_recv_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats),     MP_ROM_PTR(&espnow_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_stream),    MP_ROM_PTR(&espnow_stream_obj) },
};
static MP_DEFINE_CONST_DICT(hal_espnow_dict, hal_espnow_globals);
const mp_obj_module_t hal_submod_espnow = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_espnow_dict,
};

/* --------------------------------------------------------------------------
 * 4. `hal.rf` — Sub-GHz / LoRa (SX1262, CC1101) + Pin-Guarded `attach`
 * -------------------------------------------------------------------------- */

static mp_obj_t rf_set_region_py(mp_obj_t reg_obj) {
    hal_rf_region_t r;
    if (!hal_rf_region_from_str(mp_obj_str_get_str(reg_obj), &r)) {
        mp_raise_ValueError(MP_ERROR_TEXT("unknown ISM region"));
    }
    hal_rf_reg_init(hal_wireless_rf_reg(), r);
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_1(rf_set_region_obj, rf_set_region_py);

#if PYLOTOS_HAS_RF
static hal_wdev_t *active_rf(void) {
    int slot = hal_wireless_find_by_class(HAL_WCLASS_RF);
    return (slot >= 0) ? hal_wireless_get_slot(slot) : NULL;
}

static mp_obj_t rf_open_py(void) {
    hal_wdev_t *dev = NULL;
    hal_check_err(hal_rf_open_onboard(HAL_OWNER_APP, &dev));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(rf_open_obj, rf_open_py);

static mp_obj_t rf_attach_py(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_driver,
        ARG_port,
        ARG_spi_host,
        ARG_cs,
        ARG_rst,
        ARG_busy,
        ARG_irq,
        ARG_rf_sw_port,
        ARG_rf_sw_addr,
        ARG_rf_sw_pin,
        ARG_dio2_sw,
        ARG_dio3_tcxo,
    };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_driver,     MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_port,       MP_ARG_KW_ONLY | MP_ARG_OBJ,  {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_spi_host,   MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0} },
        { MP_QSTR_cs,         MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_rst,        MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_busy,       MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_irq,        MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_rf_sw_port, MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_rf_sw_addr, MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0} },
        { MP_QSTR_rf_sw_pin,  MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0} },
        { MP_QSTR_dio2_sw,    MP_ARG_KW_ONLY | MP_ARG_BOOL, {.u_bool = true} },
        { MP_QSTR_dio3_tcxo,  MP_ARG_KW_ONLY | MP_ARG_BOOL, {.u_bool = true} },
    };
    mp_arg_val_t vals[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, vals);

    hal_rf_hw_cfg_t hw;
    memset(&hw, 0, sizeof(hw));
    hw.driver_name = mp_obj_str_get_str(vals[ARG_driver].u_obj);
    hw.spi_host = (int8_t)vals[ARG_spi_host].u_int;
    hw.sck_gpio = -1;
    hw.mosi_gpio = -1;
    hw.miso_gpio = -1;
    hw.cs_gpio = (int8_t)vals[ARG_cs].u_int;
    hw.rst_gpio = (int8_t)vals[ARG_rst].u_int;
    hw.busy_gpio = (int8_t)vals[ARG_busy].u_int;
    hw.irq_gpio = (int8_t)vals[ARG_irq].u_int;
    hw.rf_sw_i2c_port = (int8_t)vals[ARG_rf_sw_port].u_int;
    hw.rf_sw_i2c_addr = (uint8_t)vals[ARG_rf_sw_addr].u_int;
    hw.rf_sw_pin = (uint8_t)vals[ARG_rf_sw_pin].u_int;
    hw.dio2_rf_switch = vals[ARG_dio2_sw].u_bool;
    hw.dio3_tcxo = vals[ARG_dio3_tcxo].u_bool;

    const char *port_name = (vals[ARG_port].u_obj != mp_const_none)
        ? mp_obj_str_get_str(vals[ARG_port].u_obj) : NULL;
    hal_wdev_t *dev = NULL;
    hal_check_err(hal_rf_attach(&hw, port_name, &dev));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(rf_attach_obj, 1, rf_attach_py);

static mp_obj_t rf_detach_py(void) {
    hal_wdev_t *dev = active_rf();
    if (dev) {
        hal_check_err(hal_rf_detach(dev));
    }
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(rf_detach_obj, rf_detach_py);

static mp_obj_t rf_set_freq_py(mp_obj_t hz_obj) {
    hal_wdev_t *dev = active_rf();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    hal_check_err(ops->set_freq_hz(dev, (uint32_t)mp_obj_get_int(hz_obj)));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_1(rf_set_freq_obj, rf_set_freq_py);

static mp_obj_t rf_set_power_py(mp_obj_t dbm_obj) {
    hal_wdev_t *dev = active_rf();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    hal_check_err(ops->set_tx_power_dbm(dev, (int8_t)mp_obj_get_int(dbm_obj)));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_1(rf_set_power_obj, rf_set_power_py);

static hal_rf_param_id_t parse_rf_param(const char *k) {
    if (strcmp(k, "sf") == 0) return HAL_RF_PARAM_SF;
    if (strcmp(k, "bw_hz") == 0) return HAL_RF_PARAM_BW_HZ;
    if (strcmp(k, "cr") == 0) return HAL_RF_PARAM_CR;
    if (strcmp(k, "sync_word") == 0) return HAL_RF_PARAM_SYNC_WORD;
    if (strcmp(k, "preamble") == 0) return HAL_RF_PARAM_PREAMBLE;
    if (strcmp(k, "crc") == 0) return HAL_RF_PARAM_CRC;
    if (strcmp(k, "iq_invert") == 0) return HAL_RF_PARAM_IQ_INVERT;
    if (strcmp(k, "modulation") == 0) return HAL_RF_PARAM_MODULATION;
    if (strcmp(k, "wor_ms") == 0) return HAL_RF_PARAM_WOR_MS;
    if (strcmp(k, "bitrate") == 0) return HAL_RF_PARAM_BITRATE;
    mp_raise_ValueError(MP_ERROR_TEXT("unknown rf param"));
}

static mp_obj_t rf_set_param_py(mp_obj_t key_obj, mp_obj_t val_obj) {
    hal_wdev_t *dev = active_rf();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    hal_check_err(ops->set_param(dev, parse_rf_param(mp_obj_str_get_str(key_obj)), (int32_t)mp_obj_get_int(val_obj)));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_2(rf_set_param_obj, rf_set_param_py);

static mp_obj_t rf_get_param_py(mp_obj_t key_obj) {
    hal_wdev_t *dev = active_rf();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    int32_t out = 0;
    hal_check_err(ops->get_param(dev, parse_rf_param(mp_obj_str_get_str(key_obj)), &out));
    return mp_obj_new_int(out);
}
static MP_DEFINE_CONST_FUN_OBJ_1(rf_get_param_obj, rf_get_param_py);

static mp_obj_t rf_send_py(size_t n_args, const mp_obj_t *args) {
    hal_wdev_t *dev = active_rf();
    if (!dev) mp_raise_OSError(MP_ENODEV);
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_READ);
    uint32_t to = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 2000;
    hal_check_err(hal_rf_send(dev, (const uint8_t *)buf.buf, buf.len, to));
    return mp_obj_new_int_from_uint(buf.len);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rf_send_obj, 1, 2, rf_send_py);

static mp_obj_t rf_start_rx_py(size_t n_args, const mp_obj_t *args) {
    hal_wdev_t *dev = active_rf();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    uint32_t win = (n_args >= 1) ? (uint32_t)mp_obj_get_int(args[0]) : 0;
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    hal_check_err(ops->start_rx(dev, win));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rf_start_rx_obj, 0, 1, rf_start_rx_py);

static mp_obj_t rf_recv_into_py(size_t n_args, const mp_obj_t *args) {
    hal_wdev_t *dev = active_rf();
    if (!dev) mp_raise_OSError(MP_ENODEV);
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_WRITE);
    hal_wpkt_meta_t meta;
    int32_t n = hal_rf_recv_into(dev, (uint8_t *)buf.buf, buf.len, &meta);
    if (n < 0) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    if (n_args >= 2 && args[1] != mp_const_none && mp_obj_is_type(args[1], &mp_type_dict)) {
        dict_set_str(args[1], "rssi", MP_OBJ_NEW_SMALL_INT(meta.rssi));
        dict_set_str(args[1], "snr", MP_OBJ_NEW_SMALL_INT(meta.snr));
    }
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rf_recv_into_obj, 1, 2, rf_recv_into_py);

static mp_obj_t rf_sleep_py(size_t n_args, const mp_obj_t *args) {
    hal_wdev_t *dev = active_rf();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    bool warm = (n_args >= 1) ? mp_obj_is_true(args[0]) : true;
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    hal_check_err(ops->sleep(dev, warm));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rf_sleep_obj, 0, 1, rf_sleep_py);

static mp_obj_t rf_wakeup_py(void) {
    hal_wdev_t *dev = active_rf();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    const hal_rf_ops_t *ops = (const hal_rf_ops_t *)dev->ops;
    hal_check_err(ops->wakeup(dev));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(rf_wakeup_obj, rf_wakeup_py);

static mp_obj_t rf_stream_py(void) {
    return make_wstream(active_rf(), HAL_WCLASS_RF);
}
static MP_DEFINE_CONST_FUN_OBJ_0(rf_stream_obj, rf_stream_py);
#else /* !PYLOTOS_HAS_RF */
#define rf_open_obj      hal_stub_notsup_obj
#define rf_attach_obj    hal_stub_notsup_kw_obj
#define rf_detach_obj    hal_stub_true_0_obj
#define rf_set_freq_obj  hal_stub_enodev_obj
#define rf_set_power_obj hal_stub_enodev_obj
#define rf_set_param_obj hal_stub_enodev_obj
#define rf_get_param_obj hal_stub_enodev_obj
#define rf_send_obj      hal_stub_enodev_obj
#define rf_start_rx_obj  hal_stub_enodev_obj
#define rf_recv_into_obj hal_stub_enodev_obj
#define rf_sleep_obj     hal_stub_enodev_obj
#define rf_wakeup_obj    hal_stub_enodev_obj
#define rf_stream_obj    hal_stub_enodev_obj
#endif /* PYLOTOS_HAS_RF */

static mp_obj_t rf_duty_info_py(void) {
    hal_rf_reg_state_t *st = hal_wireless_rf_reg();
#if PYLOTOS_HAS_RF
    hal_wdev_t *dev = active_rf();
    uint32_t freq = dev ? dev->freq_hz : 868100000UL;
#else
    uint32_t freq = 868100000UL;
#endif
    uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
    uint32_t used = hal_rf_reg_used_airtime_ms(st, now_ms);
    uint32_t budget = hal_rf_reg_hourly_budget_ms(st->region, freq);
    mp_obj_t d = mp_obj_new_dict(5);
    dict_set_str(d, "region", hal_str(hal_rf_region_to_str(st->region)));
    dict_set_str(d, "max_dbm", MP_OBJ_NEW_SMALL_INT(hal_rf_reg_max_dbm(st->region, freq)));
    dict_set_str(d, "used_ms", mp_obj_new_int_from_uint(used));
    dict_set_str(d, "budget_ms", mp_obj_new_int_from_uint(budget));
    dict_set_str(d, "remaining_ms", mp_obj_new_int_from_uint((budget > used) ? (budget - used) : 0));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(rf_duty_info_obj, rf_duty_info_py);

static mp_obj_t rf_stats_py(void) {
#if PYLOTOS_HAS_RF
    return build_ring_stats(active_rf());
#else
    return build_ring_stats(NULL);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(rf_stats_obj, rf_stats_py);

static const mp_rom_map_elem_t hal_rf_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),   MP_ROM_QSTR(MP_QSTR_rf) },
    { MP_ROM_QSTR(MP_QSTR_open),       MP_ROM_PTR(&rf_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_attach),     MP_ROM_PTR(&rf_attach_obj) },
    { MP_ROM_QSTR(MP_QSTR_detach),     MP_ROM_PTR(&rf_detach_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_region), MP_ROM_PTR(&rf_set_region_obj) },
    { MP_ROM_QSTR(MP_QSTR_duty_info),  MP_ROM_PTR(&rf_duty_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_freq),   MP_ROM_PTR(&rf_set_freq_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_power),  MP_ROM_PTR(&rf_set_power_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_param),  MP_ROM_PTR(&rf_set_param_obj) },
    { MP_ROM_QSTR(MP_QSTR_get_param),  MP_ROM_PTR(&rf_get_param_obj) },
    { MP_ROM_QSTR(MP_QSTR_send),       MP_ROM_PTR(&rf_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_start_rx),   MP_ROM_PTR(&rf_start_rx_obj) },
    { MP_ROM_QSTR(MP_QSTR_recv_into),  MP_ROM_PTR(&rf_recv_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_sleep),      MP_ROM_PTR(&rf_sleep_obj) },
    { MP_ROM_QSTR(MP_QSTR_wakeup),     MP_ROM_PTR(&rf_wakeup_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats),      MP_ROM_PTR(&rf_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_stream),     MP_ROM_PTR(&rf_stream_obj) },
};
static MP_DEFINE_CONST_DICT(hal_rf_dict, hal_rf_globals);
const mp_obj_module_t hal_submod_rf = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_rf_dict,
};

/* --------------------------------------------------------------------------
 * 5. `hal.nfc` — WS1850S / MFRC522 / PN532
 * -------------------------------------------------------------------------- */

#if PYLOTOS_HAS_NFC
static hal_wdev_t *active_nfc(void) {
    int slot = hal_wireless_find_by_class(HAL_WCLASS_NFC);
    return (slot >= 0) ? hal_wireless_get_slot(slot) : NULL;
}

static mp_obj_t nfc_open_py(void) {
    hal_wdev_t *dev = NULL;
    hal_check_err(hal_nfc_open_onboard(HAL_OWNER_APP, &dev));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(nfc_open_obj, nfc_open_py);

static mp_obj_t nfc_attach_py(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_driver,
        ARG_port,
        ARG_bus_port,
        ARG_addr,
        ARG_use_spi,
        ARG_cs,
    };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_driver,   MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_port,     MP_ARG_KW_ONLY | MP_ARG_OBJ,  {.u_rom_obj = MP_ROM_NONE} },
        { MP_QSTR_bus_port, MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0} },
        { MP_QSTR_addr,     MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 0x28} },
        { MP_QSTR_use_spi,  MP_ARG_KW_ONLY | MP_ARG_BOOL, {.u_bool = false} },
        { MP_QSTR_cs,       MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
    };
    mp_arg_val_t vals[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, vals);

    hal_nfc_hw_cfg_t hw;
    memset(&hw, 0, sizeof(hw));
    hw.driver_name = mp_obj_str_get_str(vals[ARG_driver].u_obj);
    hw.bus_port = (int8_t)vals[ARG_bus_port].u_int;
    hw.i2c_addr = (uint8_t)vals[ARG_addr].u_int;
    hw.use_spi = vals[ARG_use_spi].u_bool;
    hw.cs_gpio = (int8_t)vals[ARG_cs].u_int;
    hw.rst_gpio = -1;
    hw.irq_gpio = -1;
    const char *port_name = (vals[ARG_port].u_obj != mp_const_none)
        ? mp_obj_str_get_str(vals[ARG_port].u_obj) : NULL;
    hal_wdev_t *dev = NULL;
    hal_check_err(hal_nfc_attach(&hw, port_name, &dev));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(nfc_attach_obj, 1, nfc_attach_py);

static mp_obj_t nfc_detach_py(void) {
    hal_wdev_t *dev = active_nfc();
    if (dev) hal_check_err(hal_nfc_detach(dev));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(nfc_detach_obj, nfc_detach_py);

static mp_obj_t nfc_poll_tag_into_py(mp_obj_t buf_obj) {
    hal_wdev_t *dev = active_nfc();
    if (!dev) mp_raise_OSError(MP_ENODEV);
    mp_buffer_info_t buf;
    mp_get_buffer_raise(buf_obj, &buf, MP_BUFFER_WRITE);
    size_t ulen = 0;
    uint8_t sak = 0;
    esp_err_t err = hal_nfc_poll_tag(dev, (uint8_t *)buf.buf, buf.len, &ulen, &sak);
    if (err == ESP_ERR_TIMEOUT) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    hal_check_err(err);
    return MP_OBJ_NEW_SMALL_INT((mp_int_t)ulen);
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfc_poll_tag_into_obj, nfc_poll_tag_into_py);

static mp_obj_t nfc_read_block_py(mp_obj_t blk_obj, mp_obj_t buf_obj) {
    hal_wdev_t *dev = active_nfc();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    mp_buffer_info_t buf;
    mp_get_buffer_raise(buf_obj, &buf, MP_BUFFER_WRITE);
    const hal_nfc_ops_t *ops = (const hal_nfc_ops_t *)dev->ops;
    hal_check_err(ops->read_block(dev, (uint8_t)mp_obj_get_int(blk_obj), (uint8_t *)buf.buf, buf.len));
    return mp_obj_new_int_from_uint(buf.len);
}
static MP_DEFINE_CONST_FUN_OBJ_2(nfc_read_block_obj, nfc_read_block_py);

static mp_obj_t nfc_write_block_py(mp_obj_t blk_obj, mp_obj_t data_obj) {
    hal_wdev_t *dev = active_nfc();
    if (!dev || !dev->ops) mp_raise_OSError(MP_ENODEV);
    mp_buffer_info_t buf;
    mp_get_buffer_raise(data_obj, &buf, MP_BUFFER_READ);
    const hal_nfc_ops_t *ops = (const hal_nfc_ops_t *)dev->ops;
    hal_check_err(ops->write_block(dev, (uint8_t)mp_obj_get_int(blk_obj), (const uint8_t *)buf.buf, buf.len));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_2(nfc_write_block_obj, nfc_write_block_py);

static mp_obj_t nfc_sleep_py(void) {
    hal_wdev_t *dev = active_nfc();
    if (dev && dev->ops) {
        const hal_nfc_ops_t *ops = (const hal_nfc_ops_t *)dev->ops;
        hal_check_err(ops->sleep(dev));
    }
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(nfc_sleep_obj, nfc_sleep_py);
#else /* !PYLOTOS_HAS_NFC */
#define nfc_open_obj          hal_stub_notsup_obj
#define nfc_attach_obj        hal_stub_notsup_kw_obj
#define nfc_detach_obj        hal_stub_true_0_obj
#define nfc_poll_tag_into_obj hal_stub_enodev_obj
#define nfc_read_block_obj    hal_stub_enodev_obj
#define nfc_write_block_obj   hal_stub_enodev_obj
#define nfc_sleep_obj         hal_stub_true_0_obj
#endif /* PYLOTOS_HAS_NFC */

static const mp_rom_map_elem_t hal_nfc_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),      MP_ROM_QSTR(MP_QSTR_nfc) },
    { MP_ROM_QSTR(MP_QSTR_open),          MP_ROM_PTR(&nfc_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_attach),        MP_ROM_PTR(&nfc_attach_obj) },
    { MP_ROM_QSTR(MP_QSTR_detach),        MP_ROM_PTR(&nfc_detach_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll_tag_into), MP_ROM_PTR(&nfc_poll_tag_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_read_block),    MP_ROM_PTR(&nfc_read_block_obj) },
    { MP_ROM_QSTR(MP_QSTR_write_block),   MP_ROM_PTR(&nfc_write_block_obj) },
    { MP_ROM_QSTR(MP_QSTR_sleep),         MP_ROM_PTR(&nfc_sleep_obj) },
};
static MP_DEFINE_CONST_DICT(hal_nfc_dict, hal_nfc_globals);
const mp_obj_module_t hal_submod_nfc = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_nfc_dict,
};

/* --------------------------------------------------------------------------
 * 6. `hal.ir` — Hardware RMT v2 TX/RX
 * -------------------------------------------------------------------------- */

static mp_obj_t ir_open_py(size_t n_args, const mp_obj_t *args) {
    if (n_args == 0) {
        hal_check_err(hal_ir_open(NULL, NULL, NULL));
        return mp_const_true;
    }
    hal_ir_hw_cfg_t cfg = {
        .tx_gpio = (int8_t)mp_obj_get_int(args[0]),
        .rx_gpio = (n_args >= 2) ? (int8_t)mp_obj_get_int(args[1]) : -1,
        .carrier_hz = (n_args >= 3) ? (uint32_t)mp_obj_get_int(args[2]) : 38000,
    };
    hal_check_err(hal_ir_open(&cfg, NULL, NULL));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(ir_open_obj, 0, 3, ir_open_py);

static mp_obj_t ir_close_py(void) {
    hal_check_err(hal_ir_close());
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(ir_close_obj, ir_close_py);

static mp_obj_t ir_tx_nec_py(mp_obj_t addr_obj, mp_obj_t cmd_obj) {
    hal_check_err(hal_ir_tx_nec((uint16_t)mp_obj_get_int(addr_obj), (uint16_t)mp_obj_get_int(cmd_obj)));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_2(ir_tx_nec_obj, ir_tx_nec_py);

static mp_obj_t ir_tx_pulses_py(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_READ);
    uint32_t carrier = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 38000;
    hal_check_err(hal_ir_tx_pulses_us((const uint16_t *)buf.buf, buf.len / sizeof(uint16_t), carrier));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(ir_tx_pulses_obj, 1, 2, ir_tx_pulses_py);

static mp_obj_t ir_rx_into_py(mp_obj_t buf_obj) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(buf_obj, &buf, MP_BUFFER_WRITE);
    int32_t n = hal_ir_rx_into((uint16_t *)buf.buf, buf.len / sizeof(uint16_t));
    return MP_OBJ_NEW_SMALL_INT(n < 0 ? 0 : n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(ir_rx_into_obj, ir_rx_into_py);

static mp_obj_t ir_stream_py(void) {
    return make_wstream(hal_ir_dev(), HAL_WCLASS_IR);
}
static MP_DEFINE_CONST_FUN_OBJ_0(ir_stream_obj, ir_stream_py);

static const mp_rom_map_elem_t hal_ir_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),  MP_ROM_QSTR(MP_QSTR_ir) },
    { MP_ROM_QSTR(MP_QSTR_open),      MP_ROM_PTR(&ir_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_close),     MP_ROM_PTR(&ir_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_tx_nec),    MP_ROM_PTR(&ir_tx_nec_obj) },
    { MP_ROM_QSTR(MP_QSTR_tx_pulses), MP_ROM_PTR(&ir_tx_pulses_obj) },
    { MP_ROM_QSTR(MP_QSTR_rx_into),   MP_ROM_PTR(&ir_rx_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_stream),    MP_ROM_PTR(&ir_stream_obj) },
};
static MP_DEFINE_CONST_DICT(hal_ir_dict, hal_ir_globals);
const mp_obj_module_t hal_submod_ir = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_ir_dict,
};

/* --------------------------------------------------------------------------
 * 7. `hal.gnss` — UART NMEA/UBX Fix Engine
 * -------------------------------------------------------------------------- */

#if PYLOTOS_HAS_GNSS
static mp_obj_t gnss_open_py(size_t n_args, const mp_obj_t *args) {
    if (n_args == 0) {
        hal_check_err(hal_gnss_open(NULL, NULL, NULL));
        return mp_const_true;
    }
    hal_gnss_hw_cfg_t cfg = {
        .uart_port = (int8_t)mp_obj_get_int(args[0]),
        .rx_gpio = (n_args >= 2) ? (int8_t)mp_obj_get_int(args[1]) : -1,
        .tx_gpio = (n_args >= 3) ? (int8_t)mp_obj_get_int(args[2]) : -1,
        .baudrate = (n_args >= 4) ? (uint32_t)mp_obj_get_int(args[3]) : 9600,
    };
    hal_check_err(hal_gnss_open(&cfg, NULL, NULL));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(gnss_open_obj, 0, 4, gnss_open_py);

static mp_obj_t gnss_close_py(void) {
    hal_check_err(hal_gnss_close());
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(gnss_close_obj, gnss_close_py);

static mp_obj_t gnss_poll_py(void) {
    hal_gnss_fix_t fix;
    hal_check_err(hal_gnss_poll(&fix));
    mp_obj_t d = mp_obj_new_dict(9);
    dict_set_str(d, "valid", mp_obj_new_bool(fix.fix_valid));
    dict_set_str(d, "quality", MP_OBJ_NEW_SMALL_INT(fix.fix_quality));
    dict_set_str(d, "sats", MP_OBJ_NEW_SMALL_INT(fix.sats));
    dict_set_str(d, "lat_e7", mp_obj_new_int(fix.lat_e7));
    dict_set_str(d, "lon_e7", mp_obj_new_int(fix.lon_e7));
    dict_set_str(d, "alt_mm", mp_obj_new_int(fix.alt_mm));
    dict_set_str(d, "speed_mms", mp_obj_new_int_from_uint(fix.speed_mms));
    dict_set_str(d, "hdop_x100", MP_OBJ_NEW_SMALL_INT(fix.hdop_x100));
    dict_set_str(d, "sentences", mp_obj_new_int_from_uint(fix.sentences_ok));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(gnss_poll_obj, gnss_poll_py);

static mp_obj_t gnss_stream_py(void) {
    return make_wstream(hal_gnss_dev(), HAL_WCLASS_GNSS);
}
static MP_DEFINE_CONST_FUN_OBJ_0(gnss_stream_obj, gnss_stream_py);
#else /* !PYLOTOS_HAS_GNSS */
#define gnss_open_obj   hal_stub_notsup_obj
#define gnss_close_obj  hal_stub_true_0_obj
#define gnss_poll_obj   hal_stub_notsup_obj
#define gnss_stream_obj hal_stub_enodev_obj
#endif /* PYLOTOS_HAS_GNSS */

static const mp_rom_map_elem_t hal_gnss_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_gnss) },
    { MP_ROM_QSTR(MP_QSTR_open),     MP_ROM_PTR(&gnss_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_close),    MP_ROM_PTR(&gnss_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll),     MP_ROM_PTR(&gnss_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_stream),   MP_ROM_PTR(&gnss_stream_obj) },
};
static MP_DEFINE_CONST_DICT(hal_gnss_dict, hal_gnss_globals);
const mp_obj_module_t hal_submod_gnss = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_gnss_dict,
};

/* --------------------------------------------------------------------------
 * 8. `hal.ieee802154` — ESP32-C6 Raw MAC
 * -------------------------------------------------------------------------- */

#if CONFIG_IEEE802154_ENABLED
static mp_obj_t z_open_py(size_t n_args, const mp_obj_t *args) {
    uint8_t ch = (uint8_t)mp_obj_get_int(args[0]);
    uint16_t pan = (n_args >= 2) ? (uint16_t)mp_obj_get_int(args[1]) : 0x1234;
    uint16_t addr = (n_args >= 3) ? (uint16_t)mp_obj_get_int(args[2]) : 0x0001;
    hal_check_err(hal_802154_open(ch, pan, addr, NULL));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(z_open_obj, 1, 3, z_open_py);

static mp_obj_t z_close_py(void) {
    hal_check_err(hal_802154_close());
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(z_close_obj, z_close_py);

static mp_obj_t z_send_py(mp_obj_t frame_obj) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(frame_obj, &buf, MP_BUFFER_READ);
    hal_check_err(hal_802154_send((const uint8_t *)buf.buf, buf.len));
    return mp_obj_new_int_from_uint(buf.len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(z_send_obj, z_send_py);

static mp_obj_t z_recv_into_py(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_WRITE);
    hal_wpkt_meta_t meta;
    int32_t n = hal_802154_recv_into((uint8_t *)buf.buf, buf.len, &meta);
    if (n < 0) return MP_OBJ_NEW_SMALL_INT(0);
    if (n_args >= 2 && args[1] != mp_const_none && mp_obj_is_type(args[1], &mp_type_dict)) {
        dict_set_str(args[1], "rssi", MP_OBJ_NEW_SMALL_INT(meta.rssi));
        dict_set_str(args[1], "lqi", MP_OBJ_NEW_SMALL_INT(meta.flags));
    }
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(z_recv_into_obj, 1, 2, z_recv_into_py);

static mp_obj_t z_stream_py(void) {
    return make_wstream(hal_802154_dev(), HAL_WCLASS_IEEE802154);
}
static MP_DEFINE_CONST_FUN_OBJ_0(z_stream_obj, z_stream_py);
#else /* !CONFIG_IEEE802154_ENABLED */
#define z_open_obj      hal_stub_notsup_obj
#define z_close_obj     hal_stub_true_0_obj
#define z_send_obj      hal_stub_notsup_obj
#define z_recv_into_obj hal_stub_zero_obj
#define z_stream_obj    hal_stub_enodev_obj
#endif /* CONFIG_IEEE802154_ENABLED */

static const mp_rom_map_elem_t hal_802154_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),  MP_ROM_QSTR(MP_QSTR_ieee802154) },
    { MP_ROM_QSTR(MP_QSTR_open),      MP_ROM_PTR(&z_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_close),     MP_ROM_PTR(&z_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_send),      MP_ROM_PTR(&z_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_recv_into), MP_ROM_PTR(&z_recv_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_stream),    MP_ROM_PTR(&z_stream_obj) },
};
static MP_DEFINE_CONST_DICT(hal_802154_dict, hal_802154_globals);
const mp_obj_module_t hal_submod_ieee802154 = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_802154_dict,
};

/* --------------------------------------------------------------------------
 * Top-level Phase 4 helpers exposed on `hal`: Soft-Reset, Audio, ULP, USB, CAN
 * -------------------------------------------------------------------------- */

extern size_t hal_wired_reset_app_handles(void);

static mp_obj_t hal_py_wireless_reset_app_handles(void) {
    size_t n = hal_wireless_reset_app_handles() + hal_wired_reset_app_handles();
    return mp_obj_new_int_from_uint((mp_uint_t)n);
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_wireless_reset_app_handles_obj, hal_py_wireless_reset_app_handles);

static mp_obj_t hal_py_audio_open(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_AUDIO_STREAM
    uint32_t rate = (n_args >= 1) ? (uint32_t)mp_obj_get_int(args[0]) : 16000;
    uint8_t ch = (n_args >= 2) ? (uint8_t)mp_obj_get_int(args[1]) : 2;
    bool rx = (n_args >= 3) ? mp_obj_is_true(args[2]) : false;
    uint8_t vol = (n_args >= 4) ? (uint8_t)mp_obj_get_int(args[3]) : 80;
    hal_check_err(hal_audio_open(rate, ch, rx, vol));
    return mp_const_true;
#else
    (void)n_args; (void)args;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_audio_open_obj, 0, 4, hal_py_audio_open);

static mp_obj_t hal_py_audio_write(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_AUDIO_STREAM
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_READ);
    uint32_t to = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 20;
    int32_t n = hal_audio_write((const uint8_t *)buf.buf, buf.len, to);
    if (n < 0) mp_raise_OSError(MP_ENODEV);
    return MP_OBJ_NEW_SMALL_INT(n);
#else
    (void)n_args; (void)args;
    mp_raise_OSError(MP_ENODEV);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_audio_write_obj, 1, 2, hal_py_audio_write);

static mp_obj_t hal_py_audio_read_into(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_AUDIO_STREAM
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_WRITE);
    uint32_t to = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 20;
    int32_t n = hal_audio_read_into((uint8_t *)buf.buf, buf.len, to);
    if (n < 0) mp_raise_OSError(MP_ENODEV);
    return MP_OBJ_NEW_SMALL_INT(n);
#else
    (void)n_args; (void)args;
    mp_raise_OSError(MP_ENODEV);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_audio_read_into_obj, 1, 2, hal_py_audio_read_into);

static mp_obj_t hal_py_audio_set_volume(mp_obj_t vol_obj) {
    hal_check_err(hal_audio_set_volume((uint8_t)mp_obj_get_int(vol_obj)));
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_1(hal_py_audio_set_volume_obj, hal_py_audio_set_volume);

static mp_obj_t hal_py_audio_close(void) {
    hal_check_err(hal_audio_close());
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_audio_close_obj, hal_py_audio_close);

static mp_obj_t hal_py_audio_info(void) {
    hal_audio_status_t st;
    hal_audio_get_status(&st);
    mp_obj_t d = mp_obj_new_dict(7);
    dict_set_str(d, "open", mp_obj_new_bool(st.open));
    dict_set_str(d, "full_duplex", mp_obj_new_bool(st.full_duplex));
    dict_set_str(d, "sample_rate", mp_obj_new_int_from_uint(st.sample_rate_hz));
    dict_set_str(d, "channels", MP_OBJ_NEW_SMALL_INT(st.channels));
    dict_set_str(d, "volume_pct", MP_OBJ_NEW_SMALL_INT(st.volume_pct));
    dict_set_str(d, "tx_bytes", mp_obj_new_int_from_uint(st.tx_bytes));
    dict_set_str(d, "rx_bytes", mp_obj_new_int_from_uint(st.rx_bytes));
    return d;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_audio_info_obj, hal_py_audio_info);

static mp_obj_t hal_py_ulp_info(void) {
    hal_ulp_info_t info;
#if PYLOTOS_HAS_ULP
    hal_ulp_get_info(&info);
#else
    memset(&info, 0, sizeof(info));
#if CONFIG_IDF_TARGET_ESP32S3
    info.supported = true;
    info.arch = "ulp_riscv";
#elif CONFIG_IDF_TARGET_ESP32C6
    info.supported = true;
    info.arch = "lp_core";
#else
    info.supported = false;
    info.arch = "none";
#endif
#endif
    mp_obj_t d = mp_obj_new_dict(6);
    dict_set_str(d, "supported", mp_obj_new_bool(info.supported));
    dict_set_str(d, "enabled", mp_obj_new_bool(info.enabled));
    dict_set_str(d, "running", mp_obj_new_bool(info.running));
    dict_set_str(d, "arch", hal_str(info.arch));
    dict_set_str(d, "loaded_bytes", mp_obj_new_int_from_uint((mp_uint_t)info.loaded_bytes));
    dict_set_str(d, "period_us", mp_obj_new_int_from_uint(info.period_us));
    return d;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_ulp_info_obj, hal_py_ulp_info);

static mp_obj_t hal_py_ulp_load(mp_obj_t bin_obj) {
#if PYLOTOS_HAS_ULP
    mp_buffer_info_t buf;
    mp_get_buffer_raise(bin_obj, &buf, MP_BUFFER_READ);
    hal_check_err(hal_ulp_load((const uint8_t *)buf.buf, buf.len));
    return mp_obj_new_int_from_uint(buf.len);
#else
    (void)bin_obj;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_1(hal_py_ulp_load_obj, hal_py_ulp_load);

static mp_obj_t hal_py_ulp_run(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_ULP
    uint32_t period = (n_args >= 1) ? (uint32_t)mp_obj_get_int(args[0]) : 1000000;
    bool wake = (n_args >= 2) ? mp_obj_is_true(args[1]) : true;
    hal_check_err(hal_ulp_run(period, wake));
    return mp_const_true;
#else
    (void)n_args; (void)args;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_ulp_run_obj, 0, 2, hal_py_ulp_run);

static mp_obj_t hal_py_ulp_stop(void) {
#if PYLOTOS_HAS_ULP
    hal_check_err(hal_ulp_stop());
    return mp_const_true;
#else
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_ulp_stop_obj, hal_py_ulp_stop);

static mp_obj_t hal_py_ulp_write_shared(mp_obj_t idx_obj, mp_obj_t val_obj) {
#if PYLOTOS_HAS_ULP
    hal_check_err(hal_ulp_write_shared((uint32_t)mp_obj_get_int(idx_obj), (uint32_t)mp_obj_get_int(val_obj)));
    return mp_const_true;
#else
    (void)idx_obj; (void)val_obj;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_2(hal_py_ulp_write_shared_obj, hal_py_ulp_write_shared);

static mp_obj_t hal_py_ulp_read_shared(mp_obj_t idx_obj) {
#if PYLOTOS_HAS_ULP
    uint32_t val = 0;
    hal_check_err(hal_ulp_read_shared((uint32_t)mp_obj_get_int(idx_obj), &val));
    return mp_obj_new_int_from_uint(val);
#else
    (void)idx_obj;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_1(hal_py_ulp_read_shared_obj, hal_py_ulp_read_shared);

mp_obj_t hal_build_usb_dict(void) {
    mp_obj_t d = mp_obj_new_dict(4);
#if CONFIG_IDF_TARGET_ESP32S3
    dict_set_str(d, "otg_capable", mp_const_true);
#else
    dict_set_str(d, "otg_capable", mp_const_false);
#endif
#if PYLOTOS_USB_MODE_HOST
    const char *mode = "host";
#elif PYLOTOS_USB_MODE_TINYUSB
    const char *mode = "cdc_msc_hid";
#else
    const char *mode = "serial_jtag";
#endif
    dict_set_str(d, "mode", hal_str(mode));
#if PYLOTOS_ENABLE_EDGE_AI
    dict_set_str(d, "edge_ai", mp_const_true);
#else
    dict_set_str(d, "edge_ai", mp_const_false);
#endif
#if PYLOTOS_HAS_LEGACY_CAN
    dict_set_str(d, "can_active", mp_obj_new_bool(hal_can_is_active()));
#else
    dict_set_str(d, "can_active", mp_const_false);
#endif
    return d;
}

static mp_obj_t hal_py_usb_info(void) {
    return hal_build_usb_dict();
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_usb_info_obj, hal_py_usb_info);

static mp_obj_t hal_py_can_init(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_LEGACY_CAN
    int tx = mp_obj_get_int(args[0]);
    int rx = mp_obj_get_int(args[1]);
    uint32_t br = (n_args >= 3) ? (uint32_t)mp_obj_get_int(args[2]) : 500000;
    bool lo = (n_args >= 4) ? mp_obj_is_true(args[3]) : false;
    hal_check_err(hal_can_init(tx, rx, br, lo));
    return mp_const_true;
#else
    (void)n_args; (void)args;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_can_init_obj, 2, 4, hal_py_can_init);

static mp_obj_t hal_py_can_deinit(void) {
#if PYLOTOS_HAS_LEGACY_CAN
    hal_check_err(hal_can_deinit());
#endif
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_can_deinit_obj, hal_py_can_deinit);

static mp_obj_t hal_py_can_send(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_LEGACY_CAN
    mp_buffer_info_t data;
    mp_get_buffer_raise(args[1], &data, MP_BUFFER_READ);
    if (data.len > 8) mp_raise_ValueError(MP_ERROR_TEXT("CAN DLC must be <= 8"));
    hal_can_frame_t f;
    memset(&f, 0, sizeof(f));
    f.id = (uint32_t)mp_obj_get_int(args[0]);
    f.dlc = (uint8_t)data.len;
    f.extended = (n_args >= 3) ? mp_obj_is_true(args[2]) : (f.id > 0x7FFu);
    f.rtr = (n_args >= 4) ? mp_obj_is_true(args[3]) : false;
    uint32_t to = (n_args >= 5) ? (uint32_t)mp_obj_get_int(args[4]) : 50;
    if (data.len > 0) memcpy(f.data, data.buf, data.len);
    hal_check_err(hal_can_send(&f, to));
    return mp_const_true;
#else
    (void)n_args; (void)args;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_can_send_obj, 2, 5, hal_py_can_send);

static mp_obj_t hal_py_can_recv_into(size_t n_args, const mp_obj_t *args) {
#if PYLOTOS_HAS_LEGACY_CAN
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_WRITE);
    uint32_t to = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 0;
    hal_can_frame_t f;
    esp_err_t err = hal_can_recv(&f, to);
    if (err == ESP_ERR_TIMEOUT) {
        return mp_const_none;
    }
    hal_check_err(err);
    size_t n = (f.dlc < buf.len) ? f.dlc : buf.len;
    if (n > 0) memcpy(buf.buf, f.data, n);
    mp_obj_t t[3] = {
        mp_obj_new_int_from_uint(f.id),
        MP_OBJ_NEW_SMALL_INT((mp_int_t)n),
        mp_obj_new_bool(f.extended),
    };
    return mp_obj_new_tuple(3, t);
#else
    (void)n_args; (void)args;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_py_can_recv_into_obj, 1, 2, hal_py_can_recv_into);

/* --------------------------------------------------------------------------
 * `hal.describe()` Enrichment Builders
 * -------------------------------------------------------------------------- */

mp_obj_t hal_build_wireless_dict(void) {
    const hal_wireless_board_cfg_t *bc = hal_wireless_get_board_cfg();
    hal_rf_reg_state_t *reg = hal_wireless_rf_reg();
    mp_obj_t w = mp_obj_new_dict(6);
    dict_set_str(w, "rf_region", hal_str(hal_rf_region_to_str(reg->region)));
    dict_set_str(w, "ble_stack", hal_str("nimble"));

    mp_obj_t rf_list = mp_obj_new_list(0, NULL);
    for (int i = 0; i < HAL_PIN_GUARD_WIRELESS_SLOTS; ++i) {
        hal_wdev_t *d = hal_wireless_get_slot(i);
        if (d && d->active && d->wclass == HAL_WCLASS_RF) {
            mp_obj_t e = mp_obj_new_dict(4);
            dict_set_str(e, "driver", hal_str(d->driver_name));
            dict_set_str(e, "attached", mp_obj_new_bool(d->attached_runtime));
            dict_set_str(e, "freq_hz", mp_obj_new_int_from_uint(d->freq_hz));
            dict_set_str(e, "sf", MP_OBJ_NEW_SMALL_INT(d->sf));
            mp_obj_list_append(rf_list, e);
        }
    }
    dict_set_str(w, "rf_active", rf_list);
    dict_set_str(w, "onboard_rf", (bc && bc->onboard_rf)
        ? hal_str(bc->onboard_rf->driver_name) : mp_const_none);
    dict_set_str(w, "onboard_nfc", (bc && bc->onboard_nfc)
        ? hal_str(bc->onboard_nfc->driver_name) : mp_const_none);
    dict_set_str(w, "onboard_ir_tx", MP_OBJ_NEW_SMALL_INT(
        (bc && bc->onboard_ir) ? bc->onboard_ir->tx_gpio : -1));
    return w;
}

mp_obj_t hal_build_exp_ports_list(void) {
    const hal_wireless_board_cfg_t *bc = hal_wireless_get_board_cfg();
    hal_pin_guard_t *g = hal_wireless_pin_guard();
    uint64_t app_used = hal_pin_guard_app_mask(g);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    if (!bc || !bc->exp_ports) {
        return list;
    }
    for (size_t i = 0; i < bc->exp_port_count; ++i) {
        const hal_exp_port_t *ep = &bc->exp_ports[i];
        mp_obj_t d = mp_obj_new_dict(4);
        dict_set_str(d, "name", hal_str(ep->name));
        dict_set_str(d, "modes", hal_str(ep->modes));
        mp_obj_t pins = mp_obj_new_list(0, NULL);
        bool busy = false;
        for (int p = 0; p < 6 && ep->pins[p] >= 0; ++p) {
            mp_obj_list_append(pins, MP_OBJ_NEW_SMALL_INT(ep->pins[p]));
            if ((app_used & hal_gpio_bit(ep->pins[p])) != 0ULL) {
                busy = true;
            }
        }
        dict_set_str(d, "pins", pins);
        dict_set_str(d, "in_use", mp_obj_new_bool(busy));
        mp_obj_list_append(list, d);
    }
    return list;
}
