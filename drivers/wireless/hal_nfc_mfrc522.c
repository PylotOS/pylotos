/**
 * @file hal_nfc_mfrc522.c
 * @brief 13.56 MHz NFC/RFID C HAL drivers for `WS1850S` (M5Stack Dial I2C `0x28`),
 *        `MFRC522` (I2C/SPI), and `PN532` (I2C) implementing `hal_nfc_ops_t`.
 */

#include "hal_wireless.h"

#if PYLOTOS_ENABLE_NFC

#include <stdlib.h>
#include <string.h>
#include "driver/spi_master.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_bus.h"

/* MFRC522 / WS1850S register map (identical register-compatible core) */
#define RC_COMMAND_REG      0x01
#define RC_COM_IRQ_REG      0x04
#define RC_ERROR_REG        0x06
#define RC_FIFO_DATA_REG    0x09
#define RC_FIFO_LEVEL_REG   0x0A
#define RC_CONTROL_REG      0x0C
#define RC_BIT_FRAMING_REG  0x0D
#define RC_MODE_REG         0x11
#define RC_TX_CONTROL_REG   0x14
#define RC_TX_ASK_REG       0x15
#define RC_TMODE_REG        0x2A
#define RC_TPRESCALER_REG   0x2B
#define RC_TRELOAD_H_REG    0x2C
#define RC_TRELOAD_L_REG    0x2D
#define RC_VERSION_REG      0x37

#define RC_CMD_IDLE         0x00
#define RC_CMD_TRANSCEIVE   0x0C
#define RC_CMD_SOFT_RESET   0x0F

typedef struct {
    hal_nfc_hw_cfg_t hw;
    spi_device_handle_t spi;
} nfc_ctx_t;

static esp_err_t rc_write_reg(nfc_ctx_t *ctx, uint8_t reg, uint8_t val) {
    if (!ctx->hw.use_spi) {
        return hal_i2c_write_reg8(ctx->hw.bus_port, ctx->hw.i2c_addr, reg, val);
    }
    hal_spi_bus_lock(ctx->hw.bus_port);
    uint8_t tx[2] = { (uint8_t)((reg << 1) & 0x7Eu), val };
    spi_transaction_t t;
    memset(&t, 0, sizeof(t));
    t.length = 16;
    t.tx_buffer = tx;
    esp_err_t err = spi_device_polling_transmit(ctx->spi, &t);
    hal_spi_bus_unlock(ctx->hw.bus_port);
    return err;
}

static int rc_read_reg(nfc_ctx_t *ctx, uint8_t reg) {
    if (!ctx->hw.use_spi) {
        return hal_i2c_read_reg8(ctx->hw.bus_port, ctx->hw.i2c_addr, reg);
    }
    hal_spi_bus_lock(ctx->hw.bus_port);
    uint8_t tx[2] = { (uint8_t)(((reg << 1) & 0x7Eu) | 0x80u), 0 };
    uint8_t rx[2] = { 0 };
    spi_transaction_t t;
    memset(&t, 0, sizeof(t));
    t.length = 16;
    t.tx_buffer = tx;
    t.rx_buffer = rx;
    esp_err_t err = spi_device_polling_transmit(ctx->spi, &t);
    hal_spi_bus_unlock(ctx->hw.bus_port);
    return (err == ESP_OK) ? (int)rx[1] : -1;
}

static esp_err_t rc_transceive(
    nfc_ctx_t *ctx, const uint8_t *send, size_t send_len, uint8_t tx_last_bits,
    uint8_t *recv, size_t recv_cap, size_t *out_len) {
    (void)rc_write_reg(ctx, RC_COMMAND_REG, RC_CMD_IDLE);
    (void)rc_write_reg(ctx, RC_COM_IRQ_REG, 0x7F);
    (void)rc_write_reg(ctx, RC_FIFO_LEVEL_REG, 0x80); /* Flush FIFO */
    for (size_t i = 0; i < send_len; ++i) {
        (void)rc_write_reg(ctx, RC_FIFO_DATA_REG, send[i]);
    }
    (void)rc_write_reg(ctx, RC_BIT_FRAMING_REG, (uint8_t)(tx_last_bits & 0x07u));
    (void)rc_write_reg(ctx, RC_COMMAND_REG, RC_CMD_TRANSCEIVE);
    (void)rc_write_reg(ctx, RC_BIT_FRAMING_REG, (uint8_t)(0x80u | (tx_last_bits & 0x07u)));

    for (int wait = 0; wait < 25; ++wait) {
        int irq = rc_read_reg(ctx, RC_COM_IRQ_REG);
        if (irq < 0) {
            return ESP_FAIL;
        }
        if ((irq & 0x30) != 0) { /* RxIRq or IdleIRq */
            break;
        }
        if ((irq & 0x01) != 0) { /* TimerIRq */
            return ESP_ERR_TIMEOUT;
        }
        vTaskDelay(pdMS_TO_TICKS(1));
    }
    int err_reg = rc_read_reg(ctx, RC_ERROR_REG);
    if (err_reg < 0 || (err_reg & 0x13) != 0) {
        return ESP_FAIL;
    }
    int n = rc_read_reg(ctx, RC_FIFO_LEVEL_REG);
    if (n <= 0) {
        return ESP_ERR_TIMEOUT;
    }
    size_t got = (size_t)n;
    if (got > recv_cap) {
        got = recv_cap;
    }
    for (size_t i = 0; i < got; ++i) {
        int b = rc_read_reg(ctx, RC_FIFO_DATA_REG);
        recv[i] = (b >= 0) ? (uint8_t)b : 0u;
    }
    if (out_len) {
        *out_len = got;
    }
    return ESP_OK;
}

static esp_err_t mfrc_init(hal_wdev_t *dev, const hal_nfc_hw_cfg_t *hw) {
    if (!dev || !hw) {
        return ESP_ERR_INVALID_ARG;
    }
    nfc_ctx_t *ctx = (nfc_ctx_t *)calloc(1, sizeof(nfc_ctx_t));
    if (!ctx) {
        return ESP_ERR_NO_MEM;
    }
    ctx->hw = *hw;
    if (!hw->use_spi && ctx->hw.i2c_addr == 0) {
        ctx->hw.i2c_addr = 0x28; /* M5Stack Dial WS1850S default */
    }
    dev->driver_ctx = ctx;

    if (hw->use_spi) {
        spi_device_interface_config_t devcfg = {
            .clock_speed_hz = 4000000,
            .mode = 0,
            .spics_io_num = hw->cs_gpio,
            .queue_size = 2,
        };
        esp_err_t err = spi_bus_add_device((spi_host_device_t)hw->bus_port, &devcfg, &ctx->spi);
        if (err != ESP_OK) {
            free(ctx);
            dev->driver_ctx = NULL;
            return err;
        }
    } else if (hal_i2c_probe(ctx->hw.bus_port, ctx->hw.i2c_addr) != ESP_OK) {
        free(ctx);
        dev->driver_ctx = NULL;
        return ESP_ERR_NOT_FOUND;
    }

    (void)rc_write_reg(ctx, RC_COMMAND_REG, RC_CMD_SOFT_RESET);
    vTaskDelay(pdMS_TO_TICKS(5));
    (void)rc_write_reg(ctx, RC_TMODE_REG, 0x80);
    (void)rc_write_reg(ctx, RC_TPRESCALER_REG, 0xA9);
    (void)rc_write_reg(ctx, RC_TRELOAD_H_REG, 0x03);
    (void)rc_write_reg(ctx, RC_TRELOAD_L_REG, 0xE8);
    (void)rc_write_reg(ctx, RC_TX_ASK_REG, 0x40);
    (void)rc_write_reg(ctx, RC_MODE_REG, 0x3D);
    /* Turn on 13.56 MHz TX1/TX2 antenna field */
    int txc = rc_read_reg(ctx, RC_TX_CONTROL_REG);
    if (txc >= 0) {
        (void)rc_write_reg(ctx, RC_TX_CONTROL_REG, (uint8_t)((uint8_t)txc | 0x03u));
    }
    return ESP_OK;
}

static esp_err_t mfrc_sleep(hal_wdev_t *dev) {
    nfc_ctx_t *ctx = dev ? (nfc_ctx_t *)dev->driver_ctx : NULL;
    if (!ctx) return ESP_OK;
    int txc = rc_read_reg(ctx, RC_TX_CONTROL_REG);
    if (txc >= 0) {
        (void)rc_write_reg(ctx, RC_TX_CONTROL_REG, (uint8_t)((uint8_t)txc & ~0x03u));
    }
    return rc_write_reg(ctx, RC_COMMAND_REG, 0x10 /* Soft power-down */);
}

static esp_err_t mfrc_deinit(hal_wdev_t *dev) {
    nfc_ctx_t *ctx = dev ? (nfc_ctx_t *)dev->driver_ctx : NULL;
    if (!ctx) return ESP_OK;
    (void)mfrc_sleep(dev);
    if (ctx->spi) {
        (void)spi_bus_remove_device(ctx->spi);
    }
    free(ctx);
    dev->driver_ctx = NULL;
    return ESP_OK;
}

static esp_err_t mfrc_poll_tag(
    hal_wdev_t *dev, uint8_t *uid_out, size_t uid_cap, size_t *uid_len, uint8_t *sak_out) {
    nfc_ctx_t *ctx = (nfc_ctx_t *)dev->driver_ctx;
    if (!ctx || !uid_out || uid_cap < 4) {
        return ESP_ERR_INVALID_ARG;
    }
    /* ISO14443A REQA (0x26, 7 bits) */
    uint8_t reqa = 0x26;
    uint8_t atqa[4] = { 0 };
    size_t got = 0;
    esp_err_t err = rc_transceive(ctx, &reqa, 1, 7, atqa, sizeof(atqa), &got);
    if (err != ESP_OK || got < 2) {
        return ESP_ERR_TIMEOUT;
    }
    /* Anti-collision Cascade Level 1 (0x93, 0x20) -> 4-byte UID + BCC */
    uint8_t anticoll[2] = { 0x93, 0x20 };
    uint8_t uid_bcc[8] = { 0 };
    err = rc_transceive(ctx, anticoll, 2, 0, uid_bcc, sizeof(uid_bcc), &got);
    if (err != ESP_OK || got < 5) {
        return ESP_ERR_TIMEOUT;
    }
    if ((uid_bcc[0] ^ uid_bcc[1] ^ uid_bcc[2] ^ uid_bcc[3]) != uid_bcc[4]) {
        return ESP_ERR_INVALID_CRC;
    }
    memcpy(uid_out, uid_bcc, 4);
    if (uid_len) *uid_len = 4;
    if (sak_out) *sak_out = 0x08;
    dev->tx_count++;
    return ESP_OK;
}

static esp_err_t mfrc_read_block(hal_wdev_t *dev, uint8_t block, uint8_t *out, size_t len) {
    nfc_ctx_t *ctx = (nfc_ctx_t *)dev->driver_ctx;
    if (!ctx || !out || len < 4) return ESP_ERR_INVALID_ARG;
    /* NTAG21x / Ultralight READ command (0x30 + page) */
    uint8_t cmd[2] = { 0x30, block };
    size_t got = 0;
    return rc_transceive(ctx, cmd, 2, 0, out, len, &got);
}

static esp_err_t mfrc_write_block(hal_wdev_t *dev, uint8_t block, const uint8_t *data, size_t len) {
    nfc_ctx_t *ctx = (nfc_ctx_t *)dev->driver_ctx;
    if (!ctx || !data || len < 4) return ESP_ERR_INVALID_ARG;
    uint8_t cmd[6] = { 0xA2, block, data[0], data[1], data[2], data[3] };
    uint8_t ack[2] = { 0 };
    size_t got = 0;
    return rc_transceive(ctx, cmd, 6, 0, ack, sizeof(ack), &got);
}

const hal_nfc_ops_t g_hal_nfc_mfrc522_ops = {
    .driver_name = "mfrc522",
    .init = mfrc_init,
    .deinit = mfrc_deinit,
    .poll_tag = mfrc_poll_tag,
    .read_block = mfrc_read_block,
    .write_block = mfrc_write_block,
    .sleep = mfrc_sleep,
};

/* Lightweight PN532 I2C adapter (`0x24`) on the same `hal_nfc_ops_t` vtable */
static esp_err_t pn532_init(hal_wdev_t *dev, const hal_nfc_hw_cfg_t *hw) {
    nfc_ctx_t *ctx = (nfc_ctx_t *)calloc(1, sizeof(nfc_ctx_t));
    if (!ctx) return ESP_ERR_NO_MEM;
    ctx->hw = *hw;
    if (ctx->hw.i2c_addr == 0) ctx->hw.i2c_addr = 0x24;
    if (hal_i2c_probe(ctx->hw.bus_port, ctx->hw.i2c_addr) != ESP_OK) {
        free(ctx);
        return ESP_ERR_NOT_FOUND;
    }
    /* SAMConfiguration normal mode */
    static const uint8_t sam[] = { 0x00, 0x00, 0xFF, 0x05, 0xFB, 0xD4, 0x14, 0x01, 0x14, 0x01, 0x02, 0x00 };
    (void)hal_i2c_writeto(ctx->hw.bus_port, ctx->hw.i2c_addr, sam, sizeof(sam));
    dev->driver_ctx = ctx;
    return ESP_OK;
}

static esp_err_t pn532_deinit(hal_wdev_t *dev) {
    if (dev && dev->driver_ctx) {
        free(dev->driver_ctx);
        dev->driver_ctx = NULL;
    }
    return ESP_OK;
}

static esp_err_t pn532_poll_tag(
    hal_wdev_t *dev, uint8_t *uid_out, size_t uid_cap, size_t *uid_len, uint8_t *sak_out) {
    nfc_ctx_t *ctx = (nfc_ctx_t *)dev->driver_ctx;
    if (!ctx || !uid_out || uid_cap < 4) return ESP_ERR_INVALID_ARG;
    /* InListPassiveTarget (1 target, 106 kbps Type A) */
    static const uint8_t cmd[] = { 0x00, 0x00, 0xFF, 0x04, 0xFC, 0xD4, 0x4A, 0x01, 0x00, 0xE1, 0x00 };
    if (hal_i2c_writeto(ctx->hw.bus_port, ctx->hw.i2c_addr, cmd, sizeof(cmd)) != ESP_OK) {
        return ESP_FAIL;
    }
    vTaskDelay(pdMS_TO_TICKS(20));
    uint8_t resp[28] = { 0 };
    if (hal_i2c_readfrom(ctx->hw.bus_port, ctx->hw.i2c_addr, resp, sizeof(resp)) != ESP_OK) {
        return ESP_ERR_TIMEOUT;
    }
    if (resp[0] != 0x01 || resp[7] != 0x4B || resp[8] < 1) {
        return ESP_ERR_TIMEOUT;
    }
    uint8_t n = resp[13];
    if (n == 0 || n > uid_cap || 14u + n > sizeof(resp)) {
        return ESP_ERR_INVALID_RESPONSE;
    }
    memcpy(uid_out, resp + 14, n);
    if (uid_len) *uid_len = n;
    if (sak_out) *sak_out = resp[12];
    dev->tx_count++;
    return ESP_OK;
}

static esp_err_t pn532_unsupported_block(hal_wdev_t *dev, uint8_t block, uint8_t *buf, size_t len) {
    (void)dev; (void)block; (void)buf; (void)len;
    return ESP_ERR_NOT_SUPPORTED;
}

static esp_err_t pn532_unsupported_wblock(hal_wdev_t *dev, uint8_t block, const uint8_t *buf, size_t len) {
    (void)dev; (void)block; (void)buf; (void)len;
    return ESP_ERR_NOT_SUPPORTED;
}

static esp_err_t pn532_sleep(hal_wdev_t *dev) {
    (void)dev;
    return ESP_OK;
}

const hal_nfc_ops_t g_hal_nfc_pn532_ops = {
    .driver_name = "pn532",
    .init = pn532_init,
    .deinit = pn532_deinit,
    .poll_tag = pn532_poll_tag,
    .read_block = pn532_unsupported_block,
    .write_block = pn532_unsupported_wblock,
    .sleep = pn532_sleep,
};

#endif /* PYLOTOS_ENABLE_NFC */
