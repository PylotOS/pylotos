/**
 * @file hal_rf_sx1262.c
 * @brief Semtech SX1262 Sub-GHz LoRa C HAL driver (`hal.rf`) with shared-SPI mutexing,
 *        Cardputer ADV Cap `PI4IOE5V6408` RF-switch guard, and zero-SPI-in-ISR DIO1 handling.
 */

#include "hal_wireless.h"

#if PYLOTOS_ENABLE_RF_SX1262

#include <stdlib.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_bus.h"

static const char *TAG = "hal_sx1262";

/* Semtech SX1262 SPI opcodes */
#define SX_CMD_SET_SLEEP            0x84
#define SX_CMD_SET_STANDBY          0x80
#define SX_CMD_SET_TX               0x83
#define SX_CMD_SET_RX               0x82
#define SX_CMD_SET_RX_DUTY_CYCLE    0x94
#define SX_CMD_SET_PACKET_TYPE      0x8A
#define SX_CMD_SET_RF_FREQ          0x86
#define SX_CMD_SET_PA_CONFIG        0x95
#define SX_CMD_SET_TX_PARAMS        0x8E
#define SX_CMD_SET_MOD_PARAMS       0x8B
#define SX_CMD_SET_PKT_PARAMS       0x8C
#define SX_CMD_SET_BUF_BASE         0x8F
#define SX_CMD_SET_DIO_IRQ_PARAMS   0x08
#define SX_CMD_GET_IRQ_STATUS       0x12
#define SX_CMD_CLR_IRQ_STATUS       0x02
#define SX_CMD_GET_RX_BUF_STATUS    0x13
#define SX_CMD_GET_PKT_STATUS       0x14
#define SX_CMD_SET_DIO2_RF_SWITCH   0x9D
#define SX_CMD_SET_DIO3_TCXO        0x97
#define SX_CMD_WRITE_REGISTER       0x0D
#define SX_CMD_WRITE_BUFFER         0x0E
#define SX_CMD_READ_BUFFER          0x1E

#define SX_IRQ_TX_DONE              0x0001u
#define SX_IRQ_RX_DONE              0x0002u
#define SX_IRQ_CRC_ERR              0x0040u
#define SX_IRQ_TIMEOUT              0x0200u

typedef struct {
    hal_rf_hw_cfg_t hw;
    spi_device_handle_t spi;
    volatile bool irq_pending;
    uint16_t sync_word;
    bool iq_invert;
    uint32_t wor_ms;
    bool sleeping;
} sx1262_ctx_t;

static void IRAM_ATTR sx1262_dio1_isr(void *arg) {
    /* Strict rule: NEVER perform SPI transactions or touch MP objects inside ISR. */
    hal_wdev_t *dev = (hal_wdev_t *)arg;
    sx1262_ctx_t *ctx = dev ? (sx1262_ctx_t *)dev->driver_ctx : NULL;
    if (!ctx) {
        return;
    }
    ctx->irq_pending = true;
    hal_wireless_notify_poll(dev, 0x0001u /* MP_STREAM_POLL_RD */);
}

static void sx_wait_busy(const sx1262_ctx_t *ctx, uint32_t max_ms) {
    if (ctx->hw.busy_gpio < 0) {
        esp_rom_delay_us(200);
        return;
    }
    int64_t deadline = esp_timer_get_time() + (int64_t)max_ms * 1000LL;
    while (gpio_get_level((gpio_num_t)ctx->hw.busy_gpio) != 0) {
        if (esp_timer_get_time() >= deadline) {
            break;
        }
        esp_rom_delay_us(50);
    }
}

static esp_err_t sx_rf_switch_set(const sx1262_ctx_t *ctx, bool tx_mode) {
    /* Cardputer ADV Cap LoRa-1262: PI4IOE5V6408 @ 0x43, P0 switches RF path before TX PA! */
    if (ctx->hw.rf_sw_i2c_port < 0 || ctx->hw.rf_sw_i2c_addr == 0) {
        return ESP_OK;
    }
    int p = ctx->hw.rf_sw_i2c_port;
    uint8_t a = ctx->hw.rf_sw_i2c_addr;
    uint8_t bit = (uint8_t)(1u << (ctx->hw.rf_sw_pin & 7u));
    /* PI4IOE5V6408 reg 0x03 = IO_DIR (1=output), reg 0x05 = OUT_STATE */
    int dir = hal_i2c_read_reg8(p, a, 0x03);
    if (dir < 0) {
        return ESP_ERR_NOT_FOUND;
    }
    (void)hal_i2c_write_reg8(p, a, 0x03, (uint8_t)((uint8_t)dir | bit));
    int out = hal_i2c_read_reg8(p, a, 0x05);
    uint8_t nv = (out >= 0) ? (uint8_t)out : 0u;
    nv = tx_mode ? (uint8_t)(nv | bit) : (uint8_t)(nv & ~bit);
    return hal_i2c_write_reg8(p, a, 0x05, nv);
}

static esp_err_t sx_xfer(sx1262_ctx_t *ctx, const uint8_t *tx, uint8_t *rx, size_t len) {
    if (!ctx || !ctx->spi || len == 0) {
        return ESP_ERR_INVALID_STATE;
    }
    hal_spi_bus_lock(ctx->hw.spi_host);
    sx_wait_busy(ctx, 20);
    spi_transaction_t t;
    memset(&t, 0, sizeof(t));
    t.length = len * 8u;
    t.tx_buffer = tx;
    t.rx_buffer = rx;
    esp_err_t err = spi_device_polling_transmit(ctx->spi, &t);
    sx_wait_busy(ctx, 10);
    hal_spi_bus_unlock(ctx->hw.spi_host);
    return err;
}

static esp_err_t sx_cmd(sx1262_ctx_t *ctx, uint8_t op, const uint8_t *args, size_t arg_len) {
    uint8_t buf[16];
    if (arg_len + 1u > sizeof(buf)) {
        return ESP_ERR_INVALID_ARG;
    }
    buf[0] = op;
    if (arg_len > 0 && args) {
        memcpy(buf + 1, args, arg_len);
    }
    return sx_xfer(ctx, buf, NULL, arg_len + 1u);
}

static uint8_t sx_bw_code(uint32_t bw_hz) {
    if (bw_hz >= 500000UL) return 0x06;
    if (bw_hz >= 250000UL) return 0x05;
    if (bw_hz >= 125000UL) return 0x04;
    if (bw_hz >= 62500UL)  return 0x03;
    return 0x04;
}

static esp_err_t sx_apply_modulation(hal_wdev_t *dev) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    uint8_t bw = sx_bw_code(dev->bw_hz);
    uint8_t ldro = ((dev->sf >= 11 && dev->bw_hz <= 125000UL) || (dev->sf >= 12 && dev->bw_hz <= 250000UL)) ? 1 : 0;
    uint8_t mod[4] = { dev->sf, bw, dev->cr, ldro };
    esp_err_t err = sx_cmd(ctx, SX_CMD_SET_MOD_PARAMS, mod, sizeof(mod));
    if (err != ESP_OK) {
        return err;
    }
    /* Write 2-byte LoRa sync word into SX1262 registers 0x0740..0x0741 */
    uint8_t sw[5] = {
        SX_CMD_WRITE_REGISTER, 0x07, 0x40,
        (uint8_t)((ctx->sync_word >> 8) & 0xFFu),
        (uint8_t)(ctx->sync_word & 0xFFu),
    };
    return sx_xfer(ctx, sw, NULL, sizeof(sw));
}

static esp_err_t sx1262_set_freq(hal_wdev_t *dev, uint32_t freq_hz) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    hal_rf_reg_state_t *reg = hal_wireless_rf_reg();
    if (!hal_rf_reg_freq_allowed(reg->region, freq_hz)) {
        return HAL_ERR_REGULATORY;
    }
    uint32_t rf_reg = (uint32_t)(((uint64_t)freq_hz << 25) / 32000000ULL);
    uint8_t args[4] = {
        (uint8_t)(rf_reg >> 24), (uint8_t)(rf_reg >> 16),
        (uint8_t)(rf_reg >> 8), (uint8_t)(rf_reg & 0xFFu),
    };
    esp_err_t err = sx_cmd(ctx, SX_CMD_SET_RF_FREQ, args, 4);
    if (err == ESP_OK) {
        dev->freq_hz = freq_hz;
    }
    return err;
}

static esp_err_t sx1262_set_power(hal_wdev_t *dev, int8_t dbm) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    hal_rf_reg_state_t *reg = hal_wireless_rf_reg();
    if (dbm > hal_rf_reg_max_dbm(reg->region, dev->freq_hz)) {
        return HAL_ERR_REGULATORY;
    }
    if (dbm < -9) dbm = -9;
    if (dbm > 22) dbm = 22;
    uint8_t pa[4] = { 0x04, 0x07, 0x00, 0x01 }; /* SX1262 HP PA up to +22 dBm */
    esp_err_t err = sx_cmd(ctx, SX_CMD_SET_PA_CONFIG, pa, 4);
    if (err != ESP_OK) {
        return err;
    }
    uint8_t tp[2] = { (uint8_t)dbm, 0x04 /* 200 us ramp */ };
    err = sx_cmd(ctx, SX_CMD_SET_TX_PARAMS, tp, 2);
    if (err == ESP_OK) {
        dev->tx_power_dbm = dbm;
    }
    return err;
}

static esp_err_t sx1262_init(hal_wdev_t *dev, const hal_rf_hw_cfg_t *hw) {
    if (!dev || !hw || hw->spi_host <= 0 || hw->cs_gpio < 0) {
        return ESP_ERR_INVALID_ARG;
    }
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)calloc(1, sizeof(sx1262_ctx_t));
    if (!ctx) {
        return ESP_ERR_NO_MEM;
    }
    ctx->hw = *hw;
    ctx->sync_word = 0x1424u; /* Private LoRa network sync word (0x12 equivalent) */
    dev->driver_ctx = ctx;

    if (hw->sck_gpio >= 0 && hw->mosi_gpio >= 0) {
        (void)hal_spi_bus_init(hw->spi_host, hw->sck_gpio, hw->mosi_gpio, hw->miso_gpio, 512);
    }
    if (hw->busy_gpio >= 0) {
        gpio_set_direction((gpio_num_t)hw->busy_gpio, GPIO_MODE_INPUT);
    }
    if (hw->rst_gpio >= 0) {
        gpio_set_direction((gpio_num_t)hw->rst_gpio, GPIO_MODE_OUTPUT);
        gpio_set_level((gpio_num_t)hw->rst_gpio, 0);
        vTaskDelay(pdMS_TO_TICKS(2));
        gpio_set_level((gpio_num_t)hw->rst_gpio, 1);
        vTaskDelay(pdMS_TO_TICKS(5));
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

    uint8_t stby = 0x00; /* STDBY_RC */
    (void)sx_cmd(ctx, SX_CMD_SET_STANDBY, &stby, 1);
    if (hw->dio3_tcxo) {
        uint8_t tcxo[4] = { 0x02 /* 1.8V */, 0x00, 0x01, 0x40 /* 5 ms */ };
        (void)sx_cmd(ctx, SX_CMD_SET_DIO3_TCXO, tcxo, 4);
    }
    if (hw->dio2_rf_switch) {
        uint8_t en = 0x01;
        (void)sx_cmd(ctx, SX_CMD_SET_DIO2_RF_SWITCH, &en, 1);
    }
    uint8_t pkt_type = 0x01; /* PACKET_TYPE_LORA */
    (void)sx_cmd(ctx, SX_CMD_SET_PACKET_TYPE, &pkt_type, 1);
    uint8_t base[2] = { 0x00, 0x00 };
    (void)sx_cmd(ctx, SX_CMD_SET_BUF_BASE, base, 2);

    uint16_t irq_mask = SX_IRQ_TX_DONE | SX_IRQ_RX_DONE | SX_IRQ_CRC_ERR | SX_IRQ_TIMEOUT;
    uint8_t irq[8] = {
        (uint8_t)(irq_mask >> 8), (uint8_t)(irq_mask & 0xFFu),
        (uint8_t)(irq_mask >> 8), (uint8_t)(irq_mask & 0xFFu),
        0, 0, 0, 0,
    };
    (void)sx_cmd(ctx, SX_CMD_SET_DIO_IRQ_PARAMS, irq, 8);

    if (hw->irq_gpio >= 0) {
        gpio_config_t io = {
            .pin_bit_mask = 1ULL << hw->irq_gpio,
            .mode = GPIO_MODE_INPUT,
            .intr_type = GPIO_INTR_POSEDGE,
        };
        (void)gpio_config(&io);
        (void)gpio_install_isr_service(0);
        (void)gpio_isr_handler_add((gpio_num_t)hw->irq_gpio, sx1262_dio1_isr, dev);
    }

    (void)sx_rf_switch_set(ctx, false);
    (void)sx1262_set_freq(dev, dev->freq_hz);
    (void)sx1262_set_power(dev, dev->tx_power_dbm);
    (void)sx_apply_modulation(dev);
    ESP_LOGI(TAG, "SX1262 initialized on SPI%d CS=%d (rf_sw=0x%02x)",
             (int)hw->spi_host, (int)hw->cs_gpio, (unsigned)hw->rf_sw_i2c_addr);
    return ESP_OK;
}

static esp_err_t sx1262_deinit(hal_wdev_t *dev) {
    sx1262_ctx_t *ctx = dev ? (sx1262_ctx_t *)dev->driver_ctx : NULL;
    if (!ctx) {
        return ESP_OK;
    }
    if (ctx->hw.irq_gpio >= 0) {
        (void)gpio_isr_handler_remove((gpio_num_t)ctx->hw.irq_gpio);
    }
    (void)sx_rf_switch_set(ctx, false);
    uint8_t sleep_cfg = 0x00; /* Cold sleep */
    (void)sx_cmd(ctx, SX_CMD_SET_SLEEP, &sleep_cfg, 1);
    if (ctx->spi) {
        (void)spi_bus_remove_device(ctx->spi);
        ctx->spi = NULL;
    }
    free(ctx);
    dev->driver_ctx = NULL;
    return ESP_OK;
}

static esp_err_t sx1262_start_tx(
    hal_wdev_t *dev, const uint8_t *payload, size_t len, uint32_t timeout_ms) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    if (!ctx || !payload || len == 0 || len > 255) {
        return ESP_ERR_INVALID_ARG;
    }
    /* Guard Cardputer ADV Cap LoRa PI4IOE5V6408 P0 RF switch BEFORE engaging TX PA */
    esp_err_t sw_err = sx_rf_switch_set(ctx, true);
    if (sw_err != ESP_OK) {
        return sw_err;
    }
    uint8_t stby = 0x00;
    (void)sx_cmd(ctx, SX_CMD_SET_STANDBY, &stby, 1);
    uint8_t pp[6] = {
        (uint8_t)(dev->preamble >> 8), (uint8_t)(dev->preamble & 0xFFu),
        0x00 /* explicit header */, (uint8_t)len,
        dev->crc_on ? 0x01u : 0x00u,
        ctx->iq_invert ? 0x01u : 0x00u,
    };
    (void)sx_cmd(ctx, SX_CMD_SET_PKT_PARAMS, pp, 6);

    uint8_t wbuf[258];
    wbuf[0] = SX_CMD_WRITE_BUFFER;
    wbuf[1] = 0x00; /* offset 0 */
    memcpy(wbuf + 2, payload, len);
    esp_err_t err = sx_xfer(ctx, wbuf, NULL, len + 2u);
    if (err != ESP_OK) {
        (void)sx_rf_switch_set(ctx, false);
        return err;
    }
    uint8_t clr[2] = { 0xFF, 0xFF };
    (void)sx_cmd(ctx, SX_CMD_CLR_IRQ_STATUS, clr, 2);
    uint32_t ticks = (timeout_ms == 0) ? 0 : (timeout_ms * 64u); /* 15.625 us ticks */
    if (ticks > 0xFFFFFFu) ticks = 0xFFFFFFu;
    uint8_t tx_args[3] = {
        (uint8_t)(ticks >> 16), (uint8_t)(ticks >> 8), (uint8_t)(ticks & 0xFFu),
    };
    return sx_cmd(ctx, SX_CMD_SET_TX, tx_args, 3);
}

static esp_err_t sx1262_start_rx(hal_wdev_t *dev, uint32_t window_ms) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    (void)sx_rf_switch_set(ctx, false);
    uint8_t pp[6] = {
        (uint8_t)(dev->preamble >> 8), (uint8_t)(dev->preamble & 0xFFu),
        0x00, 0xFF, dev->crc_on ? 0x01u : 0x00u, ctx->iq_invert ? 0x01u : 0x00u,
    };
    (void)sx_cmd(ctx, SX_CMD_SET_PKT_PARAMS, pp, 6);
    uint8_t clr[2] = { 0xFF, 0xFF };
    (void)sx_cmd(ctx, SX_CMD_CLR_IRQ_STATUS, clr, 2);
    if (ctx->wor_ms > 0) {
        uint32_t rx_t = 3200; /* ~50 ms listen */
        uint32_t slp_t = ctx->wor_ms * 64u;
        uint8_t wor[6] = {
            (uint8_t)(rx_t >> 16), (uint8_t)(rx_t >> 8), (uint8_t)(rx_t & 0xFFu),
            (uint8_t)(slp_t >> 16), (uint8_t)(slp_t >> 8), (uint8_t)(slp_t & 0xFFu),
        };
        return sx_cmd(ctx, SX_CMD_SET_RX_DUTY_CYCLE, wor, 6);
    }
    uint32_t ticks = (window_ms == 0) ? 0xFFFFFFu /* continuous RX */ : (window_ms * 64u);
    if (ticks > 0xFFFFFFu) ticks = 0xFFFFFFu;
    uint8_t rx_args[3] = {
        (uint8_t)(ticks >> 16), (uint8_t)(ticks >> 8), (uint8_t)(ticks & 0xFFu),
    };
    return sx_cmd(ctx, SX_CMD_SET_RX, rx_args, 3);
}

static esp_err_t sx1262_sleep(hal_wdev_t *dev, bool warm_start) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    (void)sx_rf_switch_set(ctx, false);
    uint8_t cfg = warm_start ? 0x04u : 0x00u;
    ctx->sleeping = true;
    return sx_cmd(ctx, SX_CMD_SET_SLEEP, &cfg, 1);
}

static esp_err_t sx1262_wakeup(hal_wdev_t *dev) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    uint8_t stby = 0x00;
    ctx->sleeping = false;
    return sx_cmd(ctx, SX_CMD_SET_STANDBY, &stby, 1);
}

static esp_err_t sx1262_set_param(hal_wdev_t *dev, hal_rf_param_id_t key, int32_t val) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    switch (key) {
        case HAL_RF_PARAM_SF:
            if (val < 5 || val > 12) return ESP_ERR_INVALID_ARG;
            dev->sf = (uint8_t)val;
            return sx_apply_modulation(dev);
        case HAL_RF_PARAM_BW_HZ:
            dev->bw_hz = (uint32_t)val;
            return sx_apply_modulation(dev);
        case HAL_RF_PARAM_CR:
            if (val < 1 || val > 4) return ESP_ERR_INVALID_ARG;
            dev->cr = (uint8_t)val;
            return sx_apply_modulation(dev);
        case HAL_RF_PARAM_SYNC_WORD:
            ctx->sync_word = (val <= 0xFF)
                                 ? (uint16_t)(((val & 0xF0) << 8) | 0x0400 | ((val & 0x0F) << 4) | 0x04)
                                 : (uint16_t)val;
            return sx_apply_modulation(dev);
        case HAL_RF_PARAM_PREAMBLE:
            dev->preamble = (uint16_t)(val < 4 ? 4 : val);
            return ESP_OK;
        case HAL_RF_PARAM_CRC:
            dev->crc_on = (val != 0);
            return ESP_OK;
        case HAL_RF_PARAM_IQ_INVERT:
            ctx->iq_invert = (val != 0);
            return ESP_OK;
        case HAL_RF_PARAM_WOR_MS:
            ctx->wor_ms = (val > 0) ? (uint32_t)val : 0u;
            return ESP_OK;
        default:
            return ESP_ERR_NOT_SUPPORTED;
    }
}

static esp_err_t sx1262_get_param(hal_wdev_t *dev, hal_rf_param_id_t key, int32_t *out_val) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    if (!out_val) return ESP_ERR_INVALID_ARG;
    switch (key) {
        case HAL_RF_PARAM_SF:        *out_val = dev->sf; return ESP_OK;
        case HAL_RF_PARAM_BW_HZ:     *out_val = (int32_t)dev->bw_hz; return ESP_OK;
        case HAL_RF_PARAM_CR:        *out_val = dev->cr; return ESP_OK;
        case HAL_RF_PARAM_SYNC_WORD: *out_val = ctx->sync_word; return ESP_OK;
        case HAL_RF_PARAM_PREAMBLE:  *out_val = dev->preamble; return ESP_OK;
        case HAL_RF_PARAM_CRC:       *out_val = dev->crc_on ? 1 : 0; return ESP_OK;
        case HAL_RF_PARAM_IQ_INVERT: *out_val = ctx->iq_invert ? 1 : 0; return ESP_OK;
        case HAL_RF_PARAM_WOR_MS:    *out_val = (int32_t)ctx->wor_ms; return ESP_OK;
        default:                     return ESP_ERR_NOT_SUPPORTED;
    }
}

static esp_err_t sx1262_poll_service(hal_wdev_t *dev) {
    sx1262_ctx_t *ctx = (sx1262_ctx_t *)dev->driver_ctx;
    if (!ctx || (!ctx->irq_pending && ctx->hw.irq_gpio >= 0)) {
        return ESP_OK;
    }
    ctx->irq_pending = false;

    uint8_t req[4] = { SX_CMD_GET_IRQ_STATUS, 0, 0, 0 };
    uint8_t rsp[4] = { 0 };
    if (sx_xfer(ctx, req, rsp, 4) != ESP_OK) {
        return ESP_FAIL;
    }
    uint16_t flags = (uint16_t)(((uint16_t)rsp[2] << 8) | rsp[3]);
    if (flags == 0) {
        return ESP_OK;
    }
    uint8_t clr[2] = { (uint8_t)(flags >> 8), (uint8_t)(flags & 0xFFu) };
    (void)sx_cmd(ctx, SX_CMD_CLR_IRQ_STATUS, clr, 2);

    if (flags & SX_IRQ_TX_DONE) {
        (void)sx_rf_switch_set(ctx, false);
        hal_wireless_notify_poll(dev, 0x0004u /* MP_STREAM_POLL_WR */);
    }
    if ((flags & SX_IRQ_RX_DONE) && !(flags & SX_IRQ_CRC_ERR)) {
        uint8_t bs_tx[4] = { SX_CMD_GET_RX_BUF_STATUS, 0, 0, 0 };
        uint8_t bs_rx[4] = { 0 };
        if (sx_xfer(ctx, bs_tx, bs_rx, 4) == ESP_OK) {
            uint8_t plen = bs_rx[2];
            uint8_t poff = bs_rx[3];
            if (plen > 0) {
                uint8_t ps_tx[5] = { SX_CMD_GET_PKT_STATUS, 0, 0, 0, 0 };
                uint8_t ps_rx[5] = { 0 };
                (void)sx_xfer(ctx, ps_tx, ps_rx, 5);

                uint8_t rb_tx[259];
                uint8_t rb_rx[259];
                memset(rb_tx, 0, (size_t)plen + 3u);
                rb_tx[0] = SX_CMD_READ_BUFFER;
                rb_tx[1] = poff;
                if (sx_xfer(ctx, rb_tx, rb_rx, (size_t)plen + 3u) == ESP_OK) {
                    hal_wpkt_meta_t meta;
                    memset(&meta, 0, sizeof(meta));
                    meta.len = plen;
                    meta.rssi = -(int16_t)(ps_rx[2] / 2);
                    meta.snr = (int8_t)ps_rx[3];
                    meta.ts_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
                    if (hal_wring_push(&dev->rx_ring, rb_rx + 3, plen, &meta)) {
                        hal_wireless_notify_poll(dev, 0x0001u);
                    }
                }
            }
        }
    }
    return ESP_OK;
}

const hal_rf_ops_t g_hal_rf_sx1262_ops = {
    .driver_name = "sx1262",
    .init = sx1262_init,
    .deinit = sx1262_deinit,
    .set_freq_hz = sx1262_set_freq,
    .set_tx_power_dbm = sx1262_set_power,
    .start_tx = sx1262_start_tx,
    .start_rx = sx1262_start_rx,
    .sleep = sx1262_sleep,
    .wakeup = sx1262_wakeup,
    .set_param = sx1262_set_param,
    .get_param = sx1262_get_param,
    .poll_service = sx1262_poll_service,
};

#endif /* PYLOTOS_ENABLE_RF_SX1262 */
