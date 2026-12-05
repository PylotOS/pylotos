/**
 * @file hal_tone.c
 * @brief Core 0 pinned DMA full-duplex I2S TX/RX audio engine and system tone generator.
 *
 * Replaces the legacy square-wave-only beep helper with:
 * - Full-duplex I2S TX/RX (`ES8311` + MEMS mic, `NS4168` + PDM mic, `AW88298` + `ES7210`)
 *   backed by Core 0 FreeRTOS DMA pump task + lock-free TX/RX byte ringbuffers.
 * - Clean `hal_audio_beep()` compatibility across I2S codecs and PWM buzzers.
 */

#include "hal_audio.h"

#include <stdlib.h>
#include <string.h>
#if PYLOTOS_HAS_BUZZER
#include "driver/ledc.h"
#endif
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"
#include "soc/soc_caps.h"

#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO
#include "driver/i2s_std.h"
#include "esp_heap_caps.h"
#include "freertos/ringbuf.h"
#include "hal_bus.h"
#endif

static hal_audio_cfg_t s_acfg;
static hal_audio_status_t s_astat;

#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO
static bool s_codec_ready = false;

/** Bring up ES8311 (`0x18`) full-duplex DAC + ADC (Cardputer ADV) or AW88298 (`0x36`). */
static void ensure_codec_init(bool enable_rx, uint8_t volume_pct) {
    if (!hal_i2c_bus_is_ready(s_acfg.i2c_port)) {
        return;
    }
    int p = s_acfg.i2c_port;
    uint8_t a = s_acfg.codec_i2c_addr;
    if (a == 0 || hal_i2c_probe(p, a) != ESP_OK) {
        return;
    }
    if (s_acfg.kind == HAL_AUDIO_I2S_ES8311) {
        if (!s_codec_ready) {
            (void)hal_i2c_write_reg8(p, a, 0x00, 0x1F);
            vTaskDelay(pdMS_TO_TICKS(5));
            (void)hal_i2c_write_reg8(p, a, 0x00, 0x80); /* CSM power on */
            (void)hal_i2c_write_reg8(p, a, 0x01, 0xBF); /* MCLK = BCLK, DAC+ADC clocks */
            (void)hal_i2c_write_reg8(p, a, 0x02, 0x18); /* MULT_PRE = 3 */
            (void)hal_i2c_write_reg8(p, a, 0x09, 0x0C); /* 16-bit Philips I2S DAC */
            (void)hal_i2c_write_reg8(p, a, 0x0A, 0x0C); /* 16-bit Philips I2S ADC */
            (void)hal_i2c_write_reg8(p, a, 0x0D, 0x01); /* Analog power up */
            (void)hal_i2c_write_reg8(p, a, 0x12, 0x00); /* Enable DAC */
            (void)hal_i2c_write_reg8(p, a, 0x13, 0x10); /* Enable HP/SPK drive */
            (void)hal_i2c_write_reg8(p, a, 0x37, 0x08); /* Bypass DAC equalizer */
            if (enable_rx) {
                (void)hal_i2c_write_reg8(p, a, 0x14, 0x1A); /* Analog mic PGA +18 dB */
                (void)hal_i2c_write_reg8(p, a, 0x17, 0xBF); /* ADC digital volume 0 dB */
            }
            s_codec_ready = true;
        }
        uint8_t dac_vol = (uint8_t)((uint32_t)volume_pct * 0xBFu / 100u);
        (void)hal_i2c_write_reg8(p, a, 0x32, dac_vol);
    } else if (s_acfg.kind == HAL_AUDIO_I2S_AW88298 && !s_codec_ready) {
        /* Minimal AW88298 speaker amp wakeup + ES7210 mic ADC init (M5Stack CoreS3) */
        (void)hal_i2c_write_reg8(p, a, 0x04, 0x00); /* SYSCTRL active */
        if (enable_rx && s_acfg.mic_i2c_addr != 0 && hal_i2c_probe(p, s_acfg.mic_i2c_addr) == ESP_OK) {
            (void)hal_i2c_write_reg8(p, s_acfg.mic_i2c_addr, 0x00, 0x41); /* ES7210 reset+enable */
            (void)hal_i2c_write_reg8(p, s_acfg.mic_i2c_addr, 0x06, 0x00); /* Power on */
        }
        s_codec_ready = true;
    }
}
#endif

#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO && PYLOTOS_ENABLE_AUDIO_STREAM
static i2s_chan_handle_t s_tx_chan = NULL;
static i2s_chan_handle_t s_rx_chan = NULL;
static RingbufHandle_t s_tx_rb = NULL;
static RingbufHandle_t s_rx_rb = NULL;
static TaskHandle_t s_audio_task = NULL;
static volatile bool s_audio_run = false;

static void audio_core0_dma_task(void *arg) {
    (void)arg;
    uint8_t chunk[512];
    while (s_audio_run) {
        /* 1. Drain TX ringbuffer -> I2S DMA */
        if (s_tx_chan && s_tx_rb) {
            size_t item_sz = 0;
            uint8_t *item = (uint8_t *)xRingbufferReceiveUpTo(
                s_tx_rb, &item_sz, pdMS_TO_TICKS(10), sizeof(chunk));
            if (item && item_sz > 0) {
                /* Apply software volume scaling for raw NS4168 / simple I2S codecs */
                memcpy(chunk, item, item_sz);
                vRingbufferReturnItem(s_tx_rb, item);
                if (s_acfg.kind == HAL_AUDIO_I2S_SIMPLE && s_astat.volume_pct < 100) {
                    int16_t *s = (int16_t *)chunk;
                    size_t n = item_sz / 2u;
                    int32_t vol = s_astat.volume_pct;
                    for (size_t i = 0; i < n; ++i) {
                        s[i] = (int16_t)(((int32_t)s[i] * vol) / 100);
                    }
                }
                size_t written = 0;
                (void)i2s_channel_write(s_tx_chan, chunk, item_sz, &written, 30);
                s_astat.tx_bytes += (uint32_t)written;
            } else {
                s_astat.tx_underruns++;
            }
        }
        /* 2. Pull full-duplex RX DMA -> RX ringbuffer */
        if (s_rx_chan && s_rx_rb) {
            size_t got = 0;
            if (i2s_channel_read(s_rx_chan, chunk, sizeof(chunk), &got, 5) == ESP_OK && got > 0) {
                if (xRingbufferSend(s_rx_rb, chunk, got, 0) == pdTRUE) {
                    s_astat.rx_bytes += (uint32_t)got;
                } else {
                    s_astat.rx_overruns++;
                }
            }
        }
        if (!s_tx_chan && !s_rx_chan) {
            vTaskDelay(pdMS_TO_TICKS(10));
        }
    }
    s_audio_task = NULL;
    vTaskDelete(NULL);
}
#endif

esp_err_t hal_audio_init(const hal_audio_cfg_t *cfg) {
    if (cfg == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    s_acfg = *cfg;
    memset(&s_astat, 0, sizeof(s_astat));
    s_astat.kind = cfg->kind;
    s_astat.volume_pct = 80;
#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO
    s_codec_ready = false;
#endif
    return ESP_OK;
}

esp_err_t hal_audio_open(uint32_t sample_rate_hz, uint8_t channels, bool enable_rx, uint8_t volume_pct) {
#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO && PYLOTOS_ENABLE_AUDIO_STREAM
    if (s_acfg.kind == HAL_AUDIO_NONE || s_acfg.kind == HAL_AUDIO_PWM_BUZZER) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    if (s_acfg.i2s_bclk_gpio < 0 || s_acfg.i2s_ws_gpio < 0 || s_acfg.i2s_dout_gpio < 0) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    if (sample_rate_hz < 8000 || sample_rate_hz > 48000) {
        return ESP_ERR_INVALID_ARG;
    }
    if (channels < 1 || channels > 2) {
        channels = 2;
    }
    if (volume_pct > 100) {
        volume_pct = 100;
    }
    if (s_astat.open) {
        (void)hal_audio_close();
    }

    bool do_rx = enable_rx && (s_acfg.i2s_din_gpio >= 0);
    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_AUTO, I2S_ROLE_MASTER);
    chan_cfg.dma_desc_num = 6;
    chan_cfg.dma_frame_num = 256;
    esp_err_t err = i2s_new_channel(&chan_cfg, &s_tx_chan, do_rx ? &s_rx_chan : NULL);
    if (err != ESP_OK) {
        return err;
    }

    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(sample_rate_hz),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(
            I2S_DATA_BIT_WIDTH_16BIT,
            (channels == 1) ? I2S_SLOT_MODE_MONO : I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {
            .mclk = (s_acfg.i2s_mclk_gpio >= 0) ? (gpio_num_t)s_acfg.i2s_mclk_gpio : I2S_GPIO_UNUSED,
            .bclk = (gpio_num_t)s_acfg.i2s_bclk_gpio,
            .ws = (gpio_num_t)s_acfg.i2s_ws_gpio,
            .dout = (gpio_num_t)s_acfg.i2s_dout_gpio,
            .din = do_rx ? (gpio_num_t)s_acfg.i2s_din_gpio : I2S_GPIO_UNUSED,
        },
    };
    err = i2s_channel_init_std_mode(s_tx_chan, &std_cfg);
    if (err == ESP_OK && s_rx_chan) {
        err = i2s_channel_init_std_mode(s_rx_chan, &std_cfg);
    }
    if (err == ESP_OK) {
        err = i2s_channel_enable(s_tx_chan);
    }
    if (err == ESP_OK && s_rx_chan) {
        err = i2s_channel_enable(s_rx_chan);
    }
    if (err != ESP_OK) {
        (void)hal_audio_close();
        return err;
    }

    s_tx_rb = xRingbufferCreate(4096, RINGBUF_TYPE_BYTEBUF);
    if (do_rx) {
        s_rx_rb = xRingbufferCreate(4096, RINGBUF_TYPE_BYTEBUF);
    }
    if (!s_tx_rb || (do_rx && !s_rx_rb)) {
        (void)hal_audio_close();
        return ESP_ERR_NO_MEM;
    }

    ensure_codec_init(do_rx, volume_pct);
    s_astat.open = true;
    s_astat.full_duplex = do_rx;
    s_astat.sample_rate_hz = sample_rate_hz;
    s_astat.channels = channels;
    s_astat.bits_per_sample = 16;
    s_astat.volume_pct = volume_pct;
    s_astat.tx_bytes = 0;
    s_astat.rx_bytes = 0;
    s_astat.tx_underruns = 0;
    s_astat.rx_overruns = 0;

    s_audio_run = true;
    /* Pin real-time I2S DMA pump to Core 0 (Protocol CPU), keeping Core 1 MicroPython smooth */
    xTaskCreatePinnedToCore(audio_core0_dma_task, "pylot_audio", 3072, NULL, 6, &s_audio_task, 0);
    return ESP_OK;
#else
    (void)sample_rate_hz;
    (void)channels;
    (void)enable_rx;
    (void)volume_pct;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

int32_t hal_audio_write(const uint8_t *pcm, size_t len, uint32_t timeout_ms) {
#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO && PYLOTOS_ENABLE_AUDIO_STREAM
    if (!s_astat.open || !s_tx_rb || !pcm || len == 0) {
        return -1;
    }
    if (xRingbufferSend(s_tx_rb, pcm, len, pdMS_TO_TICKS(timeout_ms)) != pdTRUE) {
        return 0;
    }
    return (int32_t)len;
#else
    (void)pcm;
    (void)len;
    (void)timeout_ms;
    return -1;
#endif
}

int32_t hal_audio_read_into(uint8_t *dst, size_t max_len, uint32_t timeout_ms) {
#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO && PYLOTOS_ENABLE_AUDIO_STREAM
    if (!s_astat.open || !s_rx_rb || !dst || max_len == 0) {
        return -1;
    }
    size_t got = 0;
    uint8_t *item = (uint8_t *)xRingbufferReceiveUpTo(
        s_rx_rb, &got, pdMS_TO_TICKS(timeout_ms), max_len);
    if (!item || got == 0) {
        return 0;
    }
    memcpy(dst, item, got);
    vRingbufferReturnItem(s_rx_rb, item);
    return (int32_t)got;
#else
    (void)dst;
    (void)max_len;
    (void)timeout_ms;
    return -1;
#endif
}

esp_err_t hal_audio_set_volume(uint8_t volume_pct) {
    if (volume_pct > 100) {
        volume_pct = 100;
    }
    s_astat.volume_pct = volume_pct;
#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO
    if (s_acfg.kind == HAL_AUDIO_I2S_ES8311 && s_codec_ready && hal_i2c_bus_is_ready(s_acfg.i2c_port)) {
        uint8_t dac_vol = (uint8_t)((uint32_t)volume_pct * 0xBFu / 100u);
        (void)hal_i2c_write_reg8(s_acfg.i2c_port, s_acfg.codec_i2c_addr, 0x32, dac_vol);
    }
#endif
    return ESP_OK;
}

esp_err_t hal_audio_close(void) {
#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO && PYLOTOS_ENABLE_AUDIO_STREAM
    s_audio_run = false;
    for (int i = 0; i < 30 && s_audio_task != NULL; ++i) {
        vTaskDelay(pdMS_TO_TICKS(5));
    }
    if (s_tx_chan) {
        (void)i2s_channel_disable(s_tx_chan);
        (void)i2s_del_channel(s_tx_chan);
        s_tx_chan = NULL;
    }
    if (s_rx_chan) {
        (void)i2s_channel_disable(s_rx_chan);
        (void)i2s_del_channel(s_rx_chan);
        s_rx_chan = NULL;
    }
    if (s_tx_rb) {
        vRingbufferDelete(s_tx_rb);
        s_tx_rb = NULL;
    }
    if (s_rx_rb) {
        vRingbufferDelete(s_rx_rb);
        s_rx_rb = NULL;
    }
#endif
    s_astat.open = false;
    s_astat.full_duplex = false;
    return ESP_OK;
}

void hal_audio_get_status(hal_audio_status_t *out) {
    if (out) {
        *out = s_astat;
    }
}

esp_err_t hal_audio_beep(uint16_t freq_hz, uint16_t duration_ms, uint8_t volume_pct) {
    if (s_acfg.kind == HAL_AUDIO_NONE || freq_hz < 80 || duration_ms == 0 || volume_pct == 0) {
        return ESP_OK;
    }
    if (duration_ms > 1500) {
        duration_ms = 1500;
    }
    if (volume_pct > 100) {
        volume_pct = 100;
    }

#if PYLOTOS_HAS_BUZZER
    if (s_acfg.kind == HAL_AUDIO_PWM_BUZZER && s_acfg.buzzer_gpio >= 0) {
        ledc_timer_config_t tcfg = {
            .speed_mode = LEDC_LOW_SPEED_MODE,
            .duty_resolution = LEDC_TIMER_8_BIT,
            .timer_num = LEDC_TIMER_2,
            .freq_hz = freq_hz,
            .clk_cfg = LEDC_AUTO_CLK,
        };
        (void)ledc_timer_config(&tcfg);
        ledc_channel_config_t ccfg = {
            .gpio_num = s_acfg.buzzer_gpio,
            .speed_mode = LEDC_LOW_SPEED_MODE,
            .channel = LEDC_CHANNEL_5,
            .timer_sel = LEDC_TIMER_2,
            .duty = (uint32_t)(volume_pct * 128) / 100,
            .hpoint = 0,
        };
        (void)ledc_channel_config(&ccfg);
        vTaskDelay(pdMS_TO_TICKS(duration_ms));
        (void)ledc_stop(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_5, 0);
        return ESP_OK;
    }
#endif

#if SOC_I2S_SUPPORTED && PYLOTOS_HAS_I2S_AUDIO
    if ((s_acfg.kind == HAL_AUDIO_I2S_ES8311 || s_acfg.kind == HAL_AUDIO_I2S_SIMPLE ||
         s_acfg.kind == HAL_AUDIO_I2S_AW88298) &&
        s_acfg.i2s_bclk_gpio >= 0 && s_acfg.i2s_ws_gpio >= 0 && s_acfg.i2s_dout_gpio >= 0) {
        bool was_open = s_astat.open;
        if (was_open) {
            (void)hal_audio_close();
        }
        i2s_chan_handle_t tx_chan = NULL;
        i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_AUTO, I2S_ROLE_MASTER);
        if (i2s_new_channel(&chan_cfg, &tx_chan, NULL) != ESP_OK) {
            return ESP_FAIL;
        }
        const uint32_t sample_rate = 16000;
        i2s_std_config_t std_cfg = {
            .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(sample_rate),
            .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(
                I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
            .gpio_cfg = {
                .mclk = I2S_GPIO_UNUSED,
                .bclk = (gpio_num_t)s_acfg.i2s_bclk_gpio,
                .ws = (gpio_num_t)s_acfg.i2s_ws_gpio,
                .dout = (gpio_num_t)s_acfg.i2s_dout_gpio,
                .din = I2S_GPIO_UNUSED,
            },
        };
        if (i2s_channel_init_std_mode(tx_chan, &std_cfg) == ESP_OK &&
            i2s_channel_enable(tx_chan) == ESP_OK) {
            int16_t buf[128 * 2];
            size_t written = 0;
            memset(buf, 0, sizeof(buf));
            (void)i2s_channel_write(tx_chan, buf, sizeof(buf), &written, 50);
            ensure_codec_init(false, volume_pct);

            /* Smooth triangle-approximated soft-envelope tone (gentle harmonics, click-free) */
            uint32_t total_frames = (sample_rate * duration_ms) / 1000;
            uint32_t period = sample_rate / (uint32_t)freq_hz;
            if (period < 4) period = 4;
            int32_t amp = (int32_t)16000 * volume_pct / 100;
            uint32_t frame = 0;
            while (frame < total_frames) {
                uint32_t n = total_frames - frame;
                if (n > 128) n = 128;
                for (uint32_t i = 0; i < n; ++i) {
                    uint32_t f = frame + i;
                    uint32_t ph = f % period;
                    int32_t tri = (ph < period / 2u)
                                      ? (-amp + (int32_t)((4LL * amp * ph) / period))
                                      : (amp - (int32_t)((4LL * amp * (ph - period / 2u)) / period));
                    if (f < 48) {
                        tri = (tri * (int32_t)f) / 48;
                    } else if ((total_frames - f) < 64) {
                        tri = (tri * (int32_t)(total_frames - f)) / 64;
                    }
                    buf[i * 2] = (int16_t)tri;
                    buf[i * 2 + 1] = (int16_t)tri;
                }
                (void)i2s_channel_write(tx_chan, buf, n * 4, &written, 50);
                frame += n;
            }
            memset(buf, 0, sizeof(buf));
            (void)i2s_channel_write(tx_chan, buf, sizeof(buf), &written, 50);
            (void)i2s_channel_disable(tx_chan);
        }
        (void)i2s_del_channel(tx_chan);
        return ESP_OK;
    }
#endif

    return ESP_ERR_NOT_SUPPORTED;
}
