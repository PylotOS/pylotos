/**
 * @file hal_bus.h
 * @brief Thread-safe shared I2C (IDF v5.5 `i2c_master`) and SPI bus manager for PylotOS.
 *
 * Multiple onboard peripherals frequently share the same physical bus on compact
 * ESP32 hardware (for example, `TCA8418` keyboard + `BMI270` IMU + `ES8311` codec
 * on M5Stack Cardputer ADV `I2C0`, or `ILI9342C` LCD + microSD on M5Stack Core2
 * `SPI3_HOST`). This module centralizes bus creation and FreeRTOS mutex locking.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Initialize (or reuse) a shared hardware I2C master bus.
 *
 * Uses ESP-IDF v5.5+ next-generation `driver/i2c_master.h` so it coexists cleanly
 * with MicroPython v1.29's `MICROPY_HW_ESP_NEW_I2C_DRIVER`.
 *
 * @param port I2C controller index (`0` or `1`).
 * @param sda_gpio GPIO number for SDA.
 * @param scl_gpio GPIO number for SCL.
 * @param freq_hz Bus clock frequency in Hz (typically `400000`).
 * @return `ESP_OK` on success, or an ESP-IDF error code.
 */
esp_err_t hal_i2c_bus_init(int port, int sda_gpio, int scl_gpio, uint32_t freq_hz);

/**
 * @brief Return true if the given I2C port has been initialized by PylotOS.
 */
bool hal_i2c_bus_is_ready(int port);

/**
 * @brief Probe whether a 7-bit I2C target address ACKs on the bus.
 * @param port I2C controller index.
 * @param addr 7-bit I2C device address (`0x08..0x77`).
 * @return `ESP_OK` if the device acknowledged, error otherwise.
 */
esp_err_t hal_i2c_probe(int port, uint8_t addr);

/**
 * @brief Scan all valid 7-bit I2C addresses (`0x08..0x77`) on an initialized bus.
 * @param port I2C controller index.
 * @param[out] out_addrs Caller-allocated buffer receiving Responding 7-bit addresses.
 * @param max_addrs Capacity of `out_addrs`.
 * @return Number of responding devices written to `out_addrs`.
 */
size_t hal_i2c_scan(int port, uint8_t *out_addrs, size_t max_addrs);

/**
 * @brief Write a single 8-bit register over the shared I2C bus under mutex lock.
 */
esp_err_t hal_i2c_write_reg8(int port, uint8_t addr, uint8_t reg, uint8_t value);

/**
 * @brief Read one or more contiguous registers over the shared I2C bus under mutex lock.
 */
esp_err_t hal_i2c_read_regs(int port, uint8_t addr, uint8_t reg, uint8_t *out_buf, size_t len);

/**
 * @brief Read a single 8-bit register, returning `-1` on bus error.
 */
int hal_i2c_read_reg8(int port, uint8_t addr, uint8_t reg);

/**
 * @brief Initialize (or reuse) a shared SPI master bus and create its FreeRTOS mutex.
 *
 * @param host_id ESP-IDF `spi_host_device_t` (`1` = `SPI2_HOST`, `2` = `SPI3_HOST`).
 * @param sck_gpio Serial clock GPIO.
 * @param mosi_gpio MOSI data GPIO.
 * @param miso_gpio MISO data GPIO (`-1` if write-only LCD bus).
 * @param max_transfer_bytes Maximum DMA transfer chunk in bytes.
 * @return `ESP_OK` on success.
 */
esp_err_t hal_spi_bus_init(int host_id, int sck_gpio, int mosi_gpio, int miso_gpio,
                           int max_transfer_bytes);

/**
 * @brief Acquire the mutex guarding a shared SPI host before multi-part transfers.
 */
void hal_spi_bus_lock(int host_id);

/**
 * @brief Release the mutex guarding a shared SPI host.
 */
void hal_spi_bus_unlock(int host_id);

#ifdef __cplusplus
}
#endif
