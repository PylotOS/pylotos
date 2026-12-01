/**
 * @file hal_rf_cc1101.c
 * @brief TI CC1101 Sub-GHz (315/433/868/915 MHz) C HAL driver implementing `hal_rf_ops_t`.
 */

#include "hal_wireless.h"

#if PYLOTOS_ENABLE_RF_CC1101

#include <stdlib.h>
#include <string.h>
#include "driver/spi_master.h"
#include "esp_timer.h"
#include "hal_bus.h"

#define CC_SRES     0x30
#define CC_SRX      0x34
#define CC_STX      0x35
#define CC_SIDLE    0x36
#define CC_SPWD     0x39
#define CC_SFRX     0x3A
#define CC_SFTX     0x3B
#define CC_FREQ2    0x0D
#define CC_MDMCFG2  0x12
#define CC_RXBYTES  0xFB /* Status burst read */
#define CC_FIFO     0x3F
#define CC_PATABLE  0x3E

typedef struct {
    hal_rf_hw_cfg_t hw;
    spi_device_handle_t spi;
    uint8_t modulation; /* 0=2-FSK, 1=GFSK, 3=ASK/OOK */
    uint32_t bitrate;
} cc1101_ctx_t;

static esp_err_t cc_xfer(cc1101_ctx_t *ctx, const uint8_t *tx, uint8_t *rx, size_t len) {
    hal_spi_bus_lock(ctx->hw.spi_host);
    spi_transaction_t t;
    memset(&t, 0, sizeof(t));
    t.length = len * 8u;
    t.tx_buffer = tx;
    t.rx_buffer = rx;
    esp_err_t err = spi_device_polling_transmit(ctx->spi, &t);
    hal_spi_bus_unlock(ctx->hw.spi_host);
    return err;
}

static esp_err_t cc_strobe(cc1101_ctx_t *ctx, uint8_t cmd) {
    return cc_xfer(ctx, &cmd, NULL, 1);
}

static esp_err_t cc_write_reg(cc1101_ctx_t *ctx, uint8_t reg, uint8_t val) {
    uint8_t tx[2] = { reg, val };
    return cc_xfer(ctx, tx, NULL, 2);
}

static esp_err_t cc1101_set_freq(hal_wdev_t *dev, uint32_t freq_hz) {
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)dev->driver_ctx;
    hal_rf_reg_state_t *reg = hal_wireless_rf_reg();
    if (!hal_rf_reg_freq_allowed(reg->region, freq_hz)) {
        return HAL_ERR_REGULATORY;
    }
    /* 26 MHz XTAL: FREQ = freq_hz * 2^16 / 26e6 */
    uint32_t f = (uint32_t)(((uint64_t)freq_hz << 16) / 26000000ULL);
    uint8_t tx[4] = { (uint8_t)(CC_FREQ2 | 0x40u), (uint8_t)(f >> 16), (uint8_t)(f >> 8), (uint8_t)f };
    esp_err_t err = cc_xfer(ctx, tx, NULL, 4);
    if (err == ESP_OK) {
        dev->freq_hz = freq_hz;
    }
    return err;
}

static esp_err_t cc1101_set_power(hal_wdev_t *dev, int8_t dbm) {
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)dev->driver_ctx;
    hal_rf_reg_state_t *reg = hal_wireless_rf_reg();
    if (dbm > hal_rf_reg_max_dbm(reg->region, dev->freq_hz)) {
        return HAL_ERR_REGULATORY;
    }
    uint8_t pa = (dbm >= 10) ? 0xC0u : (dbm >= 0 ? 0x50u : 0x26u);
    esp_err_t err = cc_write_reg(ctx, CC_PATABLE, pa);
    if (err == ESP_OK) {
        dev->tx_power_dbm = dbm;
    }
    return err;
}

static esp_err_t cc1101_init(hal_wdev_t *dev, const hal_rf_hw_cfg_t *hw) {
    if (!dev || !hw || hw->spi_host <= 0 || hw->cs_gpio < 0) {
        return ESP_ERR_INVALID_ARG;
    }
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)calloc(1, sizeof(cc1101_ctx_t));
    if (!ctx) {
        return ESP_ERR_NO_MEM;
    }
    ctx->hw = *hw;
    ctx->modulation = 1; /* GFSK */
    ctx->bitrate = 38400;
    dev->driver_ctx = ctx;

    if (hw->sck_gpio >= 0 && hw->mosi_gpio >= 0) {
        (void)hal_spi_bus_init(hw->spi_host, hw->sck_gpio, hw->mosi_gpio, hw->miso_gpio, 128);
    }
    spi_device_interface_config_t devcfg = {
        .clock_speed_hz = 4000000,
        .mode = 0,
        .spics_io_num = hw->cs_gpio,
        .queue_size = 2,
    };
    esp_err_t err = spi_bus_add_device((spi_host_device_t)hw->spi_host, &devcfg, &ctx->spi);
    if (err != ESP_OK) {
        free(ctx);
        dev->driver_ctx = NULL;
        return err;
    }
    (void)cc_strobe(ctx, CC_SRES);
    (void)cc1101_set_freq(dev, dev->freq_hz);
    (void)cc1101_set_power(dev, dev->tx_power_dbm > 10 ? 10 : dev->tx_power_dbm);
    return ESP_OK;
}

static esp_err_t cc1101_deinit(hal_wdev_t *dev) {
    cc1101_ctx_t *ctx = dev ? (cc1101_ctx_t *)dev->driver_ctx : NULL;
    if (!ctx) {
        return ESP_OK;
    }
    (void)cc_strobe(ctx, CC_SPWD);
    if (ctx->spi) {
        (void)spi_bus_remove_device(ctx->spi);
    }
    free(ctx);
    dev->driver_ctx = NULL;
    return ESP_OK;
}

static esp_err_t cc1101_start_tx(
    hal_wdev_t *dev, const uint8_t *payload, size_t len, uint32_t timeout_ms) {
    (void)timeout_ms;
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)dev->driver_ctx;
    if (!ctx || !payload || len == 0 || len > 60) {
        return ESP_ERR_INVALID_ARG;
    }
    (void)cc_strobe(ctx, CC_SIDLE);
    (void)cc_strobe(ctx, CC_SFTX);
    uint8_t tx[64];
    tx[0] = (uint8_t)(CC_FIFO | 0x40u);
    tx[1] = (uint8_t)len;
    memcpy(tx + 2, payload, len);
    esp_err_t err = cc_xfer(ctx, tx, NULL, len + 2u);
    if (err != ESP_OK) {
        return err;
    }
    return cc_strobe(ctx, CC_STX);
}

static esp_err_t cc1101_start_rx(hal_wdev_t *dev, uint32_t window_ms) {
    (void)window_ms;
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)dev->driver_ctx;
    (void)cc_strobe(ctx, CC_SIDLE);
    (void)cc_strobe(ctx, CC_SFRX);
    return cc_strobe(ctx, CC_SRX);
}

static esp_err_t cc1101_sleep(hal_wdev_t *dev, bool warm_start) {
    (void)warm_start;
    return cc_strobe((cc1101_ctx_t *)dev->driver_ctx, CC_SPWD);
}

static esp_err_t cc1101_wakeup(hal_wdev_t *dev) {
    return cc_strobe((cc1101_ctx_t *)dev->driver_ctx, CC_SIDLE);
}

static esp_err_t cc1101_set_param(hal_wdev_t *dev, hal_rf_param_id_t key, int32_t val) {
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)dev->driver_ctx;
    if (key == HAL_RF_PARAM_MODULATION) {
        ctx->modulation = (uint8_t)(val & 0x07u);
        return cc_write_reg(ctx, CC_MDMCFG2, (uint8_t)((ctx->modulation << 4) | 0x03u));
    }
    if (key == HAL_RF_PARAM_BITRATE && val > 0) {
        ctx->bitrate = (uint32_t)val;
        return ESP_OK;
    }
    return ESP_ERR_NOT_SUPPORTED;
}

static esp_err_t cc1101_get_param(hal_wdev_t *dev, hal_rf_param_id_t key, int32_t *out_val) {
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)dev->driver_ctx;
    if (!out_val) return ESP_ERR_INVALID_ARG;
    if (key == HAL_RF_PARAM_MODULATION) {
        *out_val = ctx->modulation;
        return ESP_OK;
    }
    if (key == HAL_RF_PARAM_BITRATE) {
        *out_val = (int32_t)ctx->bitrate;
        return ESP_OK;
    }
    return ESP_ERR_NOT_SUPPORTED;
}

static esp_err_t cc1101_poll_service(hal_wdev_t *dev) {
    cc1101_ctx_t *ctx = (cc1101_ctx_t *)dev->driver_ctx;
    uint8_t q[2] = { CC_RXBYTES, 0 };
    uint8_t r[2] = { 0 };
    if (cc_xfer(ctx, q, r, 2) != ESP_OK) {
        return ESP_FAIL;
    }
    uint8_t avail = (uint8_t)(r[1] & 0x7Fu);
    if (avail > 1 && avail <= 64) {
        uint8_t tx[66];
        uint8_t rx[66];
        memset(tx, 0, (size_t)avail + 1u);
        tx[0] = (uint8_t)(CC_FIFO | 0xC0u);
        if (cc_xfer(ctx, tx, rx, (size_t)avail + 1u) == ESP_OK) {
            uint8_t plen = rx[1];
            if (plen > 0 && plen < avail) {
                hal_wpkt_meta_t meta;
                memset(&meta, 0, sizeof(meta));
                meta.len = plen;
                meta.ts_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
                if (hal_wring_push(&dev->rx_ring, rx + 2, plen, &meta)) {
                    hal_wireless_notify_poll(dev, 0x0001u);
                }
            }
        }
    }
    return ESP_OK;
}

const hal_rf_ops_t g_hal_rf_cc1101_ops = {
    .driver_name = "cc1101",
    .init = cc1101_init,
    .deinit = cc1101_deinit,
    .set_freq_hz = cc1101_set_freq,
    .set_tx_power_dbm = cc1101_set_power,
    .start_tx = cc1101_start_tx,
    .start_rx = cc1101_start_rx,
    .sleep = cc1101_sleep,
    .wakeup = cc1101_wakeup,
    .set_param = cc1101_set_param,
    .get_param = cc1101_get_param,
    .poll_service = cc1101_poll_service,
};

#endif /* PYLOTOS_ENABLE_RF_CC1101 */
