/**
 * @file hal_bus.h
 * @brief Thread-safe shared I2C (IDF v5.5 `i2c_master`) and SPI bus manager for PylotOS.
 *
 * Multiple onboard peripherals frequently share the same physical bus on compact
 * ESP32 hardware (for example, `TCA8418` keyboard + `BMI270` IMU + `ES8311` codec
 * on M5Stack Cardputer ADV `I2C0`, or `ILI9342C` LCD + microSD on M5Stack Core2
 * `SPI3_HOST`). This module centralizes bus creation, persistent device-handle
 * caching, stuck-SDA bus recovery, and FreeRTOS mutex locking.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Runtime telemetry for an I2C controller managed by PylotOS. */
typedef struct {
    bool initialized;
    int sda_gpio;
    int scl_gpio;
    uint32_t freq_hz;
    uint32_t tx_count;
    uint32_t err_count;
    uint16_t recover_count;
    uint8_t cached_devs;
} hal_i2c_bus_info_t;

/** Runtime telemetry for an SPI master host managed by PylotOS. */
typedef struct {
    bool initialized;
    int sck_gpio;
    int mosi_gpio;
    int miso_gpio;
    int max_transfer_bytes;
    uint32_t lock_count;
} hal_spi_bus_info_t;

/**
 * @brief Initialize (or reuse) a shared hardware I2C master bus.
 *
 * Automatically checks whether a slave is holding SDA low across a soft reset
 * and issues a 9-clock SCL + STOP recovery pulse sequence before attaching
 * ESP-IDF's `i2c_master` driver.
 */
esp_err_t hal_i2c_bus_init(int port, int sda_gpio, int scl_gpio, uint32_t freq_hz);

/** Return true if the given I2C port has been initialized by PylotOS. */
bool hal_i2c_bus_is_ready(int port);

/** Populate @p out with pinout and transaction telemetry for @p port. */
bool hal_i2c_bus_get_info(int port, hal_i2c_bus_info_t *out);

/** Force an open-drain 9-clock SCL + STOP bus recovery and re-bind the master handle. */
esp_err_t hal_i2c_bus_recover(int port);

/** Probe whether a 7-bit I2C target address ACKs on the bus. */
esp_err_t hal_i2c_probe(int port, uint8_t addr);

/** Scan all valid 7-bit I2C addresses (`0x08..0x77`) on an initialized bus. */
size_t hal_i2c_scan(int port, uint8_t *out_addrs, size_t max_addrs);

/** Raw I2C master write under mutex lock using cached `i2c_master_dev_handle_t`. */
esp_err_t hal_i2c_writeto(int port, uint8_t addr, const uint8_t *data, size_t len);

/** Raw I2C master read under mutex lock using cached `i2c_master_dev_handle_t`. */
esp_err_t hal_i2c_readfrom(int port, uint8_t addr, uint8_t *out_buf, size_t len);

/** Write @p len bytes to an 8-bit or 16-bit (`reg_bits` = 8 or 16) register address. */
esp_err_t hal_i2c_write_mem(int port, uint8_t addr, uint16_t reg, uint8_t reg_bits,
                            const uint8_t *data, size_t len);

/** Read @p len bytes from an 8-bit or 16-bit (`reg_bits` = 8 or 16) register address. */
esp_err_t hal_i2c_read_mem(int port, uint8_t addr, uint16_t reg, uint8_t reg_bits,
                           uint8_t *out_buf, size_t len);

/** Write a single 8-bit register over the shared I2C bus under mutex lock. */
esp_err_t hal_i2c_write_reg8(int port, uint8_t addr, uint8_t reg, uint8_t value);

/** Read one or more contiguous 8-bit registers over the shared I2C bus under mutex lock. */
esp_err_t hal_i2c_read_regs(int port, uint8_t addr, uint8_t reg, uint8_t *out_buf, size_t len);

/** Read a single 8-bit register, returning `-1` on bus error. */
int hal_i2c_read_reg8(int port, uint8_t addr, uint8_t reg);

/**
 * @brief Pull a shared SPI chip-select pin HIGH before `spi_bus_initialize`.
 *
 * Prevents unmounted SPI slaves (such as microSD cards sharing SPI with the LCD
 * on Core2, CoreS3, Fire, and Core Basic) from floating active-low during boot.
 */
void hal_spi_preinit_cs(int cs_gpio);

/** Initialize (or reuse) a shared SPI master bus and create its FreeRTOS mutex. */
esp_err_t hal_spi_bus_init(int host_id, int sck_gpio, int mosi_gpio, int miso_gpio,
                           int max_transfer_bytes);

/** Populate @p out with pinout and lock telemetry for @p host_id. */
bool hal_spi_bus_get_info(int host_id, hal_spi_bus_info_t *out);

/** Attempt to acquire the shared SPI host mutex within @p timeout_ms (`UINT32_MAX` = forever). */
bool hal_spi_bus_try_lock(int host_id, uint32_t timeout_ms);

/** Acquire the mutex guarding a shared SPI host before multi-part transfers. */
void hal_spi_bus_lock(int host_id);

/** Release the mutex guarding a shared SPI host. */
void hal_spi_bus_unlock(int host_id);

#ifdef __cplusplus
}
#endif
