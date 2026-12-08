/**
 * @file hal_panel_cfg.h
 * @brief Unified SPI MIPI-DCS display configuration and boot splash API for PylotOS.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"
#include "hal_display.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Supported SPI display controller families across the PylotOS board matrix. */
typedef enum {
    HAL_PANEL_NONE = 0,
    HAL_PANEL_ST7789V2,    /**< Cardputer ADV / Cardputer / Feather TFT / T-Embed / T-Deck / Waveshare */
    HAL_PANEL_ILI9342C,    /**< M5Stack Core2, CoreS3, Core Basic, Fire (320x240) */
    HAL_PANEL_ILI9341,     /**< Sunton CYD ESP32-2432S028 & standard 2.4"/2.8" SPI TFTs (320x240) */
    HAL_PANEL_GC9107,      /**< M5Stack AtomS3 & AtomS3R (128x128) */
    HAL_PANEL_GC9A01,      /**< M5Stack Dial circular TFT (240x240) */
    HAL_PANEL_SSD1306_I2C, /**< Monochrome I2C OLED (`128x64` Heltec V3, `72x40` ESP32-C3 OLED) */
    HAL_PANEL_SH1106_I2C,  /**< Monochrome 1.3" I2C OLED (`128x64` with 2 px column offset) */
    HAL_PANEL_SH1107_I2C,  /**< Monochrome M5 OLED Unit / Seeed Grove OLED (`128x64` / `128x128`) */
} hal_panel_kind_t;

/** Declarative SPI or I2C panel configuration passed by `boards/<board>/board_init.c`. */
typedef struct {
    hal_panel_kind_t kind;
    int spi_host;          /**< `1` (`SPI2_HOST`) or `2` (`SPI3_HOST`) for SPI panels */
    int sclk_gpio;
    int mosi_gpio;
    int miso_gpio;         /**< `-1` if write-only */
    int cs_gpio;
    int dc_gpio;
    int rst_gpio;          /**< `-1` if reset is driven by PMIC / IO expander */
    uint32_t pclk_hz;      /**< Pixel SPI clock in Hz (typically `40000000`) */
    uint16_t width;        /**< Logical width in default orientation */
    uint16_t height;       /**< Logical height in default orientation */
    uint16_t col_offset;   /**< Panel GRAM X offset (`28` for 0.42" 72x40 SSD1306) */
    uint16_t row_offset;   /**< Panel GRAM Y offset in default orientation */
    uint8_t madctl;        /**< Initial MIPI-DCS `0x36` MADCTL value */
    bool invert_colors;    /**< True to issue `0x21` (`INVON`) for IPS panels */
    int i2c_port;          /**< Shared I2C port (`0` or `1`) when `kind == HAL_PANEL_SSD1306_I2C` */
    uint8_t i2c_addr;      /**< 7-bit I2C address (`0x3C` default for SSD1306) */
} hal_panel_cfg_t;

#ifndef PYLOTOS_HAS_DISPLAY
#define PYLOTOS_HAS_DISPLAY 1
#endif

/**
 * @brief Callback sink receiving ASCII-framed RLE-565 USB display stream packets (`@@PYFB:...`).
 */
typedef void (*hal_panel_stream_tx_fn_t)(const char *data, size_t len);

#if PYLOTOS_HAS_DISPLAY

/**
 * @brief Initialize the SPI bus + MIPI-DCS panel and return its @ref hal_display_ops_t vtable.
 */
const hal_display_ops_t *hal_panel_bind(const hal_panel_cfg_t *cfg);
void hal_panel_unbind(void);

/**
 * @brief Render a rectangular little-endian RGB565 buffer (such as MicroPython `framebuf.RGB565`)
 *        directly to the active display using DMA byte-swapping.
 */
esp_err_t hal_panel_blit_rgb565_le(int x, int y, int w, int h, const uint16_t *pixels_le);

/**
 * @brief Register or clear the live USB display stream sink (`NULL` disables streaming).
 */
void hal_panel_set_stream_sink(hal_panel_stream_tx_fn_t tx_fn);

/** Return true if live USB display streaming is currently enabled. */
bool hal_panel_stream_enabled(void);

/**
 * @brief Encode and transmit a little-endian RGB565 rectangle as a `@@PYFB:R,...` RLE-565 packet.
 */
void hal_panel_stream_emit_rect_to(hal_panel_stream_tx_fn_t tx_fn, int x, int y, int w, int h,
                                   const uint16_t *pixels_le);

/**
 * @brief Transmit a `@@PYFB:S,<w>,<h>` snapshot-complete marker.
 */
void hal_panel_stream_emit_snap_to(hal_panel_stream_tx_fn_t tx_fn);

/**
 * @brief Render the instant C-level PylotOS 2B-2 Winged Microchip Aviator boot splash.
 *
 * Called at the end of `hal_board_init()` so every display-equipped board lights up
 * within `< 100 ms` of power-on while MicroPython & LittleFS finish booting.
 *
 * @param disp Active display vtable (safe no-op if NULL).
 * @param board_label Short human-readable board label (e.g., `"CARDPUTER ADV"`).
 * @param version_str Firmware version string (e.g., `"0.1.0"`).
 */
void hal_boot_splash_render(const hal_display_ops_t *disp, const char *board_label,
                            const char *version_str);

/**
 * @brief Update only the live Self-Test status & progress strip while keeping the
 *        large 2B-2 Winged Microchip Aviator logo continuously visible on screen.
 *
 * @param disp Active display vtable (safe no-op if NULL).
 * @param step_label Short current POST stage label (e.g., `"I2C0 BUS"`).
 * @param detail_label Result detail (e.g., `"3 DEV (0X18,0X34)"`).
 * @param pct Completion percentage (`0..100`).
 * @param ok True for healthy cyan/green highlight, false for amber warning highlight.
 */
void hal_boot_splash_progress(const hal_display_ops_t *disp, const char *step_label,
                              const char *detail_label, uint8_t pct, bool ok);

#else /* !PYLOTOS_HAS_DISPLAY */

static inline const hal_display_ops_t *hal_panel_bind(const hal_panel_cfg_t *cfg) {
    (void)cfg;
    return NULL;
}
static inline void hal_panel_unbind(void) {}

static inline esp_err_t hal_panel_blit_rgb565_le(int x, int y, int w, int h,
                                                 const uint16_t *pixels_le) {
    (void)x;
    (void)y;
    (void)w;
    (void)h;
    (void)pixels_le;
    return ESP_ERR_NOT_SUPPORTED;
}

static inline void hal_panel_set_stream_sink(hal_panel_stream_tx_fn_t tx_fn) {
    (void)tx_fn;
}

static inline bool hal_panel_stream_enabled(void) {
    return false;
}

static inline void hal_panel_stream_emit_rect_to(hal_panel_stream_tx_fn_t tx_fn, int x, int y,
                                                 int w, int h, const uint16_t *pixels_le) {
    (void)tx_fn;
    (void)x;
    (void)y;
    (void)w;
    (void)h;
    (void)pixels_le;
}

static inline void hal_panel_stream_emit_snap_to(hal_panel_stream_tx_fn_t tx_fn) {
    (void)tx_fn;
}

static inline void hal_boot_splash_render(const hal_display_ops_t *disp, const char *board_label,
                                          const char *version_str) {
    (void)disp;
    (void)board_label;
    (void)version_str;
}

static inline void hal_boot_splash_progress(const hal_display_ops_t *disp, const char *step_label,
                                            const char *detail_label, uint8_t pct, bool ok) {
    (void)disp;
    (void)step_label;
    (void)detail_label;
    (void)pct;
    (void)ok;
}

#endif /* PYLOTOS_HAS_DISPLAY */

#ifdef __cplusplus
}
#endif
