/**
 * @file hal_ir_rmt.c
 * @brief Hardware ESP-IDF v5.5 RMT v2 infrared TX/RX driver (`hal.ir`).
 *
 * Uses zero CPU bit-banging:
 * - TX: 38 kHz (configurable) hardware carrier + NEC framing or arbitrary microsecond pulse trains.
 * - RX: Non-blocking RMT RX ISR pushing captured pulse trains into a static C ringbuffer and
 *   signaling `MP_STREAM_POLL_RD` for `asyncio` consumers.
 */

#include "hal_wireless.h"

#include <stdlib.h>
#include <string.h>
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "sdkconfig.h"

#if PYLOTOS_ENABLE_IR && SOC_RMT_SUPPORTED
#include "driver/rmt_rx.h"
#include "driver/rmt_tx.h"
#include "driver/rmt_types.h"
#endif

static hal_wdev_t s_ir_dev;
static bool s_ir_open = false;
static hal_ir_hw_cfg_t s_ir_cfg;

#if PYLOTOS_ENABLE_IR && SOC_RMT_SUPPORTED
static rmt_channel_handle_t s_tx_chan = NULL;
static rmt_channel_handle_t s_rx_chan = NULL;
static rmt_encoder_handle_t s_copy_enc = NULL;
static rmt_symbol_word_t s_rx_syms[64];

static bool IRAM_ATTR ir_rx_done_cb(
    rmt_channel_handle_t chan, const rmt_rx_done_event_data_t *edata, void *user_ctx) {
    (void)chan;
    hal_wdev_t *dev = (hal_wdev_t *)user_ctx;
    if (!dev || !edata || edata->num_symbols == 0) {
        return false;
    }
    uint16_t pulses[128];
    size_t n = 0;
    for (size_t i = 0; i < edata->num_symbols && n + 2 <= 128; ++i) {
        pulses[n++] = edata->received_symbols[i].duration0;
        pulses[n++] = edata->received_symbols[i].duration1;
    }
    hal_wpkt_meta_t meta;
    memset(&meta, 0, sizeof(meta));
    meta.len = (uint16_t)(n * sizeof(uint16_t));
    if (hal_wring_push(&dev->rx_ring, (const uint8_t *)pulses, meta.len, &meta)) {
        hal_wireless_notify_poll(dev, 0x0001u);
    }
    rmt_receive_config_t rcfg = {
        .signal_range_min_ns = 1250,
        .signal_range_max_ns = 12000000,
    };
    (void)rmt_receive(s_rx_chan, s_rx_syms, sizeof(s_rx_syms), &rcfg);
    return false;
}
#endif

esp_err_t hal_ir_open(const hal_ir_hw_cfg_t *cfg, const char *port_name, hal_wdev_t **out_dev) {
    (void)port_name;
#if PYLOTOS_ENABLE_IR && SOC_RMT_SUPPORTED
    hal_ir_hw_cfg_t eff = { .tx_gpio = -1, .rx_gpio = -1, .carrier_hz = 38000 };
    if (cfg) {
        eff = *cfg;
    } else {
        const hal_wireless_board_cfg_t *bc = hal_wireless_get_board_cfg();
        if (bc && bc->onboard_ir) {
            eff = *bc->onboard_ir;
        }
    }
    if (eff.tx_gpio < 0 && eff.rx_gpio < 0) {
        return ESP_ERR_NOT_FOUND;
    }
    if (eff.carrier_hz == 0) {
        eff.carrier_hz = 38000;
    }
    if (s_ir_open) {
        (void)hal_ir_close();
    }

    if (eff.tx_gpio >= 0) {
        rmt_tx_channel_config_t tx_cfg = {
            .gpio_num = (gpio_num_t)eff.tx_gpio,
            .clk_src = RMT_CLK_SRC_DEFAULT,
            .resolution_hz = 1000000, /* 1 us tick */
            .mem_block_symbols = 64,
            .trans_queue_depth = 2,
        };
        esp_err_t err = rmt_new_tx_channel(&tx_cfg, &s_tx_chan);
        if (err != ESP_OK) {
            return err;
        }
        rmt_carrier_config_t carrier = {
            .frequency_hz = eff.carrier_hz,
            .duty_cycle = 0.33f,
            .flags = { .polarity_active_low = false },
        };
        (void)rmt_apply_carrier(s_tx_chan, &carrier);
        rmt_copy_encoder_config_t enc_cfg = {};
        err = rmt_new_copy_encoder(&enc_cfg, &s_copy_enc);
        if (err != ESP_OK) {
            (void)rmt_del_channel(s_tx_chan);
            s_tx_chan = NULL;
            return err;
        }
        (void)rmt_enable(s_tx_chan);
    }

    memset(&s_ir_dev, 0, sizeof(s_ir_dev));
    s_ir_dev.wclass = HAL_WCLASS_IR;
    s_ir_dev.owner = HAL_OWNER_APP;
    s_ir_dev.driver_name = "rmt_ir";
    s_ir_dev.active = true;
    s_ir_dev.freq_hz = eff.carrier_hz;

    if (eff.rx_gpio >= 0) {
        size_t sz = hal_wring_storage_size(4, 256);
        s_ir_dev.rx_storage = (uint8_t *)heap_caps_malloc(sz, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
        if (s_ir_dev.rx_storage) {
            hal_wring_init(&s_ir_dev.rx_ring, s_ir_dev.rx_storage, 4, 256);
            rmt_rx_channel_config_t rx_cfg = {
                .gpio_num = (gpio_num_t)eff.rx_gpio,
                .clk_src = RMT_CLK_SRC_DEFAULT,
                .resolution_hz = 1000000,
                .mem_block_symbols = 64,
            };
            if (rmt_new_rx_channel(&rx_cfg, &s_rx_chan) == ESP_OK) {
                rmt_rx_event_callbacks_t cbs = { .on_recv_done = ir_rx_done_cb };
                (void)rmt_rx_register_event_callbacks(s_rx_chan, &cbs, &s_ir_dev);
                (void)rmt_enable(s_rx_chan);
                rmt_receive_config_t rcfg = {
                    .signal_range_min_ns = 1250,
                    .signal_range_max_ns = 12000000,
                };
                (void)rmt_receive(s_rx_chan, s_rx_syms, sizeof(s_rx_syms), &rcfg);
            }
        }
    }

    s_ir_cfg = eff;
    s_ir_open = true;
    if (out_dev) {
        *out_dev = &s_ir_dev;
    }
    return ESP_OK;
#else
    (void)cfg;
    (void)out_dev;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_ir_close(void) {
#if PYLOTOS_ENABLE_IR && SOC_RMT_SUPPORTED
    if (s_tx_chan) {
        (void)rmt_disable(s_tx_chan);
        (void)rmt_del_channel(s_tx_chan);
        s_tx_chan = NULL;
    }
    if (s_copy_enc) {
        (void)rmt_del_encoder(s_copy_enc);
        s_copy_enc = NULL;
    }
    if (s_rx_chan) {
        (void)rmt_disable(s_rx_chan);
        (void)rmt_del_channel(s_rx_chan);
        s_rx_chan = NULL;
    }
    if (s_ir_dev.rx_storage) {
        free(s_ir_dev.rx_storage);
        s_ir_dev.rx_storage = NULL;
    }
#endif
    s_ir_dev.active = false;
    s_ir_open = false;
    return ESP_OK;
}

esp_err_t hal_ir_tx_pulses_us(const uint16_t *pulses_us, size_t count, uint32_t carrier_hz) {
#if PYLOTOS_ENABLE_IR && SOC_RMT_SUPPORTED
    if (!pulses_us || count == 0 || count > 256) {
        return ESP_ERR_INVALID_ARG;
    }
    if (!s_ir_open) {
        esp_err_t oe = hal_ir_open(NULL, NULL, NULL);
        if (oe != ESP_OK) {
            return oe;
        }
    }
    if (!s_tx_chan || !s_copy_enc) {
        return ESP_ERR_INVALID_STATE;
    }
    if (carrier_hz > 0 && carrier_hz != s_ir_cfg.carrier_hz) {
        rmt_carrier_config_t carrier = {
            .frequency_hz = carrier_hz,
            .duty_cycle = 0.33f,
            .flags = { .polarity_active_low = false },
        };
        (void)rmt_apply_carrier(s_tx_chan, &carrier);
        s_ir_cfg.carrier_hz = carrier_hz;
    }
    rmt_symbol_word_t syms[128];
    size_t nsym = (count + 1u) / 2u;
    if (nsym > 128) {
        nsym = 128;
    }
    for (size_t i = 0; i < nsym; ++i) {
        uint16_t d0 = pulses_us[i * 2u];
        uint16_t d1 = (i * 2u + 1u < count) ? pulses_us[i * 2u + 1u] : 0;
        syms[i].level0 = 1;
        syms[i].duration0 = d0 > 32767 ? 32767 : d0;
        syms[i].level1 = 0;
        syms[i].duration1 = d1 > 32767 ? 32767 : d1;
    }
    rmt_transmit_config_t tcfg = { .loop_count = 0 };
    esp_err_t err = rmt_transmit(s_tx_chan, s_copy_enc, syms, nsym * sizeof(rmt_symbol_word_t), &tcfg);
    if (err == ESP_OK) {
        err = rmt_tx_wait_all_done(s_tx_chan, 200);
        s_ir_dev.tx_count++;
    }
    return err;
#else
    (void)pulses_us;
    (void)count;
    (void)carrier_hz;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_ir_tx_nec(uint16_t addr, uint16_t cmd) {
    /* Standard NEC 32-bit frame: 9000/4500 leader + 32 bits + 560 us stop mark */
    uint16_t pulses[68];
    size_t n = 0;
    pulses[n++] = 9000;
    pulses[n++] = 4500;
    uint32_t frame = ((uint32_t)(addr & 0xFFu)) |
                     ((uint32_t)(((addr > 0xFFu) ? (addr >> 8) : (~addr & 0xFFu)) & 0xFFu) << 8) |
                     ((uint32_t)(cmd & 0xFFu) << 16) |
                     ((uint32_t)(((cmd > 0xFFu) ? (cmd >> 8) : (~cmd & 0xFFu)) & 0xFFu) << 24);
    for (int b = 0; b < 32; ++b) {
        pulses[n++] = 560;
        pulses[n++] = ((frame >> b) & 1u) ? 1690 : 560;
    }
    pulses[n++] = 560;
    pulses[n++] = 560;
    return hal_ir_tx_pulses_us(pulses, n, 38000);
}

int32_t hal_ir_rx_into(uint16_t *out_pulses_us, size_t max_count) {
    if (!s_ir_open || !s_ir_dev.rx_storage || !out_pulses_us || max_count == 0) {
        return -1;
    }
    int32_t bytes = hal_wring_pop_into(
        &s_ir_dev.rx_ring, (uint8_t *)out_pulses_us, max_count * sizeof(uint16_t), NULL);
    if (hal_wring_count(&s_ir_dev.rx_ring) == 0) {
        __sync_fetch_and_and(&s_ir_dev.poll_flags, ~0x0001u);
    }
    return (bytes < 0) ? -1 : (bytes / (int32_t)sizeof(uint16_t));
}

hal_wdev_t *hal_ir_dev(void) {
    return s_ir_open ? &s_ir_dev : NULL;
}
