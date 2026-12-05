/**
 * @file mod_hal_wired.c
 * @brief MicroPython C bindings for PylotOS Wired Network & Industrial Fieldbus C HAL:
 *        - Extended `hal.net` wired IP helpers (`attach_eth`, `detach_eth`, `attach_usb_ncm`,
 *          `set_priority`, `set_bridge_ifaces`, `interfaces`, `active_route`, `set_static_ip`)
 *        - `hal.can` submodule (`open`, `attach`, `detach`, `close`, `set_filter`, `send`,
 *          `recv_into`, `recover`, `stats`)
 *        - `hal.rs485` submodule (`open`, `attach`, `detach`, `close`, `write`, `read_into`,
 *          `tx_break`, `stats`)
 *        - `hal.wired_reset_app_handles()` & `hal.describe()["wired"]`
 */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "hal_wired.h"
#include "py/misc.h"
#include "py/mperrno.h"
#include "py/obj.h"
#include "py/runtime.h"
#include "sdkconfig.h"

#if (defined(PYLOTOS_ENABLE_W5500) && PYLOTOS_ENABLE_W5500) || \
    (defined(PYLOTOS_ENABLE_RMII) && PYLOTOS_ENABLE_RMII)
#define PYLOTOS_HAS_ETH 1
#else
#define PYLOTOS_HAS_ETH 0
#endif

#if (defined(PYLOTOS_ENABLE_CAN) && PYLOTOS_ENABLE_CAN) || \
    (defined(PYLOTOS_ENABLE_CAN_SPI) && PYLOTOS_ENABLE_CAN_SPI)
#define PYLOTOS_HAS_CAN 1
#else
#define PYLOTOS_HAS_CAN 0
#endif

#if defined(PYLOTOS_ENABLE_RS485) && PYLOTOS_ENABLE_RS485
#define PYLOTOS_HAS_RS485 1
#else
#define PYLOTOS_HAS_RS485 0
#endif

extern mp_obj_t hal_str(const char *s);
extern void hal_dict_put_cstr(mp_obj_t d, const char *k, mp_obj_t v);
extern void hal_check_err(esp_err_t err);
extern const mp_obj_fun_builtin_var_t hal_stub_notsup_obj;
extern const mp_obj_fun_builtin_var_t hal_stub_notsup_kw_obj;
extern const mp_obj_fun_builtin_var_t hal_stub_eio_obj;
extern const mp_obj_fun_builtin_fixed_t hal_stub_true_0_obj;

#define wdict_put hal_dict_put_cstr

static uint32_t parse_ipv4_str(const char *s) {
    unsigned a = 0, b = 0, c = 0, d = 0;
    if (!s || sscanf(s, "%u.%u.%u.%u", &a, &b, &c, &d) != 4) {
        return 0u;
    }
    return ((a & 0xFFu) << 24) | ((b & 0xFFu) << 16) | ((c & 0xFFu) << 8) | (d & 0xFFu);
}

static mp_obj_t format_ipv4(uint32_t ip) {
    char buf[20];
    int n = snprintf(buf, sizeof(buf), "%u.%u.%u.%u",
                     (unsigned)((ip >> 24) & 0xFFu), (unsigned)((ip >> 16) & 0xFFu),
                     (unsigned)((ip >> 8) & 0xFFu), (unsigned)(ip & 0xFFu));
    return mp_obj_new_str(buf, (size_t)(n > 0 ? n : 0));
}

/* --------------------------------------------------------------------------
 * 1. Extended `hal.net` Wired Ethernet / USB-NCM / Failover Functions
 * -------------------------------------------------------------------------- */

static mp_obj_t net_attach_eth(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
#if PYLOTOS_HAS_ETH
    enum {
        ARG_driver,
        ARG_port,
        ARG_spi_host,
        ARG_cs,
        ARG_irq,
        ARG_rst,
        ARG_mdc,
        ARG_mdio,
        ARG_phy_addr,
        ARG_dhcp,
    };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_driver,   MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL} },
        { MP_QSTR_port,     MP_ARG_KW_ONLY | MP_ARG_OBJ,  {.u_obj = mp_const_none} },
        { MP_QSTR_spi_host, MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 1} },
        { MP_QSTR_cs,       MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_irq,      MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_rst,      MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = -1} },
        { MP_QSTR_mdc,      MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 23} },
        { MP_QSTR_mdio,     MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 18} },
        { MP_QSTR_phy_addr, MP_ARG_KW_ONLY | MP_ARG_INT,  {.u_int = 1} },
        { MP_QSTR_dhcp,     MP_ARG_KW_ONLY | MP_ARG_BOOL, {.u_bool = true} },
    };
    mp_arg_val_t vals[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, vals);

    hal_eth_hw_cfg_t hw;
    memset(&hw, 0, sizeof(hw));
    hw.driver_name = mp_obj_str_get_str(vals[ARG_driver].u_obj);
    hw.is_rmii = (strcmp(hw.driver_name, "lan8720") == 0 || strcmp(hw.driver_name, "ip101") == 0 ||
                  strcmp(hw.driver_name, "rtl8201") == 0 || strcmp(hw.driver_name, "dp83848") == 0 ||
                  strcmp(hw.driver_name, "ksz8041") == 0);
    hw.spi_host = (int8_t)vals[ARG_spi_host].u_int;
    hw.cs_gpio = (int8_t)vals[ARG_cs].u_int;
    hw.irq_gpio = (int8_t)vals[ARG_irq].u_int;
    hw.rst_gpio = (int8_t)vals[ARG_rst].u_int;
    hw.mdc_gpio = (int8_t)vals[ARG_mdc].u_int;
    hw.mdio_gpio = (int8_t)vals[ARG_mdio].u_int;
    hw.phy_addr = (int8_t)vals[ARG_phy_addr].u_int;
    hw.dhcp = vals[ARG_dhcp].u_bool;
    const char *port = (vals[ARG_port].u_obj != mp_const_none)
        ? mp_obj_str_get_str(vals[ARG_port].u_obj) : NULL;
    hal_check_err(hal_net_attach_eth(&hw, port));
    return mp_const_true;
#else
    (void)n_args; (void)pos_args; (void)kw_args;
    mp_raise_OSError(MP_EOPNOTSUPP);
#endif
}
MP_DEFINE_CONST_FUN_OBJ_KW(hal_net_attach_eth_obj, 1, net_attach_eth);

static mp_obj_t net_detach_eth(void) {
    hal_check_err(hal_net_detach_eth());
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_net_detach_eth_obj, net_detach_eth);

static mp_obj_t net_attach_usb_ncm(void) {
    hal_check_err(hal_net_attach_usb_ncm());
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_net_attach_usb_ncm_obj, net_attach_usb_ncm);

static mp_obj_t net_set_priority(mp_obj_t iface_obj, mp_obj_t prio_obj) {
    int id = hal_net_iface_from_name(mp_obj_str_get_str(iface_obj));
    if (id < 0) mp_raise_ValueError(MP_ERROR_TEXT("unknown net interface"));
    hal_check_err(hal_net_set_priority((hal_net_iface_id_t)id, (uint8_t)mp_obj_get_int(prio_obj)));
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_2(hal_net_set_priority_obj, net_set_priority);

static mp_obj_t net_set_bridge_ifaces(mp_obj_t list_obj) {
    size_t len = 0;
    mp_obj_t *items = NULL;
    mp_obj_get_array(list_obj, &len, &items);
    uint32_t mask = 0u;
    for (size_t i = 0; i < len; ++i) {
        int id = hal_net_iface_from_name(mp_obj_str_get_str(items[i]));
        if (id >= 0) mask |= HAL_NET_IF_BIT(id);
    }
    hal_check_err(hal_net_set_bridge_mask(mask));
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_1(hal_net_set_bridge_ifaces_obj, net_set_bridge_ifaces);

static mp_obj_t net_set_static_ip(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    int id = hal_net_iface_from_name(mp_obj_str_get_str(args[0]));
    if (id < 0) mp_raise_ValueError(MP_ERROR_TEXT("unknown net interface"));
    uint32_t ip = parse_ipv4_str(mp_obj_str_get_str(args[1]));
    uint32_t nm = parse_ipv4_str(mp_obj_str_get_str(args[2]));
    uint32_t gw = parse_ipv4_str(mp_obj_str_get_str(args[3]));
    hal_check_err(hal_net_set_static_ip((hal_net_iface_id_t)id, ip, nm, gw));
    return mp_const_true;
}
MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(hal_net_set_static_ip_obj, 4, 4, net_set_static_ip);

static mp_obj_t net_interfaces(void) {
    const hal_net_route_table_t *rt = hal_net_route_table();
    mp_obj_t out = mp_obj_new_dict(HAL_NET_IF_MAX);
    for (int i = 0; i < HAL_NET_IF_MAX; ++i) {
        const hal_net_iface_state_t *st = &rt->ifaces[i];
        mp_obj_t d = mp_obj_new_dict(6);
        wdict_put(d, "present", mp_obj_new_bool(st->present));
        wdict_put(d, "link_up", mp_obj_new_bool(st->link_up));
        wdict_put(d, "has_ip", mp_obj_new_bool(st->has_ip));
        wdict_put(d, "priority", MP_OBJ_NEW_SMALL_INT(st->priority));
        wdict_put(d, "ip", format_ipv4(st->ipv4));
        wdict_put(d, "bridge_allowed", mp_obj_new_bool(hal_net_bridge_allowed(rt, (hal_net_iface_id_t)i)));
        wdict_put(out, hal_net_iface_name((hal_net_iface_id_t)i), d);
    }
    return out;
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_net_interfaces_obj, net_interfaces);

static mp_obj_t net_active_route(void) {
    const hal_net_route_table_t *rt = hal_net_route_table();
    const char *nm = (rt->active_route >= 0) ? hal_net_iface_name((hal_net_iface_id_t)rt->active_route) : "none";
    return hal_str(nm);
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_net_active_route_obj, net_active_route);

/* --------------------------------------------------------------------------
 * 2. `hal.can` Submodule (Native TWAI + SPI MCP2515 / MCP2518FD)
 * -------------------------------------------------------------------------- */

#if PYLOTOS_HAS_CAN
static mp_obj_t can_open_or_attach(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_driver,
        ARG_tx,
        ARG_rx,
        ARG_bitrate,
        ARG_listen_only,
        ARG_port,
        ARG_spi_host,
        ARG_cs,
        ARG_irq,
    };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_driver,      MP_ARG_OBJ,                  {.u_obj = mp_const_none} },
        { MP_QSTR_tx,          MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
        { MP_QSTR_rx,          MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
        { MP_QSTR_bitrate,     MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 500000} },
        { MP_QSTR_listen_only, MP_ARG_KW_ONLY | MP_ARG_BOOL, {.u_bool = false} },
        { MP_QSTR_port,        MP_ARG_KW_ONLY | MP_ARG_OBJ, {.u_obj = mp_const_none} },
        { MP_QSTR_spi_host,    MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
        { MP_QSTR_cs,          MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
        { MP_QSTR_irq,         MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
    };
    mp_arg_val_t vals[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, vals);

    hal_can_hw_cfg_t hw;
    memset(&hw, 0, sizeof(hw));
    hw.driver_name = (vals[ARG_driver].u_obj != mp_const_none)
        ? mp_obj_str_get_str(vals[ARG_driver].u_obj) : "twai";
    hw.tx_gpio = (int8_t)vals[ARG_tx].u_int;
    hw.rx_gpio = (int8_t)vals[ARG_rx].u_int;
    hw.bitrate_bps = (uint32_t)vals[ARG_bitrate].u_int;
    hw.listen_only = vals[ARG_listen_only].u_bool;
    hw.spi_host = (int8_t)vals[ARG_spi_host].u_int;
    hw.cs_gpio = (int8_t)vals[ARG_cs].u_int;
    hw.irq_gpio = (int8_t)vals[ARG_irq].u_int;
    hw.auto_recover = true;
    const char *port = (vals[ARG_port].u_obj != mp_const_none)
        ? mp_obj_str_get_str(vals[ARG_port].u_obj) : NULL;
    hal_check_err(hal_can_bus_open(&hw, port));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(can_open_obj, 0, can_open_or_attach);

static mp_obj_t can_detach(void) {
    hal_check_err(hal_can_bus_close());
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(can_detach_obj, can_detach);

static mp_obj_t can_set_filter(mp_obj_t id_obj, mp_obj_t mask_obj) {
    hal_check_err(hal_can_bus_set_filter((uint32_t)mp_obj_get_int(id_obj),
                                         (uint32_t)mp_obj_get_int(mask_obj)));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_2(can_set_filter_obj, can_set_filter);

static mp_obj_t can_bus_send(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t data;
    mp_get_buffer_raise(args[1], &data, MP_BUFFER_READ);
    if (data.len > HAL_CAN_MAX_DATA_LEN) {
        mp_raise_ValueError(MP_ERROR_TEXT("CAN payload > 64 bytes"));
    }
    hal_can_msg_t m;
    memset(&m, 0, sizeof(m));
    m.id = (uint32_t)mp_obj_get_int(args[0]);
    m.dlc = (uint8_t)data.len;
    m.extended = (n_args >= 3) ? mp_obj_is_true(args[2]) : (m.id > 0x7FFu);
    m.rtr = (n_args >= 4) ? mp_obj_is_true(args[3]) : false;
    m.fd = (n_args >= 5) ? mp_obj_is_true(args[4]) : (data.len > 8u);
    if (data.len > 0) memcpy(m.data, data.buf, data.len);
    hal_check_err(hal_can_bus_send(&m, 50));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(can_bus_send_obj, 2, 5, can_bus_send);

static mp_obj_t can_bus_recv_into(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_WRITE);
    uint32_t to = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 0;
    hal_can_msg_t m;
    esp_err_t err = hal_can_bus_recv(&m, to);
    if (err == ESP_ERR_TIMEOUT) return mp_const_none;
    hal_check_err(err);
    size_t n = (m.dlc < buf.len) ? m.dlc : buf.len;
    if (n > 0) memcpy(buf.buf, m.data, n);
    mp_obj_t tup[3] = {
        mp_obj_new_int_from_uint(m.id),
        MP_OBJ_NEW_SMALL_INT((mp_int_t)n),
        mp_obj_new_bool(m.extended),
    };
    return mp_obj_new_tuple(3, tup);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(can_bus_recv_into_obj, 1, 2, can_bus_recv_into);

static mp_obj_t can_recover(void) {
    hal_check_err(hal_can_bus_recover());
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(can_recover_obj, can_recover);
#else /* !PYLOTOS_HAS_CAN */
#define can_open_obj          hal_stub_notsup_kw_obj
#define can_detach_obj        hal_stub_true_0_obj
#define can_set_filter_obj    hal_stub_notsup_obj
#define can_bus_send_obj      hal_stub_notsup_obj
#define can_bus_recv_into_obj hal_stub_notsup_obj
#define can_recover_obj       hal_stub_notsup_obj
#endif /* PYLOTOS_HAS_CAN */

static mp_obj_t can_stats(void) {
    mp_obj_t d = mp_obj_new_dict(6);
#if PYLOTOS_HAS_CAN
    const hal_can_ring_t *r = hal_can_bus_ring();
    wdict_put(d, "active", mp_obj_new_bool(hal_can_bus_active()));
    wdict_put(d, "driver", hal_str(hal_can_bus_driver()));
    wdict_put(d, "tx_count", mp_obj_new_int_from_uint(hal_can_bus_tx_count()));
    wdict_put(d, "rx_total", mp_obj_new_int_from_uint(r->rx_total));
    wdict_put(d, "rx_dropped", mp_obj_new_int_from_uint(r->rx_dropped));
    wdict_put(d, "bus_off", mp_obj_new_int_from_uint(hal_can_bus_off_count()));
#else
    wdict_put(d, "active", mp_const_false);
    wdict_put(d, "driver", hal_str("none"));
    wdict_put(d, "tx_count", MP_OBJ_NEW_SMALL_INT(0));
    wdict_put(d, "rx_total", MP_OBJ_NEW_SMALL_INT(0));
    wdict_put(d, "rx_dropped", MP_OBJ_NEW_SMALL_INT(0));
    wdict_put(d, "bus_off", MP_OBJ_NEW_SMALL_INT(0));
#endif
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(can_stats_obj, can_stats);

static const mp_rom_map_elem_t hal_can_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),   MP_ROM_QSTR(MP_QSTR_can) },
    { MP_ROM_QSTR(MP_QSTR_open),       MP_ROM_PTR(&can_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_attach),     MP_ROM_PTR(&can_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_detach),     MP_ROM_PTR(&can_detach_obj) },
    { MP_ROM_QSTR(MP_QSTR_close),      MP_ROM_PTR(&can_detach_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_filter), MP_ROM_PTR(&can_set_filter_obj) },
    { MP_ROM_QSTR(MP_QSTR_send),       MP_ROM_PTR(&can_bus_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_recv_into),  MP_ROM_PTR(&can_bus_recv_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_recover),    MP_ROM_PTR(&can_recover_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats),      MP_ROM_PTR(&can_stats_obj) },
};
static MP_DEFINE_CONST_DICT(hal_can_dict, hal_can_globals);
const mp_obj_module_t hal_submod_can = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_can_dict,
};

/* --------------------------------------------------------------------------
 * 3. `hal.rs485` Submodule (Hardware DE/RE Half-Duplex UART & DMX512)
 * -------------------------------------------------------------------------- */

#if PYLOTOS_HAS_RS485
static mp_obj_t rs485_open_or_attach(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_uart,
        ARG_tx,
        ARG_rx,
        ARG_de,
        ARG_baudrate,
        ARG_parity,
        ARG_stop_bits,
        ARG_turnaround,
        ARG_port,
    };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_uart,       MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 1} },
        { MP_QSTR_tx,         MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
        { MP_QSTR_rx,         MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
        { MP_QSTR_de,         MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = -1} },
        { MP_QSTR_baudrate,   MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 9600} },
        { MP_QSTR_parity,     MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 0} },
        { MP_QSTR_stop_bits,  MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 1} },
        { MP_QSTR_turnaround, MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 0} },
        { MP_QSTR_port,       MP_ARG_KW_ONLY | MP_ARG_OBJ, {.u_obj = mp_const_none} },
    };
    mp_arg_val_t vals[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, vals);

    hal_rs485_hw_cfg_t hw;
    memset(&hw, 0, sizeof(hw));
    hw.uart_port = (int8_t)vals[ARG_uart].u_int;
    hw.tx_gpio = (int8_t)vals[ARG_tx].u_int;
    hw.rx_gpio = (int8_t)vals[ARG_rx].u_int;
    hw.de_gpio = (int8_t)vals[ARG_de].u_int;
    hw.baudrate = (uint32_t)vals[ARG_baudrate].u_int;
    hw.parity = (uint8_t)vals[ARG_parity].u_int;
    hw.stop_bits = (uint8_t)vals[ARG_stop_bits].u_int;
    hw.turnaround_us = (uint16_t)vals[ARG_turnaround].u_int;
    const char *port = (vals[ARG_port].u_obj != mp_const_none)
        ? mp_obj_str_get_str(vals[ARG_port].u_obj) : NULL;
    hal_check_err(hal_rs485_open(&hw, port));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(rs485_open_obj, 0, rs485_open_or_attach);

static mp_obj_t rs485_close(void) {
    hal_check_err(hal_rs485_close());
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(rs485_close_obj, rs485_close);

static mp_obj_t rs485_write(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t data;
    mp_get_buffer_raise(args[0], &data, MP_BUFFER_READ);
    uint32_t to = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 50;
    int32_t n = hal_rs485_write((const uint8_t *)data.buf, data.len, to);
    if (n < 0) mp_raise_OSError(MP_EIO);
    return mp_obj_new_int(n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rs485_write_obj, 1, 2, rs485_write);

static mp_obj_t rs485_read_into(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[0], &buf, MP_BUFFER_WRITE);
    uint32_t to = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 20;
    int32_t n = hal_rs485_read_into((uint8_t *)buf.buf, buf.len, to);
    if (n < 0) mp_raise_OSError(MP_EIO);
    return mp_obj_new_int(n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rs485_read_into_obj, 1, 2, rs485_read_into);

static mp_obj_t rs485_tx_break(size_t n_args, const mp_obj_t *args) {
    uint32_t b = (n_args >= 1) ? (uint32_t)mp_obj_get_int(args[0]) : 92;
    uint32_t m = (n_args >= 2) ? (uint32_t)mp_obj_get_int(args[1]) : 12;
    hal_check_err(hal_rs485_tx_break(b, m));
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(rs485_tx_break_obj, 0, 2, rs485_tx_break);
#else /* !PYLOTOS_HAS_RS485 */
#define rs485_open_obj      hal_stub_notsup_kw_obj
#define rs485_close_obj     hal_stub_true_0_obj
#define rs485_write_obj     hal_stub_eio_obj
#define rs485_read_into_obj hal_stub_eio_obj
#define rs485_tx_break_obj  hal_stub_notsup_obj
#endif /* PYLOTOS_HAS_RS485 */

static mp_obj_t rs485_stats(void) {
    mp_obj_t d = mp_obj_new_dict(6);
#if PYLOTOS_HAS_RS485
    const hal_rs485_ring_t *r = hal_rs485_ring();
    wdict_put(d, "active", mp_obj_new_bool(hal_rs485_active()));
    wdict_put(d, "tx_bytes", mp_obj_new_int_from_uint(r->tx_bytes));
    wdict_put(d, "rx_bytes", mp_obj_new_int_from_uint(r->rx_bytes));
    wdict_put(d, "rx_dropped", mp_obj_new_int_from_uint(r->rx_dropped));
    wdict_put(d, "framing_errors", mp_obj_new_int_from_uint(r->framing_errors));
    wdict_put(d, "parity_errors", mp_obj_new_int_from_uint(r->parity_errors));
#else
    wdict_put(d, "active", mp_const_false);
    wdict_put(d, "tx_bytes", MP_OBJ_NEW_SMALL_INT(0));
    wdict_put(d, "rx_bytes", MP_OBJ_NEW_SMALL_INT(0));
    wdict_put(d, "rx_dropped", MP_OBJ_NEW_SMALL_INT(0));
    wdict_put(d, "framing_errors", MP_OBJ_NEW_SMALL_INT(0));
    wdict_put(d, "parity_errors", MP_OBJ_NEW_SMALL_INT(0));
#endif
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(rs485_stats_obj, rs485_stats);

static const mp_rom_map_elem_t hal_rs485_globals[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),  MP_ROM_QSTR(MP_QSTR_rs485) },
    { MP_ROM_QSTR(MP_QSTR_open),      MP_ROM_PTR(&rs485_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_attach),    MP_ROM_PTR(&rs485_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_detach),    MP_ROM_PTR(&rs485_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_close),     MP_ROM_PTR(&rs485_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_write),     MP_ROM_PTR(&rs485_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_read_into), MP_ROM_PTR(&rs485_read_into_obj) },
    { MP_ROM_QSTR(MP_QSTR_tx_break),  MP_ROM_PTR(&rs485_tx_break_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats),     MP_ROM_PTR(&rs485_stats_obj) },
};
static MP_DEFINE_CONST_DICT(hal_rs485_dict, hal_rs485_globals);
const mp_obj_module_t hal_submod_rs485 = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&hal_rs485_dict,
};

/* --------------------------------------------------------------------------
 * 4. Soft-Reset Cleanup & `hal.describe()["wired"]`
 * -------------------------------------------------------------------------- */

static mp_obj_t hal_py_wired_reset_app_handles(void) {
    return mp_obj_new_int_from_uint(hal_wired_reset_app_handles());
}
MP_DEFINE_CONST_FUN_OBJ_0(hal_py_wired_reset_app_handles_obj, hal_py_wired_reset_app_handles);

mp_obj_t hal_build_wired_dict(void) {
    const hal_net_route_table_t *rt = hal_net_route_table();
    mp_obj_t d = mp_obj_new_dict(6);
    const char *act = (rt->active_route >= 0) ? hal_net_iface_name((hal_net_iface_id_t)rt->active_route) : "none";
    wdict_put(d, "active_route", hal_str(act));
    wdict_put(d, "failover_count", mp_obj_new_int_from_uint(rt->failover_count));
#if PYLOTOS_HAS_CAN
    wdict_put(d, "can_active", mp_obj_new_bool(hal_can_bus_active()));
#else
    wdict_put(d, "can_active", mp_const_false);
#endif
#if PYLOTOS_HAS_RS485
    wdict_put(d, "rs485_active", mp_obj_new_bool(hal_rs485_active()));
#else
    wdict_put(d, "rs485_active", mp_const_false);
#endif
#if CONFIG_IDF_TARGET_ESP32
    wdict_put(d, "rmii_capable", mp_const_true);
#else
    wdict_put(d, "rmii_capable", mp_const_false);
#endif
#if CONFIG_IDF_TARGET_ESP32S3
    wdict_put(d, "usb_ncm_capable", mp_const_true);
#else
    wdict_put(d, "usb_ncm_capable", mp_const_false);
#endif
    return d;
}
