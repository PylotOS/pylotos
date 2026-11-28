/**
 * @file hal_audio.h
 * @brief Lightweight tone / system beep interface across I2S codecs and PWM buzzers.
 */

#pragma once

#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    HAL_AUDIO_NONE = 0,
    HAL_AUDIO_I2S_ES8311, /**< Cardputer ADV: ES8311 (`0x18`) + I2S TX */
    HAL_AUDIO_I2S_SIMPLE, /**< Cardputer / Core2: NS4168 direct I2S TX */
    HAL_AUDIO_PWM_BUZZER, /**< StickC Plus2 / Dial / Core Basic / Fire passive buzzer/DAC */
} hal_audio_kind_t;

typedef struct {
    hal_audio_kind_t kind;
    int i2c_port;
    uint8_t codec_i2c_addr; /**< `0x18` for ES8311 */
    int i2s_bclk_gpio;
    int i2s_ws_gpio;
    int i2s_dout_gpio;
    int buzzer_gpio;
} hal_audio_cfg_t;

/**
 * @brief Record the board's audio wiring (lazy hardware init on first tone).
 */
esp_err_t hal_audio_init(const hal_audio_cfg_t *cfg);

/**
 * @brief Emit a short tone at `freq_hz` for `duration_ms` at `volume_pct` (`0..100`).
 */
esp_err_t hal_audio_beep(uint16_t freq_hz, uint16_t duration_ms, uint8_t volume_pct);

#ifdef __cplusplus
}
#endif
