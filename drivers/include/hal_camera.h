/**
 * @file hal_camera.h
 * @brief Board-agnostic C11 camera sensor HAL interface for PylotOS (`camera` module slot).
 *
 * Defines the strict C vtable (`hal_camera_ops_t`) and frame buffer ownership contract
 * for DVP/CSI camera sensors (e.g., OV2640, OV3660, GC0308) on ESP32 / ESP32-S3.
 * Actual sensor driver implementations live under `drivers/camera/` and are compiled
 * only when `PYLOTOS_MOD_CAMERA=1` (`--modules +camera` / `--profile vision_camera`).
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef PYLOTOS_MOD_CAMERA
#define PYLOTOS_MOD_CAMERA 0
#endif

/**
 * @brief Supported camera output pixel formats.
 */
typedef enum {
    HAL_CAM_PIXFMT_RGB565 = 0,    /**< Little/Big-endian 16-bit RGB565 matching LCD DMA */
    HAL_CAM_PIXFMT_GRAYSCALE = 1, /**< 8-bit luminance */
    HAL_CAM_PIXFMT_JPEG = 2,      /**< Hardware JPEG compressed frame */
    HAL_CAM_PIXFMT_YUV422 = 3,    /**< Packed 4:2:2 YUV */
} hal_camera_pixformat_t;

/**
 * @brief Standard sensor frame dimensions.
 */
typedef enum {
    HAL_CAM_SIZE_QQVGA = 0,  /**< 160x120 */
    HAL_CAM_SIZE_QVGA = 1,   /**< 320x240 */
    HAL_CAM_SIZE_VGA = 2,    /**< 640x480 */
    HAL_CAM_SIZE_SVGA = 3,   /**< 800x600 */
    HAL_CAM_SIZE_UXGA = 4,   /**< 1600x1200 */
} hal_camera_framesize_t;

/**
 * @brief Board-level camera initialization parameters.
 */
typedef struct {
    hal_camera_pixformat_t pixel_format;
    hal_camera_framesize_t frame_size;
    uint8_t jpeg_quality; /**< 0 (best) .. 63 (smallest) when pixel_format == JPEG */
    uint8_t fb_count;     /**< Frame buffers (1 for DRAM, 2+ recommended in PSRAM) */
    uint32_t xclk_hz;     /**< Sensor XCLK frequency in Hz (typically 20000000) */
} hal_camera_cfg_t;

/**
 * @brief Zero-copy captured frame descriptor returned by `hal_camera_ops_t::capture`.
 */
typedef struct {
    uint8_t *buf;
    size_t len;
    uint16_t width;
    uint16_t height;
    hal_camera_pixformat_t format;
    uint64_t timestamp_us;
    void *driver_handle; /**< Opaque driver handle passed back to `release()` */
} hal_camera_frame_t;

/**
 * @brief Pure-C vtable implemented by board/chip camera drivers.
 */
typedef struct {
    const char *name;
    int (*init)(const hal_camera_cfg_t *cfg);
    int (*deinit)(void);
    int (*capture)(hal_camera_frame_t *out_frame, uint32_t timeout_ms);
    void (*release)(hal_camera_frame_t *frame);
    int (*set_param)(const char *param, int32_t value);
} hal_camera_ops_t;

/**
 * @brief Return true when the firmware was compiled with the `camera` module enabled.
 */
static inline bool hal_camera_is_compiled(void) {
    return PYLOTOS_MOD_CAMERA != 0;
}

#ifdef __cplusplus
}
#endif
