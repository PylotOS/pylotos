/**
 * @file hal_wired.h
 * @brief PylotOS Wired Network & Industrial Fieldbus C HAL vtables (`hal.net`, `hal.can`, `hal.rs485`).
 *
 * Aligns symmetrically with `hal_wireless.h`:
 * - `hal.net` (`HAL_OWNER_OS`): W5500/DM9051/KSZ8851SNL SPI Ethernet, Classic ESP32 RMII EMAC
 *   (`LAN8720`/`IP101`/`RTL8201`/`DP83848`/`KSZ8041`), ESP32-S3 USB-NCM, and default-route failover.
 * - `hal.can` (`HAL_OWNER_APP`): Native ESP-IDF TWAI + external SPI `MCP2515`/`MCP2518FD` with
 *   hardware acceptance filter, bus-off recovery, zero-copy `recv_into`, and soft-reset cleanup.
 * - `hal.rs485` (`HAL_OWNER_APP`): Hardware DE/RE `UART_MODE_RS485_HALF_DUPLEX` for Modbus RTU & DMX512.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"
#include "hal_wired_core.h"
#include "hal_wireless.h"

#ifdef __cplusplus
extern "C" {
#endif

/* --------------------------------------------------------------------------
 * 1. `hal.net` Wired Ethernet (SPI W5500 / RMII EMAC) & USB-NCM (`HAL_OWNER_OS`)
 * -------------------------------------------------------------------------- */

typedef struct {
    const char *driver_name; /**< "w5500", "dm9051", "ksz8851", "lan8720", "ip101", "rtl8201", "dp83848", "ksz8041" */
    bool is_rmii;            /**< False = SPI Ethernet, True = ESP32 native RMII EMAC */
    int8_t spi_host;         /**< `1`=SPI2, `2`=SPI3 (SPI Ethernet only) */
    int8_t cs_gpio;
    int8_t irq_gpio;
    int8_t rst_gpio;
    int32_t spi_clock_hz;    /**< Default 20 MHz for W5500 */
    /* RMII pins (Classic ESP32 only) */
    int8_t mdc_gpio;
    int8_t mdio_gpio;
    int8_t phy_addr;
    int8_t rmii_clk_gpio;    /**< 0, 16, or 17 */
    bool dhcp;
    uint32_t static_ipv4;
    uint32_t static_netmask;
    uint32_t static_gateway;
} hal_eth_hw_cfg_t;

typedef struct {
    const char *driver_name;
    esp_err_t (*init)(const hal_eth_hw_cfg_t *hw);
    esp_err_t (*deinit)(void);
    esp_err_t (*set_static_ip)(uint32_t ipv4, uint32_t netmask, uint32_t gateway);
    bool (*is_link_up)(void);
} hal_net_eth_ops_t;

hal_net_route_table_t *hal_net_route_table(void);
esp_err_t hal_net_attach_eth(const hal_eth_hw_cfg_t *hw, const char *port_name);
esp_err_t hal_net_detach_eth(void);
esp_err_t hal_net_attach_usb_ncm(void);
esp_err_t hal_net_set_priority(hal_net_iface_id_t id, uint8_t priority);
esp_err_t hal_net_set_bridge_mask(uint32_t iface_mask);
esp_err_t hal_net_set_static_ip(hal_net_iface_id_t id, uint32_t ipv4, uint32_t netmask, uint32_t gateway);
void hal_net_notify_wifi_link(bool connected, uint32_t ipv4);

/* --------------------------------------------------------------------------
 * 2. `hal.can` Unified Bus Vtable (Native TWAI + SPI MCP2515 / MCP2518FD)
 * -------------------------------------------------------------------------- */

typedef enum {
    HAL_CAN_PARAM_BITRATE      = 1, /**< Nominal bitrate in bps (125k, 250k, 500k, 1M) */
    HAL_CAN_PARAM_DATA_BITRATE = 2, /**< CAN FD data phase bitrate (MCP2518FD) */
    HAL_CAN_PARAM_LISTEN_ONLY  = 3, /**< 0 = normal, 1 = listen-only */
    HAL_CAN_PARAM_AUTO_RECOVER = 4, /**< 0 = manual, 1 = auto bus-off recovery */
} hal_can_param_id_t;

typedef struct {
    const char *driver_name; /**< "twai", "mcp2515", "mcp2518fd" */
    int8_t tx_gpio;
    int8_t rx_gpio;
    int8_t spi_host;         /**< SPI host for MCP2515/MCP2518FD (`-1` for native TWAI) */
    int8_t cs_gpio;
    int8_t irq_gpio;
    uint32_t bitrate_bps;
    uint32_t data_bitrate_bps;
    bool listen_only;
    bool auto_recover;
} hal_can_hw_cfg_t;

typedef struct {
    const char *driver_name;
    esp_err_t (*init)(const hal_can_hw_cfg_t *hw);
    esp_err_t (*deinit)(void);
    esp_err_t (*send)(const hal_can_msg_t *msg, uint32_t timeout_ms);
    esp_err_t (*poll_rx)(hal_can_ring_t *ring);
    esp_err_t (*set_filter)(uint32_t accept_id, uint32_t accept_mask);
    esp_err_t (*recover)(void);
    esp_err_t (*set_param)(hal_can_param_id_t key, int32_t val);
    esp_err_t (*get_param)(hal_can_param_id_t key, int32_t *out_val);
} hal_can_ops_t;

esp_err_t hal_can_bus_open(const hal_can_hw_cfg_t *hw, const char *port_name);
esp_err_t hal_can_bus_close(void);
esp_err_t hal_can_bus_set_filter(uint32_t accept_id, uint32_t accept_mask);
esp_err_t hal_can_bus_send(const hal_can_msg_t *msg, uint32_t timeout_ms);
esp_err_t hal_can_bus_recv(hal_can_msg_t *out_msg, uint32_t timeout_ms);
esp_err_t hal_can_bus_recover(void);
esp_err_t hal_can_bus_set_param(hal_can_param_id_t key, int32_t val);
esp_err_t hal_can_bus_get_param(hal_can_param_id_t key, int32_t *out_val);
const hal_can_ring_t *hal_can_bus_ring(void);
bool hal_can_bus_active(void);
const char *hal_can_bus_driver(void);
uint32_t hal_can_bus_off_count(void);
uint32_t hal_can_bus_tx_count(void);

/* --------------------------------------------------------------------------
 * 3. `hal.rs485` Hardware DE/RE Half-Duplex UART (`HAL_OWNER_APP`)
 * -------------------------------------------------------------------------- */

typedef enum {
    HAL_RS485_PARAM_BAUDRATE     = 1, /**< e.g. 9600, 19200, 115200, 250000 (DMX512) */
    HAL_RS485_PARAM_PARITY       = 2, /**< 0=None, 1=Even, 2=Odd */
    HAL_RS485_PARAM_STOP_BITS    = 3, /**< 1 or 2 (DMX512 uses 2) */
    HAL_RS485_PARAM_TURNAROUND_US = 4, /**< Guard turnaround delay in microseconds */
} hal_rs485_param_id_t;

typedef struct {
    int8_t uart_port;
    int8_t tx_gpio;
    int8_t rx_gpio;
    int8_t de_gpio;          /**< Hardware RTS/DE direction pin (`-1` if auto-direction transceiver) */
    uint32_t baudrate;
    uint8_t parity;          /**< 0=None, 1=Even, 2=Odd */
    uint8_t stop_bits;       /**< 1 or 2 */
    uint16_t turnaround_us;
} hal_rs485_hw_cfg_t;

typedef struct {
    const char *driver_name;
    esp_err_t (*init)(const hal_rs485_hw_cfg_t *hw);
    esp_err_t (*deinit)(void);
    int32_t (*write)(const uint8_t *data, size_t len, uint32_t timeout_ms);
    esp_err_t (*tx_break)(uint32_t break_us, uint32_t mab_us);
    esp_err_t (*poll_rx)(hal_rs485_ring_t *ring);
    esp_err_t (*set_param)(hal_rs485_param_id_t key, int32_t val);
    esp_err_t (*get_param)(hal_rs485_param_id_t key, int32_t *out_val);
} hal_rs485_ops_t;

esp_err_t hal_rs485_open(const hal_rs485_hw_cfg_t *hw, const char *port_name);
esp_err_t hal_rs485_close(void);
int32_t hal_rs485_write(const uint8_t *data, size_t len, uint32_t timeout_ms);
int32_t hal_rs485_read_into(uint8_t *dst, size_t max_len, uint32_t timeout_ms);
esp_err_t hal_rs485_tx_break(uint32_t break_us, uint32_t mab_us);
esp_err_t hal_rs485_set_param(hal_rs485_param_id_t key, int32_t val);
esp_err_t hal_rs485_get_param(hal_rs485_param_id_t key, int32_t *out_val);
const hal_rs485_ring_t *hal_rs485_ring(void);
bool hal_rs485_active(void);

/* --------------------------------------------------------------------------
 * 4. Soft-Reset Cleanup (Tears down `HAL_OWNER_APP` CAN/RS-485; preserves `HAL_OWNER_OS` IP!)
 * -------------------------------------------------------------------------- */

size_t hal_wired_reset_app_handles(void);

#ifdef __cplusplus
}
#endif
