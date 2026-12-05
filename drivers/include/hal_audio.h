/**
 * @file hal_audio.h
 * @brief Core 0 DMA full-duplex I2S audio subsystem and tone/beep interface.
 *
 * Supports:
 * - Full-duplex I2S TX/RX with DMA ringbuffers pinned to Core 0 (dual-core SoCs)
 *   for `ES8311` + MEMS mic (Cardputer ADV), `NS4168` + PDM mic (Cardputer / Core2),
 *   and `AW88298` + `ES7210` (CoreS3).
 * - Lightweight `hal_audio_beep()` backwards compatibility across I2S codecs and PWM buzzers.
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

typedef enum {
    HAL_AUDIO_NONE = 0,
    HAL_AUDIO_I2S_ES8311,  /**< Cardputer ADV: ES8311 (`0x18`) + I2S TX/RX MEMS mic */
    HAL_AUDIO_I2S_SIMPLE,  /**< Cardputer / Core2: NS4168 direct I2S TX (+ optional PDM mic) */
    HAL_AUDIO_PWM_BUZZER,  /**< StickC Plus2 / Dial / Core Basic / Fire passive buzzer/DAC */
    HAL_AUDIO_I2S_AW88298, /**< CoreS3: AW88298 speaker amp (`0x36`) + ES7210 mic (`0x40`) */
} hal_audio_kind_t;

typedef struct {
    hal_audio_kind_t kind;
    int i2c_port;
    uint8_t codec_i2c_addr; /**< `0x18` for ES8311, `0x36` for AW88298 */
    int i2s_bclk_gpio;
    int i2s_ws_gpio;
    int i2s_dout_gpio;
    int buzzer_gpio;
    /* Optional full-duplex RX / microphone wiring (must be explicitly `-1` when absent) */
    int i2s_din_gpio;       /**< I2S SDIN / PDM data GPIO (`-1` if RX absent; `>= 0` valid) */
    int i2s_mclk_gpio;      /**< Optional MCLK GPIO (`-1` if derived from BCLK; `>= 0` valid) */
    uint8_t mic_i2c_addr;   /**< Optional secondary mic ADC (e.g. `0x40` ES7210 on CoreS3) */
    bool rx_is_pdm;         /**< True when RX uses PDM microphone (SPM1423 on Cardputer/Core2) */
} hal_audio_cfg_t;

typedef struct {
    hal_audio_kind_t kind;
    bool open;
    bool full_duplex;
    uint32_t sample_rate_hz;
    uint8_t channels;
    uint8_t bits_per_sample;
    uint8_t volume_pct;
    uint32_t tx_bytes;
    uint32_t rx_bytes;
    uint32_t tx_underruns;
    uint32_t rx_overruns;
} hal_audio_status_t;

#ifndef PYLOTOS_HAS_I2S_AUDIO
#define PYLOTOS_HAS_I2S_AUDIO 1
#endif
#ifndef PYLOTOS_HAS_BUZZER
#define PYLOTOS_HAS_BUZZER 1
#endif

#if PYLOTOS_HAS_I2S_AUDIO || PYLOTOS_HAS_BUZZER

/** @brief Record the board's audio wiring (lazy hardware init on first open/beep). */
esp_err_t hal_audio_init(const hal_audio_cfg_t *cfg);

/** @brief Emit a short smooth-envelope tone at `freq_hz` for `duration_ms` (`volume_pct` 0..100). */
esp_err_t hal_audio_beep(uint16_t freq_hz, uint16_t duration_ms, uint8_t volume_pct);

/** @brief Open Core 0 DMA I2S TX (and optional full-duplex RX) stream at `sample_rate_hz`. */
esp_err_t hal_audio_open(uint32_t sample_rate_hz, uint8_t channels, bool enable_rx, uint8_t volume_pct);

/** @brief Write 16-bit PCM samples into the Core 0 TX DMA ringbuffer (non-blocking / bounded wait). */
int32_t hal_audio_write(const uint8_t *pcm, size_t len, uint32_t timeout_ms);

/** @brief Read 16-bit PCM samples from the Core 0 RX DMA ringbuffer directly into `dst`. */
int32_t hal_audio_read_into(uint8_t *dst, size_t max_len, uint32_t timeout_ms);

/** @brief Adjust active output volume (`0..100`). */
esp_err_t hal_audio_set_volume(uint8_t volume_pct);

/** @brief Stop and release the Core 0 DMA audio task and I2S channels. */
esp_err_t hal_audio_close(void);

/** @brief Query audio driver capabilities and streaming telemetry counters. */
void hal_audio_get_status(hal_audio_status_t *out);

#else /* !PYLOTOS_HAS_I2S_AUDIO && !PYLOTOS_HAS_BUZZER */

static inline esp_err_t hal_audio_init(const hal_audio_cfg_t *cfg) {
    (void)cfg;
    return ESP_OK;
}

static inline esp_err_t hal_audio_beep(uint16_t freq_hz, uint16_t duration_ms, uint8_t volume_pct) {
    (void)freq_hz;
    (void)duration_ms;
    (void)volume_pct;
    return ESP_OK;
}

static inline esp_err_t hal_audio_open(uint32_t sample_rate_hz, uint8_t channels, bool enable_rx,
                                       uint8_t volume_pct) {
    (void)sample_rate_hz;
    (void)channels;
    (void)enable_rx;
    (void)volume_pct;
    return ESP_ERR_NOT_SUPPORTED;
}

static inline int32_t hal_audio_write(const uint8_t *pcm, size_t len, uint32_t timeout_ms) {
    (void)pcm;
    (void)len;
    (void)timeout_ms;
    return -1;
}

static inline int32_t hal_audio_read_into(uint8_t *dst, size_t max_len, uint32_t timeout_ms) {
    (void)dst;
    (void)max_len;
    (void)timeout_ms;
    return -1;
}

static inline esp_err_t hal_audio_set_volume(uint8_t volume_pct) {
    (void)volume_pct;
    return ESP_OK;
}

static inline esp_err_t hal_audio_close(void) {
    return ESP_OK;
}

static inline void hal_audio_get_status(hal_audio_status_t *out) {
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
    }
}

#endif /* PYLOTOS_HAS_I2S_AUDIO || PYLOTOS_HAS_BUZZER */

#ifdef __cplusplus
}
#endif
