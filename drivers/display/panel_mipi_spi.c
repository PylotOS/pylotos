/**
 * @file panel_mipi_spi.c
 * @brief Self-contained SPI MIPI-DCS & I2C OLED display driver (`ST7789V2`, `ILI9342C`,
 *        `ILI9341`, `GC9107`, `GC9A01`, `SSD1306`).
 *
 * Built directly on ESP-IDF's core `esp_lcd_new_panel_io_spi` transport so all boards
 * build hermetically without external Component Registry downloads. Includes an internal
 * DMA-capable RGB565 byte-swap bounce buffer so MicroPython's native little-endian
 * `framebuf.RGB565` buffers stream cleanly even when allocated in PSRAM.
 */

#include "hal_panel_cfg.h"

#ifndef PYLOTOS_MOD_DISPLAY_UI
#define PYLOTOS_MOD_DISPLAY_UI 1
#endif

#if PYLOTOS_MOD_DISPLAY_UI

#ifndef PYLOTOS_HAS_OLED
#define PYLOTOS_HAS_OLED 1
#endif
#ifndef PYLOTOS_HAS_SPI_LCD
#define PYLOTOS_HAS_SPI_LCD 1
#endif
#ifndef PYLOTOS_PANEL_ST7789V2
#define PYLOTOS_PANEL_ST7789V2 1
#endif
#ifndef PYLOTOS_PANEL_ILI9342C
#define PYLOTOS_PANEL_ILI9342C 1
#endif
#ifndef PYLOTOS_PANEL_ILI9341
#define PYLOTOS_PANEL_ILI9341 1
#endif
#ifndef PYLOTOS_PANEL_GC9107
#define PYLOTOS_PANEL_GC9107 1
#endif
#ifndef PYLOTOS_PANEL_GC9A01
#define PYLOTOS_PANEL_GC9A01 1
#endif
#include <stdio.h>
#include <string.h>
#include "driver/gpio.h"
#include "esp_attr.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hal_bus.h"
#if PYLOTOS_HAS_SPI_LCD
#include "driver/spi_master.h"
#include "esp_lcd_panel_io.h"
#include "freertos/semphr.h"
#endif

#if PYLOTOS_HAS_OLED || PYLOTOS_HAS_SPI_LCD
static const char *TAG = "pylotos_lcd";
#endif

static hal_panel_cfg_t s_panel_cfg;
static bool s_ready = false;
static hal_panel_stream_tx_fn_t s_stream_tx = NULL;

#if PYLOTOS_HAS_OLED
/* Dynamically allocated 1-bit page framebuffer for I2C monochrome SSD1306 OLEDs */
#define OLED_MAX_W     128
#define OLED_MAX_PAGES 16
static uint8_t *s_oled_fb = NULL;
static size_t s_oled_fb_bytes = 0;

static bool rgb565_is_lit(uint16_t px) {
    unsigned r5 = (px >> 11) & 0x1Fu;
    unsigned g6 = (px >> 5) & 0x3Fu;
    unsigned b5 = px & 0x1Fu;
    unsigned r8 = (r5 << 3) | (r5 >> 2);
    unsigned g8 = (g6 << 2) | (g6 >> 4);
    unsigned b8 = (b5 << 3) | (b5 >> 2);
    return ((77u * r8 + 150u * g8 + 29u * b8) >> 8) > 80u;
}

static inline bool _is_oled_kind(hal_panel_kind_t k) {
    return k == HAL_PANEL_SSD1306_I2C || k == HAL_PANEL_SH1106_I2C || k == HAL_PANEL_SH1107_I2C;
}

static esp_err_t ssd1306_send_cmds(const uint8_t *cmds, size_t len) {
    uint8_t buf[32];
    if (len + 1 > sizeof(buf)) {
        return ESP_ERR_INVALID_SIZE;
    }
    buf[0] = 0x00; /* Co=0, D/C#=0 (command stream) */
    memcpy(&buf[1], cmds, len);
    uint8_t addr = (s_panel_cfg.i2c_addr != 0) ? s_panel_cfg.i2c_addr : 0x3Cu;
    return hal_i2c_writeto(s_panel_cfg.i2c_port, addr, buf, len + 1);
}

static esp_err_t ssd1306_flush_pages(int p_start, int p_end) {
    if (s_oled_fb == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    uint8_t addr = (s_panel_cfg.i2c_addr != 0) ? s_panel_cfg.i2c_addr : 0x3Cu;
    int w = (s_panel_cfg.width <= OLED_MAX_W) ? (int)s_panel_cfg.width : OLED_MAX_W;
    int max_pages = (int)((s_panel_cfg.height + 7u) / 8u);
    int col = (int)s_panel_cfg.col_offset;
    uint8_t row_buf[OLED_MAX_W + 1];
    row_buf[0] = 0x40; /* Co=0, D/C#=1 (GDDRAM data stream) */
    esp_err_t err = ESP_OK;
    for (int p = p_start; p <= p_end && p < max_pages; ++p) {
        uint8_t pos_cmd[3] = {
            (uint8_t)(0xB0u | (uint8_t)p),
            (uint8_t)(col & 0x0Fu),
            (uint8_t)(0x10u | ((col >> 4) & 0x0Fu)),
        };
        err = ssd1306_send_cmds(pos_cmd, sizeof(pos_cmd));
        if (err != ESP_OK) {
            break;
        }
        memcpy(&row_buf[1], &s_oled_fb[(size_t)p * (size_t)w], (size_t)w);
        err = hal_i2c_writeto(s_panel_cfg.i2c_port, addr, row_buf, (size_t)w + 1u);
        if (err != ESP_OK) {
            break;
        }
    }
    return err;
}

static esp_err_t ssd1306_init(void) {
    if (s_panel_cfg.width == 0 || s_panel_cfg.height == 0 ||
        s_panel_cfg.width > OLED_MAX_W || s_panel_cfg.height > (OLED_MAX_PAGES * 8)) {
        return ESP_ERR_INVALID_ARG;
    }
    if (!hal_i2c_bus_is_ready(s_panel_cfg.i2c_port)) {
        return ESP_ERR_INVALID_STATE;
    }
    if (s_panel_cfg.rst_gpio >= 0) {
        gpio_reset_pin((gpio_num_t)s_panel_cfg.rst_gpio);
        gpio_set_direction((gpio_num_t)s_panel_cfg.rst_gpio, GPIO_MODE_OUTPUT);
        gpio_set_level((gpio_num_t)s_panel_cfg.rst_gpio, 0);
        vTaskDelay(pdMS_TO_TICKS(15));
        gpio_set_level((gpio_num_t)s_panel_cfg.rst_gpio, 1);
        vTaskDelay(pdMS_TO_TICKS(20));
    }
    uint8_t mux = (uint8_t)(s_panel_cfg.height - 1u);
    uint8_t com_pins = (s_panel_cfg.height <= 32) ? 0x02u : 0x12u;
    const uint8_t init_seq[] = {
        0xAE,             /* Display OFF */
        0xD5, 0x80,       /* Clock divide / osc freq */
        0xA8, mux,        /* Multiplex ratio (height - 1) */
        0xD3, 0x00,       /* Display offset = 0 */
        0x40,             /* Start line = 0 */
        0x8D, 0x14,       /* Enable internal charge pump */
        0x20, 0x02,       /* Page addressing mode */
        0xA1,             /* Segment remap */
        0xC8,             /* COM output scan direction remapped */
        0xDA, com_pins,   /* COM pins hardware config */
        0x81, 0xCF,       /* High contrast */
        0xD9, 0xF1,       /* Pre-charge period */
        0xDB, 0x30,       /* VCOMH deselect level */
        0xAD, 0x30,       /* Internal IREF (required on 0.42" 72x40 panels) */
        0xA4,             /* Resume to RAM display */
        0xA6,             /* Normal (non-inverted) display */
        0xAF,             /* Display ON */
    };
    esp_err_t err = ssd1306_send_cmds(init_seq, sizeof(init_seq));
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "SSD1306 I2C init failed on port %d addr 0x%02X: %d",
                 s_panel_cfg.i2c_port, s_panel_cfg.i2c_addr ? s_panel_cfg.i2c_addr : 0x3C, (int)err);
        return err;
    }
    int pages = (int)((s_panel_cfg.height + 7u) / 8u);
    size_t need = (size_t)pages * (size_t)s_panel_cfg.width;
    if (s_oled_fb == NULL || s_oled_fb_bytes != need) {
        if (s_oled_fb != NULL) {
            heap_caps_free(s_oled_fb);
        }
        s_oled_fb = (uint8_t *)heap_caps_calloc(need, 1, MALLOC_CAP_8BIT);
        if (s_oled_fb == NULL) {
            s_oled_fb_bytes = 0;
            return ESP_ERR_NO_MEM;
        }
        s_oled_fb_bytes = need;
    } else {
        memset(s_oled_fb, 0, need);
    }
    s_ready = true;
    (void)ssd1306_flush_pages(0, pages - 1);
    ESP_LOGW(TAG, "SSD1306 I2C OLED ready (%ux%u, col_off=%u)",
             s_panel_cfg.width, s_panel_cfg.height, s_panel_cfg.col_offset);
    return ESP_OK;
}
#endif /* PYLOTOS_HAS_OLED */

/* --- Zero-Heap RLE-565 + Base64 USB Display Mirror Encoder --- */

static const char s_b64_lut[64] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

typedef struct {
    hal_panel_stream_tx_fn_t tx;
    uint8_t carry[3];
    uint8_t carry_len;
    char out[256];
    size_t out_len;
} b64_stream_t;

static void b64_flush(b64_stream_t *s) {
    if (s->out_len > 0 && s->tx != NULL) {
        s->tx(s->out, s->out_len);
        s->out_len = 0;
    }
}

static void b64_put_byte(b64_stream_t *s, uint8_t b) {
    s->carry[s->carry_len++] = b;
    if (s->carry_len == 3) {
        if (s->out_len + 4 > sizeof(s->out)) {
            b64_flush(s);
        }
        uint8_t b0 = s->carry[0];
        uint8_t b1 = s->carry[1];
        uint8_t b2 = s->carry[2];
        s->out[s->out_len++] = s_b64_lut[(b0 >> 2) & 0x3Fu];
        s->out[s->out_len++] = s_b64_lut[((b0 & 0x03u) << 4) | ((b1 >> 4) & 0x0Fu)];
        s->out[s->out_len++] = s_b64_lut[((b1 & 0x0Fu) << 2) | ((b2 >> 6) & 0x03u)];
        s->out[s->out_len++] = s_b64_lut[b2 & 0x3Fu];
        s->carry_len = 0;
    }
}

static void b64_finish_line(b64_stream_t *s) {
    if (s->carry_len > 0) {
        if (s->out_len + 4 > sizeof(s->out)) {
            b64_flush(s);
        }
        uint8_t b0 = s->carry[0];
        uint8_t b1 = (s->carry_len == 2) ? s->carry[1] : 0u;
        s->out[s->out_len++] = s_b64_lut[(b0 >> 2) & 0x3Fu];
        s->out[s->out_len++] = s_b64_lut[((b0 & 0x03u) << 4) | ((b1 >> 4) & 0x0Fu)];
        s->out[s->out_len++] = (s->carry_len == 2) ? s_b64_lut[(b1 & 0x0Fu) << 2] : '=';
        s->out[s->out_len++] = '=';
        s->carry_len = 0;
    }
    if (s->out_len + 2 > sizeof(s->out)) {
        b64_flush(s);
    }
    s->out[s->out_len++] = '\r';
    s->out[s->out_len++] = '\n';
    b64_flush(s);
}

void hal_panel_set_stream_sink(hal_panel_stream_tx_fn_t tx_fn) {
    s_stream_tx = tx_fn;
}

bool hal_panel_stream_enabled(void) {
    return s_stream_tx != NULL;
}

void hal_panel_stream_emit_rect_to(hal_panel_stream_tx_fn_t tx_fn, int x, int y, int w, int h,
                                   const uint16_t *pixels_le) {
    if (!s_ready || tx_fn == NULL || pixels_le == NULL || w <= 0 || h <= 0) {
        return;
    }
    char hdr[64];
    int hlen = snprintf(hdr, sizeof(hdr), "@@PYFB:R,%u,%u,%d,%d,%d,%d,",
                        (unsigned)s_panel_cfg.width, (unsigned)s_panel_cfg.height, x, y, w, h);
    if (hlen <= 0) {
        return;
    }
    tx_fn(hdr, (size_t)hlen);

    b64_stream_t b64;
    b64.tx = tx_fn;
    b64.carry_len = 0;
    b64.out_len = 0;

    size_t total = (size_t)w * (size_t)h;
    size_t i = 0;
    while (i < total) {
        uint16_t px = pixels_le[i];
        size_t run = 1;
        while (run < 128 && (i + run) < total && pixels_le[i + run] == px) {
            ++run;
        }
        if (run >= 2) {
            b64_put_byte(&b64, (uint8_t)(0x80u | (run - 1u)));
            b64_put_byte(&b64, (uint8_t)(px & 0xFFu));
            b64_put_byte(&b64, (uint8_t)(px >> 8));
            i += run;
        } else {
            size_t lit = 1;
            while (lit < 128 && (i + lit) < total) {
                if ((i + lit + 1) < total && pixels_le[i + lit] == pixels_le[i + lit + 1]) {
                    break;
                }
                ++lit;
            }
            b64_put_byte(&b64, (uint8_t)(lit - 1u));
            for (size_t k = 0; k < lit; ++k) {
                uint16_t lp = pixels_le[i + k];
                b64_put_byte(&b64, (uint8_t)(lp & 0xFFu));
                b64_put_byte(&b64, (uint8_t)(lp >> 8));
            }
            i += lit;
        }
    }
    b64_finish_line(&b64);
}

void hal_panel_stream_emit_snap_to(hal_panel_stream_tx_fn_t tx_fn) {
    if (!s_ready || tx_fn == NULL) {
        return;
    }
    char msg[40];
    int n = snprintf(msg, sizeof(msg), "@@PYFB:S,%u,%u\r\n",
                     (unsigned)s_panel_cfg.width, (unsigned)s_panel_cfg.height);
    if (n > 0) {
        tx_fn(msg, (size_t)n);
    }
}

#if PYLOTOS_HAS_SPI_LCD
#define BOUNCE_PIXELS 3840 /* 7,680 bytes in DMA-capable internal SRAM */
#define LCD_CMD_DELAY 0x80u

static esp_lcd_panel_io_handle_t s_io = NULL;
static uint16_t *s_bounce_be = NULL;
static SemaphoreHandle_t s_tx_done = NULL;

static bool IRAM_ATTR on_color_trans_done(esp_lcd_panel_io_handle_t io,
                                          esp_lcd_panel_io_event_data_t *edata,
                                          void *user_ctx) {
    (void)io;
    (void)edata;
    (void)user_ctx;
    BaseType_t hp_woken = pdFALSE;
    if (s_tx_done != NULL) {
        xSemaphoreGiveFromISR(s_tx_done, &hp_woken);
    }
    return hp_woken == pdTRUE;
}

/* Packed flat byte-stream SPI LCD init tables:
 *   [cmd, len | (delay ? LCD_CMD_DELAY : 0), data[0..len-1], (delay_ms if LCD_CMD_DELAY)],
 *   terminated by 0x00.
 */

#if PYLOTOS_PANEL_ST7789V2
/* Hardware-verified M5GFX Panel_ST7789 initialization stream (67 B) */
static const uint8_t s_st7789_init[] = {
    0xB7, 1, 0x35,
    0xBB, 1, 0x28,
    0xC0, 1, 0x0C,
    0xC2, 2, 0x01, 0xFF,
    0xC3, 1, 0x10,
    0xC4, 1, 0x20,
    0xD0, 2, 0xA4, 0xA1,
    0xB0, 2, 0x00, 0xC0,
    0xE0, 14, 0xD0, 0x00, 0x02, 0x07, 0x0A, 0x28, 0x32, 0x44, 0x42, 0x06, 0x0E, 0x12, 0x14, 0x17,
    0xE1, 14, 0xD0, 0x00, 0x02, 0x07, 0x0A, 0x28, 0x31, 0x54, 0x47, 0x0E, 0x1C, 0x17, 0x1B, 0x1E,
    0x11, 0 | LCD_CMD_DELAY, 130, /* SLPOUT */
    0x38, 0,                      /* IDMOFF */
    0x13, 0,                      /* NORON */
    0x00,
};
#endif

#if PYLOTOS_PANEL_GC9107
/* GC9107 128x128 IPS initialization stream (AtomS3 / AtomS3R, 55 B) */
static const uint8_t s_gc9107_init[] = {
    0x11, 0 | LCD_CMD_DELAY, 120,
    0xFE, 0 | LCD_CMD_DELAY, 5,
    0xEF, 0 | LCD_CMD_DELAY, 5,
    0xB0, 1, 0xC0,  0xB2, 1, 0x2F,  0xB3, 1, 0x03,  0xB6, 1, 0x19,
    0xB7, 1, 0x01,  0xAC, 1, 0xCB,  0xAB, 1, 0x0E,  0xB4, 1, 0x04,
    0xA8, 1, 0x19,  0xB8, 1, 0x08,  0xE8, 1, 0x24,  0xE9, 1, 0x48,
    0xEA, 1, 0x22,  0xC6, 1, 0x30,  0xC7, 1, 0x18,
    0x00,
};
#endif

#if PYLOTOS_PANEL_GC9A01
/* GC9A01 240x240 circular IPS initialization stream (M5Stack Dial, 166 B) */
static const uint8_t s_gc9a01_init[] = {
    0x11, 0 | LCD_CMD_DELAY, 120,
    0xEF, 0,        0xEB, 1, 0x14,  0xFE, 0,        0xEF, 0,
    0xEB, 1, 0x14,  0x84, 1, 0x40,  0x85, 1, 0xFF,  0x86, 1, 0xFF,
    0x87, 1, 0xFF,  0x88, 1, 0x0A,  0x89, 1, 0x21,  0x8A, 1, 0x00,
    0x8B, 1, 0x80,  0x8C, 1, 0x01,  0x8D, 1, 0x01,  0x8E, 1, 0xFF,
    0x8F, 1, 0xFF,  0xB6, 2, 0x00, 0x20,
    0x90, 4, 0x08, 0x08, 0x08, 0x08,
    0xBD, 1, 0x06,  0xBC, 1, 0x00,  0xFF, 3, 0x60, 0x01, 0x04,
    0xC3, 1, 0x13,  0xC4, 1, 0x13,  0xC9, 1, 0x22,  0xBE, 1, 0x11,
    0xE1, 2, 0x10, 0x0E,            0xDF, 3, 0x21, 0x0C, 0x02,
    0xF0, 6, 0x45, 0x09, 0x08, 0x08, 0x26, 0x2A,
    0xF1, 6, 0x43, 0x70, 0x72, 0x36, 0x37, 0x6F,
    0xF2, 6, 0x45, 0x09, 0x08, 0x08, 0x26, 0x2A,
    0xF3, 6, 0x43, 0x70, 0x72, 0x36, 0x37, 0x6F,
    0x66, 10, 0x3C, 0x00, 0xCD, 0x67, 0x45, 0x45, 0x10, 0x00, 0x00, 0x00,
    0x67, 10, 0x00, 0x3C, 0x00, 0x00, 0x00, 0x01, 0x54, 0x10, 0x32, 0x98,
    0x74, 7, 0x10, 0x85, 0x80, 0x00, 0x00, 0x4E, 0x00,
    0x98, 2, 0x3E, 0x07,            0x35, 1, 0x00,
    0x00,
};
#endif

#if PYLOTOS_PANEL_ILI9342C
/* ILI9342C 320x240 IPS initialization stream (Core2, CoreS3, Core Basic, Fire, 66 B) */
static const uint8_t s_ili9342c_init[] = {
    0x11, 0 | LCD_CMD_DELAY, 120,
    0xC8, 3, 0xFF, 0x93, 0x42,
    0xC0, 2, 0x12, 0x12,
    0xC1, 1, 0x03,  0xC5, 1, 0xF2,  0xB0, 1, 0xE0,
    0xF6, 3, 0x01, 0x00, 0x00,
    0xE0, 15, 0x00, 0x0C, 0x11, 0x04, 0x11, 0x08, 0x37, 0x89, 0x4C, 0x06, 0x0C, 0x0A, 0x2E, 0x34, 0x0F,
    0xE1, 15, 0x00, 0x0B, 0x11, 0x05, 0x13, 0x09, 0x33, 0x67, 0x48, 0x07, 0x0E, 0x0B, 0x2E, 0x33, 0x0F,
    0xB6, 3, 0x08, 0x82, 0x27,
    0x00,
};
#endif

#if PYLOTOS_PANEL_ILI9341
/* ILI9341 320x240 TFT initialization stream (Sunton CYD & standard SPI TFTs, 96 B) */
static const uint8_t s_ili9341_init[] = {
    0xCF, 3, 0x00, 0xC1, 0x30,
    0xED, 4, 0x64, 0x03, 0x12, 0x81,
    0xE8, 3, 0x85, 0x00, 0x78,
    0xCB, 5, 0x39, 0x2C, 0x00, 0x34, 0x02,
    0xF7, 1, 0x20,  0xEA, 2, 0x00, 0x00,  0xC0, 1, 0x23,  0xC1, 1, 0x10,
    0xC5, 2, 0x3E, 0x28,                  0xC7, 1, 0x86,  0xB1, 2, 0x00, 0x18,
    0xB6, 3, 0x08, 0x82, 0x27,            0xF2, 1, 0x00,  0x26, 1, 0x01,
    0xE0, 15, 0x0F, 0x31, 0x2B, 0x0C, 0x0E, 0x08, 0x4E, 0xF1, 0x37, 0x07, 0x10, 0x03, 0x0E, 0x09, 0x00,
    0xE1, 15, 0x00, 0x0E, 0x14, 0x03, 0x11, 0x07, 0x31, 0xC1, 0x48, 0x08, 0x0F, 0x0C, 0x31, 0x36, 0x0F,
    0x11, 0 | LCD_CMD_DELAY, 120,
    0x00,
};
#endif

static void send_cmd_stream(const uint8_t *p) {
    while (p != NULL && *p != 0x00u) {
        uint8_t cmd = *p++;
        uint8_t meta = *p++;
        uint8_t len = (uint8_t)(meta & 0x7Fu);
        (void)esp_lcd_panel_io_tx_param(s_io, cmd, (len > 0u) ? p : NULL, len);
        p += len;
        if ((meta & LCD_CMD_DELAY) != 0u) {
            uint8_t delay_ms = *p++;
            vTaskDelay(pdMS_TO_TICKS(delay_ms));
        }
    }
}

static esp_err_t set_window(int x1, int y1, int x2_incl, int y2_incl) {
    uint16_t xs = (uint16_t)(x1 + s_panel_cfg.col_offset);
    uint16_t xe = (uint16_t)(x2_incl + s_panel_cfg.col_offset);
    uint16_t ys = (uint16_t)(y1 + s_panel_cfg.row_offset);
    uint16_t ye = (uint16_t)(y2_incl + s_panel_cfg.row_offset);

    uint8_t caset[4] = { (uint8_t)(xs >> 8), (uint8_t)(xs & 0xFF),
                         (uint8_t)(xe >> 8), (uint8_t)(xe & 0xFF) };
    uint8_t raset[4] = { (uint8_t)(ys >> 8), (uint8_t)(ys & 0xFF),
                         (uint8_t)(ye >> 8), (uint8_t)(ye & 0xFF) };

    esp_err_t err = esp_lcd_panel_io_tx_param(s_io, 0x2A, caset, 4);
    if (err == ESP_OK) {
        err = esp_lcd_panel_io_tx_param(s_io, 0x2B, raset, 4);
    }
    return err;
}

static esp_err_t spi_tx_bounce_chunk(bool first, size_t chunk_px) {
    if (s_tx_done != NULL) {
        (void)xSemaphoreTake(s_tx_done, 0);
    }
    esp_err_t err = esp_lcd_panel_io_tx_color(
        s_io, first ? 0x2C : -1, s_bounce_be, chunk_px * sizeof(uint16_t));
    if (err == ESP_OK && s_tx_done != NULL) {
        (void)xSemaphoreTake(s_tx_done, pdMS_TO_TICKS(200));
    }
    return err;
}
#endif /* PYLOTOS_HAS_SPI_LCD */

static esp_err_t panel_op_init(void) {
    if (s_panel_cfg.kind == HAL_PANEL_NONE) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    if (s_ready) {
        return ESP_OK;
    }
#if PYLOTOS_HAS_OLED
    if (_is_oled_kind(s_panel_cfg.kind)) {
        return ssd1306_init();
    }
#endif
#if PYLOTOS_HAS_SPI_LCD
    hal_spi_preinit_cs(s_panel_cfg.cs_gpio);
    esp_err_t err = hal_spi_bus_init(
        s_panel_cfg.spi_host, s_panel_cfg.sclk_gpio, s_panel_cfg.mosi_gpio,
        s_panel_cfg.miso_gpio, BOUNCE_PIXELS * 2);
    if (err != ESP_OK) {
        return err;
    }

    if (s_bounce_be == NULL) {
        s_bounce_be = (uint16_t *)heap_caps_malloc(
            BOUNCE_PIXELS * sizeof(uint16_t), MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
        if (s_bounce_be == NULL) {
            return ESP_ERR_NO_MEM;
        }
    }

    if (s_tx_done == NULL) {
        s_tx_done = xSemaphoreCreateBinary();
    }

    if (s_panel_cfg.rst_gpio >= 0) {
        gpio_reset_pin((gpio_num_t)s_panel_cfg.rst_gpio);
        gpio_set_direction((gpio_num_t)s_panel_cfg.rst_gpio, GPIO_MODE_OUTPUT);
        gpio_set_level((gpio_num_t)s_panel_cfg.rst_gpio, 0);
        vTaskDelay(pdMS_TO_TICKS(20));
        gpio_set_level((gpio_num_t)s_panel_cfg.rst_gpio, 1);
        vTaskDelay(pdMS_TO_TICKS(120));
    }

    esp_lcd_panel_io_spi_config_t io_cfg = {
        .dc_gpio_num = s_panel_cfg.dc_gpio,
        .cs_gpio_num = s_panel_cfg.cs_gpio,
        .pclk_hz = (s_panel_cfg.pclk_hz > 0) ? s_panel_cfg.pclk_hz : 40000000,
        .lcd_cmd_bits = 8,
        .lcd_param_bits = 8,
        .spi_mode = 0,
        .trans_queue_depth = 1,
        .on_color_trans_done = on_color_trans_done,
    };

    err = esp_lcd_new_panel_io_spi(
        (esp_lcd_spi_bus_handle_t)(uintptr_t)s_panel_cfg.spi_host, &io_cfg, &s_io);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_lcd_new_panel_io_spi failed: %d", (int)err);
        return err;
    }

    hal_spi_bus_lock(s_panel_cfg.spi_host);

    /* Software reset (ST7789V2 requires >= 120 ms before SLPOUT) */
    (void)esp_lcd_panel_io_tx_param(s_io, 0x01, NULL, 0);
    vTaskDelay(pdMS_TO_TICKS(120));

    const uint8_t *seq = NULL;
    switch (s_panel_cfg.kind) {
#if PYLOTOS_PANEL_ST7789V2
        case HAL_PANEL_ST7789V2: seq = s_st7789_init; break;
#endif
#if PYLOTOS_PANEL_ILI9342C
        case HAL_PANEL_ILI9342C: seq = s_ili9342c_init; break;
#endif
#if PYLOTOS_PANEL_ILI9341
        case HAL_PANEL_ILI9341:  seq = s_ili9341_init; break;
#endif
#if PYLOTOS_PANEL_GC9107
        case HAL_PANEL_GC9107:   seq = s_gc9107_init; break;
#endif
#if PYLOTOS_PANEL_GC9A01
        case HAL_PANEL_GC9A01:   seq = s_gc9a01_init; break;
#endif
        default: break;
    }
    send_cmd_stream(seq);

    /* 16-bit RGB565 pixel format (`0x55`), orientation (`0x36`), inversion (`0x21`/`0x20`) */
    uint8_t colmod = 0x55;
    uint8_t madctl = s_panel_cfg.madctl;
    (void)esp_lcd_panel_io_tx_param(s_io, 0x3A, &colmod, 1);
    (void)esp_lcd_panel_io_tx_param(s_io, 0x36, &madctl, 1);
    (void)esp_lcd_panel_io_tx_param(s_io, s_panel_cfg.invert_colors ? 0x21 : 0x20, NULL, 0);
    (void)esp_lcd_panel_io_tx_param(s_io, 0x29, NULL, 0); /* DISPON */
    vTaskDelay(pdMS_TO_TICKS(20));

    hal_spi_bus_unlock(s_panel_cfg.spi_host);
    s_ready = true;
    ESP_LOGW(TAG, "Display ready (%ux%u, madctl=0x%02X, inv=%d)",
             s_panel_cfg.width, s_panel_cfg.height, madctl, s_panel_cfg.invert_colors ? 1 : 0);
    return ESP_OK;
#else
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

esp_err_t hal_panel_blit_rgb565_le(int x, int y, int w, int h, const uint16_t *pixels_le) {
    if (!s_ready || pixels_le == NULL || w <= 0 || h <= 0) {
        return ESP_ERR_INVALID_ARG;
    }
    if (x < 0 || y < 0 || (x + w) > s_panel_cfg.width || (y + h) > s_panel_cfg.height) {
        return ESP_ERR_INVALID_ARG;
    }

    esp_err_t err = ESP_ERR_NOT_SUPPORTED;
#if PYLOTOS_HAS_OLED
    if (_is_oled_kind(s_panel_cfg.kind)) {
        if (s_oled_fb == NULL) {
            return ESP_ERR_INVALID_STATE;
        }
        for (int row = 0; row < h; ++row) {
            int py = y + row;
            int page = py >> 3;
            uint8_t bit = (uint8_t)(1u << (py & 7));
            const uint16_t *src = &pixels_le[(size_t)row * (size_t)w];
            uint8_t *dst_row = &s_oled_fb[(size_t)page * (size_t)s_panel_cfg.width];
            for (int col = 0; col < w; ++col) {
                int px = x + col;
                if (rgb565_is_lit(src[col])) {
                    dst_row[px] |= bit;
                } else {
                    dst_row[px] &= (uint8_t)~bit;
                }
            }
        }
        err = ssd1306_flush_pages(y >> 3, (y + h - 1) >> 3);
    } else
#endif
    {
#if PYLOTOS_HAS_SPI_LCD
        hal_spi_bus_lock(s_panel_cfg.spi_host);
        err = set_window(x, y, x + w - 1, y + h - 1);
        if (err == ESP_OK) {
            size_t total = (size_t)w * (size_t)h;
            size_t offset = 0;
            bool first = true;
            while (offset < total) {
                size_t chunk = total - offset;
                if (chunk > BOUNCE_PIXELS) {
                    chunk = BOUNCE_PIXELS;
                }
                for (size_t i = 0; i < chunk; ++i) {
                    s_bounce_be[i] = __builtin_bswap16(pixels_le[offset + i]);
                }
                err = spi_tx_bounce_chunk(first, chunk);
                if (err != ESP_OK) {
                    break;
                }
                first = false;
                offset += chunk;
            }
        }
        hal_spi_bus_unlock(s_panel_cfg.spi_host);
#endif
    }

    if (err == ESP_OK && s_stream_tx != NULL) {
        hal_panel_stream_emit_rect_to(s_stream_tx, x, y, w, h, pixels_le);
    }
    return err;
}

static esp_err_t panel_op_fill(uint16_t rgb565) {
    if (!s_ready) {
        return ESP_ERR_INVALID_STATE;
    }

    esp_err_t err = ESP_ERR_NOT_SUPPORTED;
#if PYLOTOS_HAS_OLED
    if (_is_oled_kind(s_panel_cfg.kind)) {
        if (s_oled_fb == NULL) {
            return ESP_ERR_INVALID_STATE;
        }
        memset(s_oled_fb, rgb565_is_lit(rgb565) ? 0xFF : 0x00, s_oled_fb_bytes);
        int pages = (int)((s_panel_cfg.height + 7u) / 8u);
        err = ssd1306_flush_pages(0, pages - 1);
    } else
#endif
    {
#if PYLOTOS_HAS_SPI_LCD
        uint16_t swapped = __builtin_bswap16(rgb565);
        for (size_t i = 0; i < BOUNCE_PIXELS; ++i) {
            s_bounce_be[i] = swapped;
        }

        hal_spi_bus_lock(s_panel_cfg.spi_host);
        err = set_window(0, 0, s_panel_cfg.width - 1, s_panel_cfg.height - 1);
        if (err == ESP_OK) {
            size_t total = (size_t)s_panel_cfg.width * (size_t)s_panel_cfg.height;
            size_t sent = 0;
            bool first = true;
            while (sent < total) {
                size_t chunk = total - sent;
                if (chunk > BOUNCE_PIXELS) {
                    chunk = BOUNCE_PIXELS;
                }
                err = spi_tx_bounce_chunk(first, chunk);
                if (err != ESP_OK) {
                    break;
                }
                first = false;
                sent += chunk;
            }
        }
        hal_spi_bus_unlock(s_panel_cfg.spi_host);
#endif
    }

    if (err == ESP_OK && s_stream_tx != NULL) {
        char msg[48];
        int n = snprintf(msg, sizeof(msg), "@@PYFB:F,%u,%u,%04X\r\n",
                         (unsigned)s_panel_cfg.width, (unsigned)s_panel_cfg.height,
                         (unsigned)rgb565);
        if (n > 0) {
            s_stream_tx(msg, (size_t)n);
        }
    }
    return err;
}

static esp_err_t panel_op_draw_bitmap(int x1, int y1, int x2, int y2, const uint16_t *pixels) {
    return hal_panel_blit_rgb565_le(x1, y1, x2 - x1, y2 - y1, pixels);
}

static esp_err_t panel_op_flush(void) {
    return ESP_OK;
}

static esp_err_t panel_op_sleep(bool enable) {
    if (!s_ready) {
        return ESP_ERR_INVALID_STATE;
    }
#if PYLOTOS_HAS_OLED
    if (_is_oled_kind(s_panel_cfg.kind)) {
        uint8_t cmd = enable ? 0xAEu : 0xAFu;
        return ssd1306_send_cmds(&cmd, 1);
    }
#endif
#if PYLOTOS_HAS_SPI_LCD
    hal_spi_bus_lock(s_panel_cfg.spi_host);
    esp_err_t err = esp_lcd_panel_io_tx_param(s_io, enable ? 0x10 : 0x11, NULL, 0);
    hal_spi_bus_unlock(s_panel_cfg.spi_host);
    return err;
#else
    (void)enable;
    return ESP_ERR_NOT_SUPPORTED;
#endif
}

static hal_display_ops_t s_disp_ops = {
    .name = "NONE",
    .width = 0,
    .height = 0,
    .init = panel_op_init,
    .fill = panel_op_fill,
    .draw_bitmap = panel_op_draw_bitmap,
    .flush = panel_op_flush,
    .sleep = panel_op_sleep,
};

void hal_panel_unbind(void) {
#if PYLOTOS_HAS_SPI_LCD
    if (s_io != NULL) {
        (void)esp_lcd_panel_io_del(s_io);
        s_io = NULL;
    }
#endif
#if PYLOTOS_HAS_OLED
    if (s_oled_fb != NULL) {
        heap_caps_free(s_oled_fb);
        s_oled_fb = NULL;
        s_oled_fb_bytes = 0;
    }
#endif
    s_ready = false;
    memset(&s_panel_cfg, 0, sizeof(s_panel_cfg));
}

const hal_display_ops_t *hal_panel_bind(const hal_panel_cfg_t *cfg) {
    if (cfg == NULL || cfg->kind == HAL_PANEL_NONE) {
        return NULL;
    }
    hal_panel_unbind();
    s_panel_cfg = *cfg;
    if (s_panel_cfg.kind == HAL_PANEL_SH1106_I2C && s_panel_cfg.col_offset == 0) {
        s_panel_cfg.col_offset = 2;
    }
    s_ready = false;

    switch (s_panel_cfg.kind) {
        case HAL_PANEL_ST7789V2:    s_disp_ops.name = "ST7789V2"; break;
        case HAL_PANEL_ILI9342C:    s_disp_ops.name = "ILI9342C"; break;
        case HAL_PANEL_ILI9341:     s_disp_ops.name = "ILI9341";  break;
        case HAL_PANEL_GC9107:      s_disp_ops.name = "GC9107";   break;
        case HAL_PANEL_GC9A01:      s_disp_ops.name = "GC9A01";   break;
        case HAL_PANEL_SSD1306_I2C: s_disp_ops.name = "SSD1306";  break;
        case HAL_PANEL_SH1106_I2C:  s_disp_ops.name = "SH1106";   break;
        case HAL_PANEL_SH1107_I2C:  s_disp_ops.name = "SH1107";   break;
        default:                    s_disp_ops.name = "SPI_LCD";  break;
    }
    s_disp_ops.width = s_panel_cfg.width;
    s_disp_ops.height = s_panel_cfg.height;

    if (panel_op_init() != ESP_OK) {
        hal_panel_unbind();
        return NULL;
    }
    return &s_disp_ops;
}

#else /* PYLOTOS_MOD_DISPLAY_UI == 0 */

const hal_display_ops_t *hal_panel_bind(const hal_panel_cfg_t *cfg) {
    (void)cfg;
    return NULL;
}

void hal_panel_unbind(void) {}

esp_err_t hal_panel_blit_rgb565_le(int x, int y, int w, int h, const uint16_t *pixels) {
    (void)x;
    (void)y;
    (void)w;
    (void)h;
    (void)pixels;
    return ESP_ERR_NOT_SUPPORTED;
}

void hal_panel_set_stream_sink(hal_panel_stream_tx_fn_t fn) {
    (void)fn;
}

bool hal_panel_stream_enabled(void) {
    return false;
}

void hal_panel_stream_emit_rect_to(hal_panel_stream_tx_fn_t fn, int x, int y, int w, int h,
                                   const uint16_t *pixels) {
    (void)fn;
    (void)x;
    (void)y;
    (void)w;
    (void)h;
    (void)pixels;
}

void hal_panel_stream_emit_snap_to(hal_panel_stream_tx_fn_t fn) {
    (void)fn;
}

#endif /* PYLOTOS_MOD_DISPLAY_UI */
