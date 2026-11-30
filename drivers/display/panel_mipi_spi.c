/**
 * @file panel_mipi_spi.c
 * @brief Self-contained SPI MIPI-DCS display driver (`ST7789V2`, `ILI9342C`, `GC9107`, `GC9A01`).
 *
 * Built directly on ESP-IDF's core `esp_lcd_new_panel_io_spi` transport so all 12
 * boards build hermetically without external Component Registry downloads. Includes
 * an internal DMA-capable RGB565 byte-swap bounce buffer so MicroPython's native
 * little-endian `framebuf.RGB565` buffers stream cleanly even when allocated in PSRAM.
 */

#include "hal_panel_cfg.h"

#include <stdio.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_attr.h"
#include "esp_heap_caps.h"
#include "esp_lcd_panel_io.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "hal_bus.h"

#define BOUNCE_PIXELS 3840 /* 7,680 bytes in DMA-capable internal SRAM */

static const char *TAG = "pylotos_lcd";

static hal_panel_cfg_t s_panel_cfg;
static esp_lcd_panel_io_handle_t s_io = NULL;
static uint16_t *s_bounce_be = NULL;
static SemaphoreHandle_t s_tx_done = NULL;
static bool s_ready = false;
static hal_panel_stream_tx_fn_t s_stream_tx = NULL;

/* Static 1-bit page framebuffer for I2C monochrome SSD1306 OLEDs (max 128x64 = 1 KiB) */
#define OLED_MAX_W     128
#define OLED_MAX_PAGES 8
static uint8_t s_oled_fb[OLED_MAX_PAGES][OLED_MAX_W];

static bool rgb565_is_lit(uint16_t px) {
    unsigned r5 = (px >> 11) & 0x1Fu;
    unsigned g6 = (px >> 5) & 0x3Fu;
    unsigned b5 = px & 0x1Fu;
    return (r5 * 2u + g6 + b5 * 2u) > 56u;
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
    uint8_t addr = (s_panel_cfg.i2c_addr != 0) ? s_panel_cfg.i2c_addr : 0x3Cu;
    int w = (s_panel_cfg.width <= OLED_MAX_W) ? (int)s_panel_cfg.width : OLED_MAX_W;
    int col = (int)s_panel_cfg.col_offset;
    uint8_t row_buf[OLED_MAX_W + 1];
    row_buf[0] = 0x40; /* Co=0, D/C#=1 (GDDRAM data stream) */
    esp_err_t err = ESP_OK;
    for (int p = p_start; p <= p_end && p < OLED_MAX_PAGES; ++p) {
        uint8_t pos_cmd[3] = {
            (uint8_t)(0xB0u | (uint8_t)p),
            (uint8_t)(col & 0x0Fu),
            (uint8_t)(0x10u | ((col >> 4) & 0x0Fu)),
        };
        err = ssd1306_send_cmds(pos_cmd, sizeof(pos_cmd));
        if (err != ESP_OK) {
            break;
        }
        memcpy(&row_buf[1], s_oled_fb[p], (size_t)w);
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
    memset(s_oled_fb, 0, sizeof(s_oled_fb));
    s_ready = true;
    int pages = (int)((s_panel_cfg.height + 7u) / 8u);
    (void)ssd1306_flush_pages(0, pages - 1);
    ESP_LOGW(TAG, "SSD1306 I2C OLED ready (%ux%u, col_off=%u)",
             s_panel_cfg.width, s_panel_cfg.height, s_panel_cfg.col_offset);
    return ESP_OK;
}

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

typedef struct {
    uint8_t cmd;
    uint8_t data[16];
    uint8_t len;
    uint16_t delay_ms;
} lcd_init_cmd_t;

/* Hardware-verified M5GFX Panel_ST7789 initialization table (Cardputer ADV / Cardputer / StickC+) */
static const lcd_init_cmd_t s_st7789_init[] = {
    { 0xB7, { 0x35 }, 1, 0 },
    { 0xBB, { 0x28 }, 1, 0 },
    { 0xC0, { 0x0C }, 1, 0 },
    { 0xC2, { 0x01, 0xFF }, 2, 0 },
    { 0xC3, { 0x10 }, 1, 0 },
    { 0xC4, { 0x20 }, 1, 0 },
    { 0xD0, { 0xA4, 0xA1 }, 2, 0 },
    { 0xB0, { 0x00, 0xC0 }, 2, 0 },
    { 0xE0, { 0xD0, 0x00, 0x02, 0x07, 0x0A, 0x28, 0x32, 0x44, 0x42, 0x06, 0x0E, 0x12, 0x14, 0x17 }, 14, 0 },
    { 0xE1, { 0xD0, 0x00, 0x02, 0x07, 0x0A, 0x28, 0x31, 0x54, 0x47, 0x0E, 0x1C, 0x17, 0x1B, 0x1E }, 14, 0 },
};

/* GC9107 128x128 IPS initialization table (AtomS3 / AtomS3R) */
static const lcd_init_cmd_t s_gc9107_init[] = {
    { 0xFE, { 0 }, 0, 5 },
    { 0xEF, { 0 }, 0, 5 },
    { 0xB0, { 0xC0 }, 1, 0 },
    { 0xB2, { 0x2F }, 1, 0 },
    { 0xB3, { 0x03 }, 1, 0 },
    { 0xB6, { 0x19 }, 1, 0 },
    { 0xB7, { 0x01 }, 1, 0 },
    { 0xAC, { 0xCB }, 1, 0 },
    { 0xAB, { 0x0E }, 1, 0 },
    { 0xB4, { 0x04 }, 1, 0 },
    { 0xA8, { 0x19 }, 1, 0 },
    { 0xB8, { 0x08 }, 1, 0 },
    { 0xE8, { 0x24 }, 1, 0 },
    { 0xE9, { 0x48 }, 1, 0 },
    { 0xEA, { 0x22 }, 1, 0 },
    { 0xC6, { 0x30 }, 1, 0 },
    { 0xC7, { 0x18 }, 1, 0 },
};

/* GC9A01 240x240 circular IPS initialization table (M5Stack Dial) */
static const lcd_init_cmd_t s_gc9a01_init[] = {
    { 0xEF, { 0 }, 0, 0 },
    { 0xEB, { 0x14 }, 1, 0 },
    { 0xFE, { 0 }, 0, 0 },
    { 0xEF, { 0 }, 0, 0 },
    { 0xEB, { 0x14 }, 1, 0 },
    { 0x84, { 0x40 }, 1, 0 },
    { 0x85, { 0xFF }, 1, 0 },
    { 0x86, { 0xFF }, 1, 0 },
    { 0x87, { 0xFF }, 1, 0 },
    { 0x88, { 0x0A }, 1, 0 },
    { 0x89, { 0x21 }, 1, 0 },
    { 0x8A, { 0x00 }, 1, 0 },
    { 0x8B, { 0x80 }, 1, 0 },
    { 0x8C, { 0x01 }, 1, 0 },
    { 0x8D, { 0x01 }, 1, 0 },
    { 0x8E, { 0xFF }, 1, 0 },
    { 0x8F, { 0xFF }, 1, 0 },
    { 0xB6, { 0x00, 0x20 }, 2, 0 },
    { 0x90, { 0x08, 0x08, 0x08, 0x08 }, 4, 0 },
    { 0xBD, { 0x06 }, 1, 0 },
    { 0xBC, { 0x00 }, 1, 0 },
    { 0xFF, { 0x60, 0x01, 0x04 }, 3, 0 },
    { 0xC3, { 0x13 }, 1, 0 },
    { 0xC4, { 0x13 }, 1, 0 },
    { 0xC9, { 0x22 }, 1, 0 },
    { 0xBE, { 0x11 }, 1, 0 },
    { 0xE1, { 0x10, 0x0E }, 2, 0 },
    { 0xDF, { 0x21, 0x0C, 0x02 }, 3, 0 },
    { 0xF0, { 0x45, 0x09, 0x08, 0x08, 0x26, 0x2A }, 6, 0 },
    { 0xF1, { 0x43, 0x70, 0x72, 0x36, 0x37, 0x6F }, 6, 0 },
    { 0xF2, { 0x45, 0x09, 0x08, 0x08, 0x26, 0x2A }, 6, 0 },
    { 0xF3, { 0x43, 0x70, 0x72, 0x36, 0x37, 0x6F }, 6, 0 },
    { 0x66, { 0x3C, 0x00, 0xCD, 0x67, 0x45, 0x45, 0x10, 0x00, 0x00, 0x00 }, 10, 0 },
    { 0x67, { 0x00, 0x3C, 0x00, 0x00, 0x00, 0x01, 0x54, 0x10, 0x32, 0x98 }, 10, 0 },
    { 0x74, { 0x10, 0x85, 0x80, 0x00, 0x00, 0x4E, 0x00 }, 7, 0 },
    { 0x98, { 0x3E, 0x07 }, 2, 0 },
    { 0x35, { 0x00 }, 1, 0 },
};

/* ILI9342C 320x240 IPS initialization table (Core2, CoreS3, Core Basic, Fire) */
static const lcd_init_cmd_t s_ili9342c_init[] = {
    { 0xC8, { 0xFF, 0x93, 0x42 }, 3, 0 },
    { 0xC0, { 0x12, 0x12 }, 2, 0 },
    { 0xC1, { 0x03 }, 1, 0 },
    { 0xC5, { 0xF2 }, 1, 0 },
    { 0xB0, { 0xE0 }, 1, 0 },
    { 0xF6, { 0x01, 0x00, 0x00 }, 3, 0 },
    { 0xE0, { 0x00, 0x0C, 0x11, 0x04, 0x11, 0x08, 0x37, 0x89, 0x4C, 0x06, 0x0C, 0x0A, 0x2E, 0x34, 0x0F }, 15, 0 },
    { 0xE1, { 0x00, 0x0B, 0x11, 0x05, 0x13, 0x09, 0x33, 0x67, 0x48, 0x07, 0x0E, 0x0B, 0x2E, 0x33, 0x0F }, 15, 0 },
    { 0xB6, { 0x08, 0x82, 0x27 }, 3, 0 },
};

/* ILI9341 320x240 TFT initialization table (Sunton CYD ESP32-2432S028 & standard SPI TFTs) */
static const lcd_init_cmd_t s_ili9341_init[] = {
    { 0xCF, { 0x00, 0xC1, 0x30 }, 3, 0 },
    { 0xED, { 0x64, 0x03, 0x12, 0x81 }, 4, 0 },
    { 0xE8, { 0x85, 0x00, 0x78 }, 3, 0 },
    { 0xCB, { 0x39, 0x2C, 0x00, 0x34, 0x02 }, 5, 0 },
    { 0xF7, { 0x20 }, 1, 0 },
    { 0xEA, { 0x00, 0x00 }, 2, 0 },
    { 0xC0, { 0x23 }, 1, 0 },
    { 0xC1, { 0x10 }, 1, 0 },
    { 0xC5, { 0x3E, 0x28 }, 2, 0 },
    { 0xC7, { 0x86 }, 1, 0 },
    { 0xB1, { 0x00, 0x18 }, 2, 0 },
    { 0xB6, { 0x08, 0x82, 0x27 }, 3, 0 },
    { 0xF2, { 0x00 }, 1, 0 },
    { 0x26, { 0x01 }, 1, 0 },
    { 0xE0, { 0x0F, 0x31, 0x2B, 0x0C, 0x0E, 0x08, 0x4E, 0xF1, 0x37, 0x07, 0x10, 0x03, 0x0E, 0x09, 0x00 }, 15, 0 },
    { 0xE1, { 0x00, 0x0E, 0x14, 0x03, 0x11, 0x07, 0x31, 0xC1, 0x48, 0x08, 0x0F, 0x0C, 0x31, 0x36, 0x0F }, 15, 0 },
};

static void send_cmd_table(const lcd_init_cmd_t *cmds, size_t count) {
    for (size_t i = 0; i < count; ++i) {
        (void)esp_lcd_panel_io_tx_param(
            s_io, cmds[i].cmd, (cmds[i].len > 0) ? cmds[i].data : NULL, cmds[i].len);
        if (cmds[i].delay_ms > 0) {
            vTaskDelay(pdMS_TO_TICKS(cmds[i].delay_ms));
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

static esp_err_t panel_op_init(void) {
    if (s_panel_cfg.kind == HAL_PANEL_NONE) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    if (s_ready) {
        return ESP_OK;
    }
    if (s_panel_cfg.kind == HAL_PANEL_SSD1306_I2C) {
        return ssd1306_init();
    }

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

    if (s_panel_cfg.kind == HAL_PANEL_ILI9342C) {
        (void)esp_lcd_panel_io_tx_param(s_io, 0x11, NULL, 0);
        vTaskDelay(pdMS_TO_TICKS(120));
        send_cmd_table(s_ili9342c_init, sizeof(s_ili9342c_init) / sizeof(s_ili9342c_init[0]));
    } else if (s_panel_cfg.kind == HAL_PANEL_ILI9341) {
        send_cmd_table(s_ili9341_init, sizeof(s_ili9341_init) / sizeof(s_ili9341_init[0]));
        (void)esp_lcd_panel_io_tx_param(s_io, 0x11, NULL, 0);
        vTaskDelay(pdMS_TO_TICKS(120));
    } else if (s_panel_cfg.kind == HAL_PANEL_GC9107) {
        (void)esp_lcd_panel_io_tx_param(s_io, 0x11, NULL, 0);
        vTaskDelay(pdMS_TO_TICKS(120));
        send_cmd_table(s_gc9107_init, sizeof(s_gc9107_init) / sizeof(s_gc9107_init[0]));
    } else if (s_panel_cfg.kind == HAL_PANEL_GC9A01) {
        (void)esp_lcd_panel_io_tx_param(s_io, 0x11, NULL, 0);
        vTaskDelay(pdMS_TO_TICKS(120));
        send_cmd_table(s_gc9a01_init, sizeof(s_gc9a01_init) / sizeof(s_gc9a01_init[0]));
    } else if (s_panel_cfg.kind == HAL_PANEL_ST7789V2) {
        send_cmd_table(s_st7789_init, sizeof(s_st7789_init) / sizeof(s_st7789_init[0]));
        (void)esp_lcd_panel_io_tx_param(s_io, 0x11, NULL, 0); /* SLPOUT */
        vTaskDelay(pdMS_TO_TICKS(130));
        (void)esp_lcd_panel_io_tx_param(s_io, 0x38, NULL, 0); /* IDMOFF */
        (void)esp_lcd_panel_io_tx_param(s_io, 0x13, NULL, 0); /* NORON */
    }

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
}

esp_err_t hal_panel_blit_rgb565_le(int x, int y, int w, int h, const uint16_t *pixels_le) {
    if (!s_ready || pixels_le == NULL || w <= 0 || h <= 0) {
        return ESP_ERR_INVALID_ARG;
    }
    if (x < 0 || y < 0 || (x + w) > s_panel_cfg.width || (y + h) > s_panel_cfg.height) {
        return ESP_ERR_INVALID_ARG;
    }

    if (s_panel_cfg.kind == HAL_PANEL_SSD1306_I2C) {
        for (int row = 0; row < h; ++row) {
            int py = y + row;
            int page = py >> 3;
            uint8_t bit = (uint8_t)(1u << (py & 7));
            const uint16_t *src = &pixels_le[(size_t)row * (size_t)w];
            for (int col = 0; col < w; ++col) {
                int px = x + col;
                if (rgb565_is_lit(src[col])) {
                    s_oled_fb[page][px] |= bit;
                } else {
                    s_oled_fb[page][px] &= (uint8_t)~bit;
                }
            }
        }
        esp_err_t err = ssd1306_flush_pages(y >> 3, (y + h - 1) >> 3);
        if (err == ESP_OK && s_stream_tx != NULL) {
            hal_panel_stream_emit_rect_to(s_stream_tx, x, y, w, h, pixels_le);
        }
        return err;
    }

    hal_spi_bus_lock(s_panel_cfg.spi_host);
    esp_err_t err = set_window(x, y, x + w - 1, y + h - 1);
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
            if (s_tx_done != NULL) {
                (void)xSemaphoreTake(s_tx_done, 0);
            }
            err = esp_lcd_panel_io_tx_color(
                s_io, first ? 0x2C : -1, s_bounce_be, chunk * sizeof(uint16_t));
            if (err != ESP_OK) {
                break;
            }
            if (s_tx_done != NULL) {
                (void)xSemaphoreTake(s_tx_done, pdMS_TO_TICKS(200));
            }
            first = false;
            offset += chunk;
        }
    }
    hal_spi_bus_unlock(s_panel_cfg.spi_host);
    if (err == ESP_OK && s_stream_tx != NULL) {
        hal_panel_stream_emit_rect_to(s_stream_tx, x, y, w, h, pixels_le);
    }
    return err;
}

static esp_err_t panel_op_fill(uint16_t rgb565) {
    if (!s_ready) {
        return ESP_ERR_INVALID_STATE;
    }
    if (s_panel_cfg.kind == HAL_PANEL_SSD1306_I2C) {
        memset(s_oled_fb, rgb565_is_lit(rgb565) ? 0xFF : 0x00, sizeof(s_oled_fb));
        int pages = (int)((s_panel_cfg.height + 7u) / 8u);
        esp_err_t err = ssd1306_flush_pages(0, pages - 1);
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
    uint16_t swapped = __builtin_bswap16(rgb565);
    for (size_t i = 0; i < BOUNCE_PIXELS; ++i) {
        s_bounce_be[i] = swapped;
    }

    hal_spi_bus_lock(s_panel_cfg.spi_host);
    esp_err_t err = set_window(0, 0, s_panel_cfg.width - 1, s_panel_cfg.height - 1);
    if (err == ESP_OK) {
        size_t total = (size_t)s_panel_cfg.width * (size_t)s_panel_cfg.height;
        size_t sent = 0;
        bool first = true;
        while (sent < total) {
            size_t chunk = total - sent;
            if (chunk > BOUNCE_PIXELS) {
                chunk = BOUNCE_PIXELS;
            }
            if (s_tx_done != NULL) {
                (void)xSemaphoreTake(s_tx_done, 0);
            }
            err = esp_lcd_panel_io_tx_color(
                s_io, first ? 0x2C : -1, s_bounce_be, chunk * sizeof(uint16_t));
            if (err != ESP_OK) {
                break;
            }
            if (s_tx_done != NULL) {
                (void)xSemaphoreTake(s_tx_done, pdMS_TO_TICKS(200));
            }
            first = false;
            sent += chunk;
        }
    }
    hal_spi_bus_unlock(s_panel_cfg.spi_host);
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
    if (s_panel_cfg.kind == HAL_PANEL_SSD1306_I2C) {
        uint8_t cmd = enable ? 0xAEu : 0xAFu;
        return ssd1306_send_cmds(&cmd, 1);
    }
    hal_spi_bus_lock(s_panel_cfg.spi_host);
    esp_err_t err = esp_lcd_panel_io_tx_param(s_io, enable ? 0x10 : 0x11, NULL, 0);
    hal_spi_bus_unlock(s_panel_cfg.spi_host);
    return err;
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

const hal_display_ops_t *hal_panel_bind(const hal_panel_cfg_t *cfg) {
    if (cfg == NULL || cfg->kind == HAL_PANEL_NONE) {
        return NULL;
    }
    s_panel_cfg = *cfg;
    s_ready = false;

    switch (cfg->kind) {
        case HAL_PANEL_ST7789V2: s_disp_ops.name = "ST7789V2"; break;
        case HAL_PANEL_ILI9342C: s_disp_ops.name = "ILI9342C"; break;
        case HAL_PANEL_ILI9341:  s_disp_ops.name = "ILI9341";  break;
        case HAL_PANEL_GC9107:   s_disp_ops.name = "GC9107";   break;
        case HAL_PANEL_GC9A01:      s_disp_ops.name = "GC9A01";   break;
        case HAL_PANEL_SSD1306_I2C: s_disp_ops.name = "SSD1306";  break;
        default:                    s_disp_ops.name = "SPI_LCD";  break;
    }
    s_disp_ops.width = cfg->width;
    s_disp_ops.height = cfg->height;

    if (panel_op_init() != ESP_OK) {
        return NULL;
    }
    return &s_disp_ops;
}
