/**
 * @file hal_wired_core.h
 * @brief Portable C11 core logic for PylotOS Wired Network & Fieldbus C HAL:
 *        - Multi-interface `hal.net` routing, priority & hot-plug failover (`eth_rmii`, `eth_spi`, `usb_ncm`, `wifi_sta`, `ppp_uart`)
 *        - Interface-level Bridge/OTA access policy bitmask
 *        - Hardware/software CAN 2.0B & CAN FD (64 B) acceptance filter + SPSC ringbuffer
 *        - Zero-copy RS-485 half-duplex frame ringbuffer with framing/parity error telemetry
 *
 * Zero ESP-IDF dependencies — compiles and unit-tests natively under `gcc -std=c11 -Wall -Wextra -Werror`.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ==========================================================================
 * 1. Multi-Interface `hal.net` Routing, Priority & Hot-Plug Failover
 * ========================================================================== */

typedef enum {
    HAL_NET_IF_WIFI_STA = 0,
    HAL_NET_IF_ETH_SPI  = 1, /**< W5500 / DM9051 / KSZ8851SNL */
    HAL_NET_IF_ETH_RMII = 2, /**< Classic ESP32 native EMAC (LAN8720/IP101/...) */
    HAL_NET_IF_USB_NCM  = 3, /**< ESP32-S3 TinyUSB CDC-NCM */
    HAL_NET_IF_PPP_UART = 4, /**< Serial PPP over UART / Cellular modem */
    HAL_NET_IF_MAX      = 5,
} hal_net_iface_id_t;

#define HAL_NET_IF_BIT(id) (1u << (unsigned)(id))
#define HAL_NET_IF_ALL_MASK ((1u << HAL_NET_IF_MAX) - 1u)

typedef struct {
    bool present;
    bool link_up;
    bool has_ip;
    bool dhcp;
    uint8_t priority; /**< Higher number = higher default-route preference */
    uint32_t ipv4;    /**< Network byte order or packed a.b.c.d */
    uint32_t netmask;
    uint32_t gateway;
    uint32_t link_changes;
    char driver[16];
} hal_net_iface_state_t;

typedef struct {
    hal_net_iface_state_t ifaces[HAL_NET_IF_MAX];
    int8_t active_route;      /**< Currently selected default route (`hal_net_iface_id_t` or -1) */
    uint32_t bridge_if_mask;  /**< Allowed interfaces for `:8266` Bridge & OTA (`HAL_NET_IF_ALL_MASK` default) */
    uint32_t failover_count;
} hal_net_route_table_t;

static inline const char *hal_net_iface_name(hal_net_iface_id_t id) {
    switch (id) {
        case HAL_NET_IF_WIFI_STA: return "wifi_sta";
        case HAL_NET_IF_ETH_SPI:  return "eth_spi";
        case HAL_NET_IF_ETH_RMII: return "eth_rmii";
        case HAL_NET_IF_USB_NCM:  return "usb_ncm";
        case HAL_NET_IF_PPP_UART: return "ppp_uart";
        default:                  return "none";
    }
}

static inline int hal_net_iface_from_name(const char *name) {
    if (!name) return -1;
    if (strcmp(name, "wifi") == 0 || strcmp(name, "wifi_sta") == 0) return HAL_NET_IF_WIFI_STA;
    if (strcmp(name, "eth") == 0 || strcmp(name, "eth_spi") == 0 || strcmp(name, "w5500") == 0) return HAL_NET_IF_ETH_SPI;
    if (strcmp(name, "eth_rmii") == 0 || strcmp(name, "rmii") == 0) return HAL_NET_IF_ETH_RMII;
    if (strcmp(name, "usb_ncm") == 0 || strcmp(name, "usb") == 0 || strcmp(name, "ncm") == 0) return HAL_NET_IF_USB_NCM;
    if (strcmp(name, "ppp") == 0 || strcmp(name, "ppp_uart") == 0) return HAL_NET_IF_PPP_UART;
    return -1;
}

static inline void hal_net_route_init(hal_net_route_table_t *rt) {
    if (!rt) return;
    memset(rt, 0, sizeof(*rt));
    rt->active_route = -1;
    rt->bridge_if_mask = HAL_NET_IF_ALL_MASK;
    /* Default PylotOS priority: RMII Eth (100) > SPI Eth (90) > USB-NCM (80) > Wi-Fi STA (50) > PPP (20) */
    rt->ifaces[HAL_NET_IF_ETH_RMII].priority = 100;
    rt->ifaces[HAL_NET_IF_ETH_SPI].priority  = 90;
    rt->ifaces[HAL_NET_IF_USB_NCM].priority  = 80;
    rt->ifaces[HAL_NET_IF_WIFI_STA].priority = 50;
    rt->ifaces[HAL_NET_IF_PPP_UART].priority = 20;
    rt->ifaces[HAL_NET_IF_WIFI_STA].present  = true;
    rt->ifaces[HAL_NET_IF_WIFI_STA].dhcp     = true;
    memcpy(rt->ifaces[HAL_NET_IF_WIFI_STA].driver, "esp_wifi", 9);
}

static inline int8_t hal_net_route_recompute(hal_net_route_table_t *rt) {
    if (!rt) return -1;
    int8_t best = -1;
    uint8_t best_prio = 0;
    for (int i = 0; i < HAL_NET_IF_MAX; ++i) {
        const hal_net_iface_state_t *st = &rt->ifaces[i];
        if (st->present && st->link_up && st->has_ip) {
            if (best < 0 || st->priority > best_prio) {
                best = (int8_t)i;
                best_prio = st->priority;
            }
        }
    }
    if (best != rt->active_route) {
        if (rt->active_route >= 0 && best >= 0) {
            rt->failover_count++;
        }
        rt->active_route = best;
    }
    return best;
}

static inline int8_t hal_net_route_set_link(hal_net_route_table_t *rt, hal_net_iface_id_t id,
                                          bool link_up, bool has_ip, uint32_t ipv4) {
    if (!rt || id < 0 || id >= HAL_NET_IF_MAX) return -1;
    hal_net_iface_state_t *st = &rt->ifaces[id];
    st->present = true;
    if (st->link_up != link_up) {
        st->link_changes++;
    }
    st->link_up = link_up;
    st->has_ip = link_up && has_ip;
    st->ipv4 = st->has_ip ? ipv4 : 0u;
    return hal_net_route_recompute(rt);
}

static inline bool hal_net_bridge_allowed(const hal_net_route_table_t *rt, hal_net_iface_id_t id) {
    if (!rt || id < 0 || id >= HAL_NET_IF_MAX) return false;
    return (rt->bridge_if_mask & HAL_NET_IF_BIT(id)) != 0u;
}

/* ==========================================================================
 * 2. CAN 2.0B / CAN FD (up to 64 B) Acceptance Filter & SPSC Ringbuffer
 * ========================================================================== */

#define HAL_CAN_MAX_DATA_LEN 64u

typedef struct {
    uint32_t id;
    uint32_t timestamp_ms;
    uint8_t dlc;
    bool extended;
    bool rtr;
    bool fd;
    bool brs; /**< Bit Rate Switch for CAN FD */
    uint8_t data[HAL_CAN_MAX_DATA_LEN];
} hal_can_msg_t;

typedef struct {
    hal_can_msg_t *slots;
    uint16_t capacity;
    volatile uint16_t head;
    volatile uint16_t tail;
    volatile uint32_t rx_total;
    volatile uint32_t rx_dropped;
    volatile uint32_t rx_filtered;
    uint32_t accept_id;
    uint32_t accept_mask; /**< 0 = accept all; non-zero requires `(id & mask) == (accept_id & mask)` */
} hal_can_ring_t;

static inline void hal_can_ring_init(hal_can_ring_t *r, hal_can_msg_t *storage, uint16_t capacity) {
    if (!r) return;
    memset(r, 0, sizeof(*r));
    r->slots = storage;
    r->capacity = capacity;
}

static inline void hal_can_ring_set_filter(hal_can_ring_t *r, uint32_t accept_id, uint32_t accept_mask) {
    if (!r) return;
    r->accept_id = accept_id;
    r->accept_mask = accept_mask;
}

static inline bool hal_can_ring_matches(const hal_can_ring_t *r, uint32_t id) {
    if (!r || r->accept_mask == 0u) return true;
    return (id & r->accept_mask) == (r->accept_id & r->accept_mask);
}

static inline uint16_t hal_can_ring_count(const hal_can_ring_t *r) {
    if (!r || r->capacity == 0u) return 0u;
    uint16_t h = r->head;
    uint16_t t = r->tail;
    return (uint16_t)((h >= t) ? (h - t) : (r->capacity - t + h));
}

static inline bool hal_can_ring_push(hal_can_ring_t *r, const hal_can_msg_t *msg) {
    if (!r || !r->slots || r->capacity < 2u || !msg) return false;
    if (!hal_can_ring_matches(r, msg->id)) {
        r->rx_filtered++;
        return false;
    }
    uint16_t h = r->head;
    uint16_t next = (uint16_t)((h + 1u) % r->capacity);
    if (next == r->tail) {
        r->rx_dropped++;
        return false;
    }
    hal_can_msg_t *dst = &r->slots[h];
    *dst = *msg;
    if (dst->dlc > HAL_CAN_MAX_DATA_LEN) {
        dst->dlc = HAL_CAN_MAX_DATA_LEN;
    }
    r->head = next;
    r->rx_total++;
    return true;
}

static inline bool hal_can_ring_pop(hal_can_ring_t *r, hal_can_msg_t *out) {
    if (!r || !r->slots || r->capacity < 2u || !out) return false;
    uint16_t t = r->tail;
    if (t == r->head) return false;
    *out = r->slots[t];
    r->tail = (uint16_t)((t + 1u) % r->capacity);
    return true;
}

/* ==========================================================================
 * 3. RS-485 Half-Duplex Byte/Frame Ringbuffer & Error Counters
 * ========================================================================== */

typedef struct {
    uint8_t *buf;
    uint16_t capacity;
    volatile uint16_t head;
    volatile uint16_t tail;
    volatile uint32_t rx_bytes;
    volatile uint32_t tx_bytes;
    volatile uint32_t rx_dropped;
    volatile uint32_t framing_errors;
    volatile uint32_t parity_errors;
} hal_rs485_ring_t;

static inline void hal_rs485_ring_init(hal_rs485_ring_t *r, uint8_t *storage, uint16_t capacity) {
    if (!r) return;
    memset(r, 0, sizeof(*r));
    r->buf = storage;
    r->capacity = capacity;
}

static inline uint16_t hal_rs485_ring_avail(const hal_rs485_ring_t *r) {
    if (!r || r->capacity == 0u) return 0u;
    uint16_t h = r->head;
    uint16_t t = r->tail;
    return (uint16_t)((h >= t) ? (h - t) : (r->capacity - t + h));
}

static inline size_t hal_rs485_ring_push(hal_rs485_ring_t *r, const uint8_t *data, size_t len) {
    if (!r || !r->buf || r->capacity < 2u || !data) return 0u;
    size_t pushed = 0u;
    for (size_t i = 0; i < len; ++i) {
        uint16_t h = r->head;
        uint16_t next = (uint16_t)((h + 1u) % r->capacity);
        if (next == r->tail) {
            r->rx_dropped += (uint32_t)(len - i);
            break;
        }
        r->buf[h] = data[i];
        r->head = next;
        pushed++;
    }
    r->rx_bytes += (uint32_t)pushed;
    return pushed;
}

static inline size_t hal_rs485_ring_pop_into(hal_rs485_ring_t *r, uint8_t *dst, size_t max_len) {
    if (!r || !r->buf || r->capacity < 2u || !dst || max_len == 0u) return 0u;
    size_t got = 0u;
    while (got < max_len) {
        uint16_t t = r->tail;
        if (t == r->head) break;
        dst[got++] = r->buf[t];
        r->tail = (uint16_t)((t + 1u) % r->capacity);
    }
    return got;
}

#ifdef __cplusplus
}
#endif
