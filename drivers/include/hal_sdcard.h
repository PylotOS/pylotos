/**
 * @file hal_sdcard.h
 * @brief Thread-safe pure-C SPI microSD block device driver (`drivers/storage/hal_sdcard.c`).
 *
 * Attaches ESP-IDF's `sdspi` + `sdmmc` layers onto PylotOS's shared SPI bus manager
 * (`hal_bus.c`), protecting every card init and sector read/write with `hal_spi_bus_lock()`
 * so boards where LCD and microSD share an SPI host (Core2, CoreS3, Fire, Core Basic,
 * LilyGO T-Deck, Waveshare S3/C6 LCD) coexist cleanly alongside dedicated-SPI boards
 * (Cardputer ADV, Cardputer, LilyGO T-Embed, Sunton CYD).
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    bool supported;
    bool ready;
    int8_t spi_host;
    int8_t cs_gpio;
    uint32_t sector_size;
    uint32_t sector_count;
    uint32_t size_mb;
    char name[12];
} hal_sdcard_info_t;

#ifndef PYLOTOS_HAS_SDCARD
#define PYLOTOS_HAS_SDCARD 1
#endif

#if PYLOTOS_HAS_SDCARD

/** Initialize and probe the board's SPI microSD card slot (`freq_khz <= 0` defaults to 16000). */
esp_err_t hal_sdcard_init(int freq_khz);

/** Detach the SD SPI device and free card state (leaves shared SPI bus running). */
void hal_sdcard_deinit(void);

/** Populate @p out with slot capability and mounted-card geometry. */
void hal_sdcard_get_info(hal_sdcard_info_t *out);

/** Read one or more whole sectors (`buf_len` must be a multiple of `sector_size`). */
esp_err_t hal_sdcard_readblocks(uint32_t block_num, uint8_t *buf, size_t buf_len);

/** Write one or more whole sectors (`buf_len` must be a multiple of `sector_size`). */
esp_err_t hal_sdcard_writeblocks(uint32_t block_num, const uint8_t *buf, size_t buf_len);

#else /* !PYLOTOS_HAS_SDCARD */

static inline esp_err_t hal_sdcard_init(int freq_khz) {
    (void)freq_khz;
    return ESP_ERR_NOT_SUPPORTED;
}

static inline void hal_sdcard_deinit(void) {
}

static inline void hal_sdcard_get_info(hal_sdcard_info_t *out) {
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
        out->cs_gpio = -1;
    }
}

static inline esp_err_t hal_sdcard_readblocks(uint32_t block_num, uint8_t *buf, size_t buf_len) {
    (void)block_num;
    (void)buf;
    (void)buf_len;
    return ESP_ERR_NOT_SUPPORTED;
}

static inline esp_err_t hal_sdcard_writeblocks(uint32_t block_num, const uint8_t *buf,
                                               size_t buf_len) {
    (void)block_num;
    (void)buf;
    (void)buf_len;
    return ESP_ERR_NOT_SUPPORTED;
}

#endif /* PYLOTOS_HAS_SDCARD */

#ifdef __cplusplus
}
#endif
