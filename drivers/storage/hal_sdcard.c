/**
 * @file hal_sdcard.c
 * @brief Pure-C mutex-guarded SPI microSD block device for all 11 SD-capable PylotOS boards.
 */

#include "hal_sdcard.h"

#ifndef PYLOTOS_MOD_SDCARD
#define PYLOTOS_MOD_SDCARD 1
#endif

#if PYLOTOS_MOD_SDCARD

#include <stdlib.h>
#include <string.h>

#include "driver/sdspi_host.h"
#include "driver/spi_master.h"
#include "esp_log.h"
#include "hal_board.h"
#include "hal_bus.h"
#include "sdmmc_cmd.h"

static const char *TAG = "hal_sdcard";

static sdmmc_card_t *s_card = NULL;
static sdspi_dev_handle_t s_dev_handle = -1;
static int s_host_id = -1;
static bool s_sdspi_inited = false;

static bool board_has_sdcard(const hal_board_desc_t *desc) {
    return desc != NULL &&
           ((desc->capabilities & HAL_CAP_SDCARD) != 0) &&
           desc->sd_spi_host > 0 &&
           desc->sd_cs_gpio >= 0;
}

esp_err_t hal_sdcard_init(int freq_khz) {
    const hal_board_desc_t *desc = hal_board_get_desc();
    if (!board_has_sdcard(desc)) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    if (s_card != NULL) {
        return ESP_OK;
    }

    int host_id = (int)desc->sd_spi_host;
    hal_spi_bus_info_t sinfo;
    bool bus_ready = hal_spi_bus_get_info(host_id, &sinfo) && sinfo.initialized;
    if (!bus_ready) {
        bool has_pins = !(desc->sd_sck_gpio == 0 &&
                          desc->sd_mosi_gpio == 0 &&
                          desc->sd_miso_gpio == 0) &&
                        desc->sd_sck_gpio >= 0 &&
                        desc->sd_mosi_gpio >= 0 &&
                        desc->sd_miso_gpio >= 0;
        if (!has_pins) {
            ESP_LOGE(TAG, "SD SPI%d not initialized and no dedicated SD pins defined", host_id);
            return ESP_ERR_INVALID_STATE;
        }
        esp_err_t bus_err = hal_spi_bus_init(
            host_id, desc->sd_sck_gpio, desc->sd_mosi_gpio, desc->sd_miso_gpio, 4096);
        if (bus_err != ESP_OK) {
            ESP_LOGE(TAG, "Failed to init dedicated SD SPI%d: %d", host_id, (int)bus_err);
            return bus_err;
        }
    }

    if (!s_sdspi_inited) {
        esp_err_t host_err = sdspi_host_init();
        if (host_err != ESP_OK && host_err != ESP_ERR_INVALID_STATE) {
            ESP_LOGE(TAG, "sdspi_host_init failed: %d", (int)host_err);
            return host_err;
        }
        s_sdspi_inited = true;
    }

    sdspi_device_config_t slot_cfg = SDSPI_DEVICE_CONFIG_DEFAULT();
    slot_cfg.host_id = (spi_host_device_t)host_id;
    slot_cfg.gpio_cs = (gpio_num_t)desc->sd_cs_gpio;

    sdspi_dev_handle_t handle = -1;
    esp_err_t err = sdspi_host_init_device(&slot_cfg, &handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "sdspi_host_init_device failed: %d", (int)err);
        return err;
    }

    sdmmc_card_t *card = (sdmmc_card_t *)calloc(1, sizeof(sdmmc_card_t));
    if (card == NULL) {
        (void)sdspi_host_remove_device(handle);
        return ESP_ERR_NO_MEM;
    }

    sdmmc_host_t host = SDSPI_HOST_DEFAULT();
    host.slot = handle;
    host.max_freq_khz = (freq_khz > 0) ? freq_khz : 16000;

    hal_spi_bus_lock(host_id);
    err = sdmmc_card_init(&host, card);
    hal_spi_bus_unlock(host_id);

    if (err != ESP_OK) {
        ESP_LOGW(TAG, "sdmmc_card_init failed (no card or wiring): %d", (int)err);
        free(card);
        (void)sdspi_host_remove_device(handle);
        return err;
    }

    s_card = card;
    s_dev_handle = handle;
    s_host_id = host_id;
    ESP_LOGI(TAG, "microSD ready on SPI%d CS=%d (%lu sectors)",
             host_id, (int)desc->sd_cs_gpio, (unsigned long)card->csd.capacity);
    return ESP_OK;
}

void hal_sdcard_deinit(void) {
    if (s_card != NULL) {
        if (s_host_id >= 0) {
            hal_spi_bus_lock(s_host_id);
        }
        free(s_card);
        s_card = NULL;
        if (s_dev_handle >= 0) {
            (void)sdspi_host_remove_device(s_dev_handle);
            s_dev_handle = -1;
        }
        if (s_host_id >= 0) {
            hal_spi_bus_unlock(s_host_id);
        }
        s_host_id = -1;
    }
}

void hal_sdcard_get_info(hal_sdcard_info_t *out) {
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    const hal_board_desc_t *desc = hal_board_get_desc();
    out->supported = board_has_sdcard(desc);
    out->spi_host = out->supported ? desc->sd_spi_host : 0;
    out->cs_gpio = out->supported ? desc->sd_cs_gpio : -1;
    if (s_card != NULL) {
        out->ready = true;
        out->sector_size = (s_card->csd.sector_size > 0) ? (uint32_t)s_card->csd.sector_size : 512u;
        out->sector_count = (uint32_t)s_card->csd.capacity;
        uint64_t total_bytes = (uint64_t)out->sector_size * (uint64_t)out->sector_count;
        out->size_mb = (uint32_t)(total_bytes / (1024ULL * 1024ULL));
        size_t max_n = sizeof(s_card->cid.name);
        if (max_n > sizeof(out->name) - 1) {
            max_n = sizeof(out->name) - 1;
        }
        size_t n = strnlen(s_card->cid.name, max_n);
        memcpy(out->name, s_card->cid.name, n);
        out->name[n] = '\0';
    }
}

esp_err_t hal_sdcard_readblocks(uint32_t block_num, uint8_t *buf, size_t buf_len) {
    if (s_card == NULL || s_host_id < 0) {
        return ESP_ERR_INVALID_STATE;
    }
    uint32_t sec_sz = (s_card->csd.sector_size > 0) ? (uint32_t)s_card->csd.sector_size : 512u;
    if (buf == NULL || buf_len == 0 || (buf_len % sec_sz) != 0) {
        return ESP_ERR_INVALID_ARG;
    }
    size_t count = buf_len / sec_sz;
    hal_spi_bus_lock(s_host_id);
    esp_err_t err = sdmmc_read_sectors(s_card, buf, block_num, count);
    hal_spi_bus_unlock(s_host_id);
    return err;
}

esp_err_t hal_sdcard_writeblocks(uint32_t block_num, const uint8_t *buf, size_t buf_len) {
    if (s_card == NULL || s_host_id < 0) {
        return ESP_ERR_INVALID_STATE;
    }
    uint32_t sec_sz = (s_card->csd.sector_size > 0) ? (uint32_t)s_card->csd.sector_size : 512u;
    if (buf == NULL || buf_len == 0 || (buf_len % sec_sz) != 0) {
        return ESP_ERR_INVALID_ARG;
    }
    size_t count = buf_len / sec_sz;
    hal_spi_bus_lock(s_host_id);
    esp_err_t err = sdmmc_write_sectors(s_card, buf, block_num, count);
    hal_spi_bus_unlock(s_host_id);
    return err;
}

#else /* PYLOTOS_MOD_SDCARD == 0 */

esp_err_t hal_sdcard_init(int freq_khz) {
    (void)freq_khz;
    return ESP_ERR_NOT_SUPPORTED;
}

void hal_sdcard_deinit(void) {}

void hal_sdcard_get_info(hal_sdcard_info_t *out) {
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
    }
}

esp_err_t hal_sdcard_readblocks(uint32_t block_num, uint8_t *buf, size_t buf_len) {
    (void)block_num;
    (void)buf;
    (void)buf_len;
    return ESP_ERR_NOT_SUPPORTED;
}

esp_err_t hal_sdcard_writeblocks(uint32_t block_num, const uint8_t *buf, size_t buf_len) {
    (void)block_num;
    (void)buf;
    (void)buf_len;
    return ESP_ERR_NOT_SUPPORTED;
}

#endif /* PYLOTOS_MOD_SDCARD */
