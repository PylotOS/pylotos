/**
 * @file hal_wireless.h
 * @brief Master PylotOS Wireless C HAL vtable contract, ownership model, and expansion registry.
 *
 * Implements the three-layer architecture (C HAL <-> C-MP Binding <-> MicroPython):
 * - Typed vtables for `hal.net`, `hal.ble`, `hal.espnow`, `hal.rf`, `hal.nfc`, `hal.ir`,
 *   `hal.gnss`, and `hal.ieee802154`, extended via unified key-value `set_param`/`get_param`.
 * - Zero Python IRQ callbacks: all hardware IRQs push into static C ringbuffers and signal
 *   MicroPython's native `MP_STREAM_POLL` / `mp_hal_wake_main_task_from_isr()`.
 * - Deterministic soft-reset / `stop_app()` cleanup separating `HAL_OWNER_OS` from `HAL_OWNER_APP`.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"
#include "hal_gnss_parser.h"
#include "hal_pin_guard.h"
#include "hal_rf_reg.h"
#include "hal_wireless_ring.h"

#ifdef __cplusplus
extern "C" {
#endif

/** @brief Custom wireless HAL error codes mapped deterministically to Python exceptions. */
#define HAL_ERR_PIN_CONFLICT  ((esp_err_t)0x5101) /**< Maps to `OSError(EBUSY)` */
#define HAL_ERR_REGULATORY    ((esp_err_t)0x5102) /**< Maps to `OSError(EPERM)` */

/** @brief Lifecycle owner tag separating OS background connectivity from user apps. */
typedef enum {
    HAL_OWNER_NONE = 0,
    HAL_OWNER_OS   = 1, /**< Survives user app stop / soft-reset (Wi-Fi, Bridge, OTA) */
    HAL_OWNER_APP  = 2, /**< Deterministically torn down on `stop_app()` & soft-reset */
} hal_wdev_owner_t;

/** @brief Functional wireless subsystem classes exposed under `hal.*`. */
typedef enum {
    HAL_WCLASS_NET        = 0,
    HAL_WCLASS_BLE        = 1,
    HAL_WCLASS_ESPNOW     = 2,
    HAL_WCLASS_RF         = 3,
    HAL_WCLASS_NFC        = 4,
    HAL_WCLASS_IR         = 5,
    HAL_WCLASS_GNSS       = 6,
    HAL_WCLASS_IEEE802154 = 7,
} hal_wdev_class_t;

/** @brief Unified hybrid key-value parameter IDs for `hal.rf` (`set_param` / `get_param`). */
typedef enum {
    HAL_RF_PARAM_SF           = 1,  /**< LoRa spreading factor (`5..12`) */
    HAL_RF_PARAM_BW_HZ        = 2,  /**< Bandwidth in Hz (`125000`, `250000`, `500000`) */
    HAL_RF_PARAM_CR           = 3,  /**< Coding rate (`1`=4/5 .. `4`=4/8) */
    HAL_RF_PARAM_SYNC_WORD    = 4,  /**< Sync word (e.g. `0x12` private, `0x34` LoRaWAN) */
    HAL_RF_PARAM_PREAMBLE     = 5,  /**< Preamble length in symbols */
    HAL_RF_PARAM_CRC          = 6,  /**< Payload CRC enable (`0`/`1`) */
    HAL_RF_PARAM_IQ_INVERT    = 7,  /**< Invert IQ (`0`/`1`) */
    HAL_RF_PARAM_MODULATION   = 8,  /**< 0=LoRa, 1=FSK, 2=GFSK, 3=OOK/ASK */
    HAL_RF_PARAM_WOR_MS       = 9,  /**< Wake-on-Radio duty cycle period in ms (0=off) */
    HAL_RF_PARAM_BITRATE      = 10, /**< FSK/OOK bitrate in bps */
} hal_rf_param_id_t;

/** @brief Hardware wiring for an `hal.rf` radio (onboard or runtime-attached). */
typedef struct {
    const char *driver_name; /**< "sx1262", "cc1101", "sx1276" */
    int8_t spi_host;         /**< `1`=SPI2, `2`=SPI3 */
    int8_t sck_gpio;
    int8_t mosi_gpio;
    int8_t miso_gpio;
    int8_t cs_gpio;
    int8_t rst_gpio;
    int8_t busy_gpio;        /**< SX1262 BUSY pin (`-1` if unused) */
    int8_t irq_gpio;         /**< DIO1 / GDO0 IRQ pin (`-1` if polling) */
    int8_t rf_sw_i2c_port;   /**< Optional I2C expander port for RF switch (`-1` if none) */
    uint8_t rf_sw_i2c_addr;  /**< e.g. `0x43` (`PI4IOE5V6408` on Cardputer ADV Cap LoRa) */
    uint8_t rf_sw_pin;       /**< Expander bit index (`0` = P0 on Cap LoRa-1262) */
    bool dio2_rf_switch;     /**< Use SX1262 DIO2 as automatic RF switch */
    bool dio3_tcxo;          /**< Enable SX1262 DIO3 TCXO supply (Heltec V3, T-Deck) */
} hal_rf_hw_cfg_t;

/** @brief Hardware wiring for an `hal.nfc` reader (`WS1850S`, `MFRC522`, `PN532`). */
typedef struct {
    const char *driver_name; /**< "ws1850s", "mfrc522", "pn532" */
    bool use_spi;            /**< False = I2C, True = SPI */
    int8_t bus_port;         /**< I2C port (`0`/`1`) or SPI host (`1`/`2`) */
    uint8_t i2c_addr;        /**< `0x28` for WS1850S/MFRC522 I2C, `0x24` for PN532 */
    int8_t cs_gpio;          /**< SPI CS (`-1` for I2C) */
    int8_t rst_gpio;         /**< Optional reset GPIO (`-1` if none) */
    int8_t irq_gpio;         /**< Optional IRQ GPIO (`-1` if polling) */
} hal_nfc_hw_cfg_t;

/** @brief Hardware wiring for an `hal.ir` RMT emitter/receiver. */
typedef struct {
    int8_t tx_gpio;
    int8_t rx_gpio;
    uint32_t carrier_hz; /**< Default `38000` Hz */
} hal_ir_hw_cfg_t;

/** @brief Hardware wiring for an `hal.gnss` UART module. */
typedef struct {
    int8_t uart_port;
    int8_t tx_gpio;
    int8_t rx_gpio;
    uint32_t baudrate;
} hal_gnss_hw_cfg_t;

/** @brief Board expansion port declared in `board.json` for pin-guarded runtime `attach()`. */
typedef struct {
    const char *name;      /**< e.g. "grove_a", "ext_cap", "port_c" */
    const char *modes;     /**< Comma-separated modes: "i2c,uart,gpio,rmt" */
    int8_t i2c_port;       /**< `-1` if none */
    int8_t spi_host;       /**< `-1` if none */
    int8_t uart_port;      /**< `-1` if none */
    int8_t pins[6];        /**< Up to 6 expansion GPIOs (`-1` terminated) */
    int8_t rf_sw_i2c_port; /**< Optional expander port (`-1` if none) */
    uint8_t rf_sw_i2c_addr;
    uint8_t rf_sw_pin;
} hal_exp_port_t;

struct hal_wdev;

/** @brief Typed C vtable for Sub-GHz / LoRa packet radios (`hal.rf`). */
typedef struct {
    const char *driver_name;
    esp_err_t (*init)(struct hal_wdev *dev, const hal_rf_hw_cfg_t *hw);
    esp_err_t (*deinit)(struct hal_wdev *dev);
    esp_err_t (*set_freq_hz)(struct hal_wdev *dev, uint32_t freq_hz);
    esp_err_t (*set_tx_power_dbm)(struct hal_wdev *dev, int8_t dbm);
    esp_err_t (*start_tx)(struct hal_wdev *dev, const uint8_t *payload, size_t len, uint32_t timeout_ms);
    esp_err_t (*start_rx)(struct hal_wdev *dev, uint32_t window_ms);
    esp_err_t (*sleep)(struct hal_wdev *dev, bool warm_start);
    esp_err_t (*wakeup)(struct hal_wdev *dev);
    esp_err_t (*set_param)(struct hal_wdev *dev, hal_rf_param_id_t key, int32_t val);
    esp_err_t (*get_param)(struct hal_wdev *dev, hal_rf_param_id_t key, int32_t *out_val);
    esp_err_t (*poll_service)(struct hal_wdev *dev); /**< Drain IRQ/FIFO outside ISR */
} hal_rf_ops_t;

/** @brief Typed C vtable for 13.56 MHz NFC/RFID readers (`hal.nfc`). */
typedef struct {
    const char *driver_name;
    esp_err_t (*init)(struct hal_wdev *dev, const hal_nfc_hw_cfg_t *hw);
    esp_err_t (*deinit)(struct hal_wdev *dev);
    esp_err_t (*poll_tag)(struct hal_wdev *dev, uint8_t *uid_out, size_t uid_cap, size_t *uid_len, uint8_t *sak_out);
    esp_err_t (*read_block)(struct hal_wdev *dev, uint8_t block, uint8_t *out, size_t len);
    esp_err_t (*write_block)(struct hal_wdev *dev, uint8_t block, const uint8_t *data, size_t len);
    esp_err_t (*sleep)(struct hal_wdev *dev);
} hal_nfc_ops_t;

/** @brief Common wireless device descriptor registered in the C HAL registry. */
typedef struct hal_wdev {
    int slot_id;
    hal_wdev_class_t wclass;
    hal_wdev_owner_t owner;
    bool active;
    bool attached_runtime;
    const char *driver_name;
    const void *ops;
    void *driver_ctx;
    hal_wring_t rx_ring;
    uint8_t *rx_storage;
    volatile uint32_t poll_flags; /**< `MP_STREAM_POLL_RD` / `_WR` / `_ERR` bitmask */
    volatile uint32_t tx_count;
    volatile uint32_t err_count;
    uint32_t freq_hz;
    int8_t tx_power_dbm;
    uint8_t sf;
    uint32_t bw_hz;
    uint8_t cr;
    uint16_t preamble;
    bool crc_on;
} hal_wdev_t;

/** @brief Board-level wireless registration passed from `boards/<id>/board_init.c`. */
typedef struct {
    uint64_t reserved_pin_mask;
    const hal_rf_hw_cfg_t *onboard_rf;
    const hal_nfc_hw_cfg_t *onboard_nfc;
    const hal_ir_hw_cfg_t *onboard_ir;
    const hal_gnss_hw_cfg_t *onboard_gnss;
    const hal_exp_port_t *exp_ports;
    size_t exp_port_count;
} hal_wireless_board_cfg_t;

/* --------------------------------------------------------------------------
 * Core Registry, Pin Guard, Coexistence, and Soft-Reset Lifecycle
 * -------------------------------------------------------------------------- */
void hal_wireless_register_board(const hal_wireless_board_cfg_t *cfg);
const hal_wireless_board_cfg_t *hal_wireless_get_board_cfg(void);
hal_pin_guard_t *hal_wireless_pin_guard(void);
hal_rf_reg_state_t *hal_wireless_rf_reg(void);
void hal_wireless_notify_poll(hal_wdev_t *dev, uint32_t flags);
size_t hal_wireless_reset_app_handles(void);
hal_wdev_t *hal_wireless_get_slot(int slot_id);
int hal_wireless_find_by_class(hal_wdev_class_t wclass);

/* --------------------------------------------------------------------------
 * `hal.net` (Wi-Fi 4/6 + iTWT + Coex) & `hal.ble` (NimBLE Coded PHY)
 * -------------------------------------------------------------------------- */
esp_err_t hal_net_set_coex_preference(int prefer);
esp_err_t hal_net_configure_twt(bool enable, uint16_t wake_interval_ms, uint8_t min_wake_ms);
esp_err_t hal_ble_set_coded_phy(bool enable, bool s8_long_range);
bool hal_ble_coded_phy_enabled(void);

/* --------------------------------------------------------------------------
 * `hal.espnow` (ESP-NOW v1/v2 zero-copy C driver)
 * -------------------------------------------------------------------------- */
esp_err_t hal_espnow_open(hal_wdev_owner_t owner);
esp_err_t hal_espnow_close(void);
esp_err_t hal_espnow_add_peer(const uint8_t mac[6], uint8_t channel, const uint8_t *lmk16);
esp_err_t hal_espnow_del_peer(const uint8_t mac[6]);
esp_err_t hal_espnow_send(const uint8_t mac[6], const uint8_t *data, size_t len);
int32_t hal_espnow_recv_into(uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *meta);
hal_wdev_t *hal_espnow_dev(void);

/* --------------------------------------------------------------------------
 * `hal.rf` (SX1262 / CC1101 / Runtime Attach)
 * -------------------------------------------------------------------------- */
extern const hal_rf_ops_t g_hal_rf_sx1262_ops;
extern const hal_rf_ops_t g_hal_rf_cc1101_ops;

esp_err_t hal_rf_open_onboard(hal_wdev_owner_t owner, hal_wdev_t **out_dev);
esp_err_t hal_rf_attach(const hal_rf_hw_cfg_t *hw, const char *port_name, hal_wdev_t **out_dev);
esp_err_t hal_rf_detach(hal_wdev_t *dev);
esp_err_t hal_rf_send(hal_wdev_t *dev, const uint8_t *payload, size_t len, uint32_t timeout_ms);
int32_t hal_rf_recv_into(hal_wdev_t *dev, uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *meta);

/* --------------------------------------------------------------------------
 * `hal.nfc` (WS1850S / MFRC522 / PN532)
 * -------------------------------------------------------------------------- */
extern const hal_nfc_ops_t g_hal_nfc_mfrc522_ops;
extern const hal_nfc_ops_t g_hal_nfc_pn532_ops;

esp_err_t hal_nfc_open_onboard(hal_wdev_owner_t owner, hal_wdev_t **out_dev);
esp_err_t hal_nfc_attach(const hal_nfc_hw_cfg_t *hw, const char *port_name, hal_wdev_t **out_dev);
esp_err_t hal_nfc_detach(hal_wdev_t *dev);
esp_err_t hal_nfc_poll_tag(hal_wdev_t *dev, uint8_t *uid_out, size_t uid_cap, size_t *uid_len, uint8_t *sak_out);

/* --------------------------------------------------------------------------
 * `hal.ir` (ESP-IDF RMT v2 hardware carrier TX/RX)
 * -------------------------------------------------------------------------- */
esp_err_t hal_ir_open(const hal_ir_hw_cfg_t *cfg, const char *port_name, hal_wdev_t **out_dev);
esp_err_t hal_ir_close(void);
esp_err_t hal_ir_tx_nec(uint16_t addr, uint16_t cmd);
esp_err_t hal_ir_tx_pulses_us(const uint16_t *pulses_us, size_t count, uint32_t carrier_hz);
int32_t hal_ir_rx_into(uint16_t *out_pulses_us, size_t max_count);
hal_wdev_t *hal_ir_dev(void);

/* --------------------------------------------------------------------------
 * `hal.gnss` (UART NMEA/UBX fix engine)
 * -------------------------------------------------------------------------- */
esp_err_t hal_gnss_open(const hal_gnss_hw_cfg_t *cfg, const char *port_name, hal_wdev_t **out_dev);
esp_err_t hal_gnss_close(void);
esp_err_t hal_gnss_poll(hal_gnss_fix_t *out_fix);
hal_wdev_t *hal_gnss_dev(void);

/* --------------------------------------------------------------------------
 * `hal.ieee802154` (ESP32-C6 native 802.15.4 raw MAC)
 * -------------------------------------------------------------------------- */
esp_err_t hal_802154_open(uint8_t channel, uint16_t pan_id, uint16_t short_addr, hal_wdev_t **out_dev);
esp_err_t hal_802154_close(void);
esp_err_t hal_802154_send(const uint8_t *frame, size_t len);
int32_t hal_802154_recv_into(uint8_t *dst, size_t dst_cap, hal_wpkt_meta_t *meta);
hal_wdev_t *hal_802154_dev(void);

#ifdef __cplusplus
}
#endif
