/**
 * @file hal_display.h
 * @brief Unified display driver vtable interface backed by ESP-IDF `esp_lcd`.
 *
 * Display chip drivers (such as ILI9342C, ST7789V2, GC9107) implement this contract
 * so Python code and frozen UI utilities (`recovery_ui.py`) can render identically
 * across every screen size and controller in the PylotOS board matrix.
 *
 * Color format across PylotOS is 16-bit **RGB565** (5 bits red, 6 bits green, 5 bits blue).
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Virtual function table (vtable) implemented by display panel drivers.
 */
typedef struct {
    /** Controller name (e.g., "ILI9342C", "ST7789V2", "GC9107"). */
    const char *name;
    /** Active horizontal resolution in pixels. */
    uint16_t width;
    /** Active vertical resolution in pixels. */
    uint16_t height;

    /**
     * @brief Initialize the panel controller and allocate framebuffer / DMA stripe memory.
     * @return ESP_OK on success, or an ESP-IDF error code.
     */
    esp_err_t (*init)(void);

    /**
     * @brief Fill the entire framebuffer with a solid RGB565 color.
     * @param rgb565 16-bit RGB565 color value.
     * @return ESP_OK on success.
     */
    esp_err_t (*fill)(uint16_t rgb565);

    /**
     * @brief Blit a rectangular RGB565 pixel buffer to `[x1, x2) x [y1, y2)`.
     * @param x1 Left coordinate (inclusive).
     * @param y1 Top coordinate (inclusive).
     * @param x2 Right coordinate (exclusive).
     * @param y2 Bottom coordinate (exclusive).
     * @param pixels Pointer to `(x2 - x1) * (y2 - y1)` RGB565 pixels.
     * @return ESP_OK on success, or ESP_ERR_INVALID_ARG if bounds are out of range.
     */
    esp_err_t (*draw_bitmap)(int x1, int y1, int x2, int y2, const uint16_t *pixels);

    /**
     * @brief Push dirty framebuffer contents to the physical panel over SPI DMA.
     *
     * On boards sharing the SPI bus between LCD and microSD (e.g., M5Stack Core2),
     * the driver must acquire the shared SPI bus mutex before transferring data.
     *
     * @return ESP_OK on success.
     */
    esp_err_t (*flush)(void);

    /**
     * @brief Enter or exit low-power panel sleep mode.
     * @param enable True to sleep panel, false to wake panel.
     * @return ESP_OK on success.
     */
    esp_err_t (*sleep)(bool enable);
} hal_display_ops_t;

#ifdef __cplusplus
}
#endif
