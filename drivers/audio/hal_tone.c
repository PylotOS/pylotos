/**
 * @file hal_tone.c
 * @brief Lightweight system beep / diagnostic tone generator (`ES8311` I2S, raw I2S, PWM buzzer).
 */

#include "hal_audio.h"

#include <string.h>
#include "driver/ledc.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_bus.h"
#include "soc/soc_caps.h"

#if SOC_I2S_SUPPORTED
#include "driver/i2s_std.h"
#endif

static hal_audio_cfg_t s_acfg;

#if SOC_I2S_SUPPORTED
static bool s_es8311_ready = false;

/** Minimal ES8311 (`0x18`) I2S slave DAC bring-up for M5Stack Cardputer ADV speaker/jack. */
static void ensure_es8311_init(void) {
    if (s_es8311_ready || !hal_i2c_bus_is_ready(s_acfg.i2c_port)) {
        return;
    }
    int p = s_acfg.i2c_port;
    uint8_t a = s_acfg.codec_i2c_addr;
    if (hal_i2c_probe(p, a) != ESP_OK) {
        return;
    }
    /* Match M5Unified _speaker_enabled_cb_cardputer_adv sequence (MCLK derived from BCLK) */
    (void)hal_i2c_write_reg8(p, a, 0x00, 0x1F);
    vTaskDelay(pdMS_TO_TICKS(5));
    (void)hal_i2c_write_reg8(p, a, 0x00, 0x80); /* CSM power on */
    (void)hal_i2c_write_reg8(p, a, 0x01, 0xB5); /* MCLK = BCLK, enable DAC clocks */
    (void)hal_i2c_write_reg8(p, a, 0x02, 0x18); /* MULT_PRE = 3 (32fs BCLK multiplier) */
    (void)hal_i2c_write_reg8(p, a, 0x09, 0x0C); /* 16-bit Philips I2S */
    (void)hal_i2c_write_reg8(p, a, 0x0D, 0x01); /* Analog power up */
    (void)hal_i2c_write_reg8(p, a, 0x12, 0x00); /* Enable DAC */
    (void)hal_i2c_write_reg8(p, a, 0x13, 0x10); /* Enable HP/SPK drive */
    (void)hal_i2c_write_reg8(p, a, 0x32, 0xBF); /* DAC digital volume 0 dB */
    (void)hal_i2c_write_reg8(p, a, 0x37, 0x08); /* Bypass DAC equalizer */
    s_es8311_ready = true;
}
#endif

esp_err_t hal_audio_init(const hal_audio_cfg_t *cfg) {
    if (cfg == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    s_acfg = *cfg;
#if SOC_I2S_SUPPORTED
    s_es8311_ready = false;
#endif
    return ESP_OK;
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

#if SOC_I2S_SUPPORTED
    if ((s_acfg.kind == HAL_AUDIO_I2S_ES8311 || s_acfg.kind == HAL_AUDIO_I2S_SIMPLE) &&
        s_acfg.i2s_bclk_gpio >= 0 && s_acfg.i2s_ws_gpio >= 0 && s_acfg.i2s_dout_gpio >= 0) {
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

            /* Clock out 128 silent frames (~8 ms) so BCLK is active before arming ES8311 */
            memset(buf, 0, sizeof(buf));
            (void)i2s_channel_write(tx_chan, buf, sizeof(buf), &written, 50);
            if (s_acfg.kind == HAL_AUDIO_I2S_ES8311) {
                ensure_es8311_init();
            }

            uint32_t total_frames = (sample_rate * duration_ms) / 1000;
            uint32_t half_period = sample_rate / (uint32_t)(freq_hz * 2);
            if (half_period == 0) {
                half_period = 1;
            }
            int16_t amp = (int16_t)((int32_t)16000 * volume_pct / 100);
            uint32_t frame = 0;
            while (frame < total_frames) {
                uint32_t n = total_frames - frame;
                if (n > 128) {
                    n = 128;
                }
                for (uint32_t i = 0; i < n; ++i) {
                    int16_t s = (((frame + i) / half_period) & 1u) ? amp : (int16_t)-amp;
                    /* Soft fade-out on final 64 samples to prevent speaker click */
                    if ((total_frames - (frame + i)) < 64) {
                        s = (int16_t)((s * (int32_t)(total_frames - (frame + i))) / 64);
                    }
                    buf[i * 2] = s;
                    buf[i * 2 + 1] = s;
                }
                (void)i2s_channel_write(tx_chan, buf, n * 4, &written, 50);
                frame += n;
            }

            /* Flush 256 silent frames (~16 ms) so DMA finishes draining the tone */
            memset(buf, 0, sizeof(buf));
            (void)i2s_channel_write(tx_chan, buf, sizeof(buf), &written, 50);
            (void)i2s_channel_write(tx_chan, buf, sizeof(buf), &written, 50);
            (void)i2s_channel_disable(tx_chan);
        }
        (void)i2s_del_channel(tx_chan);
        return ESP_OK;
    }
#endif

    return ESP_ERR_NOT_SUPPORTED;
}
