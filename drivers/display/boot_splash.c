/**
 * @file boot_splash.c
 * @brief Transient-buffer C boot splash & live POST progress renderer for PylotOS 2B-2 Aviator.
 *
 * Renders directly in 16-row scanline strips using a transient heap allocation freed
 * immediately after blitting (0 bytes permanent `.bss`). `hal_boot_splash_render()`
 * draws the full-screen big 2B-2 Winged Microchip Aviator logo immediately during
 * `hal_board_init()`, and `hal_boot_splash_progress()` updates ONLY the compact
 * self-test status/progress region so the large logo stays continuously visible
 * without flicker throughout the entire 7-stage Power-On Self-Test!
 */

#include "hal_panel_cfg.h"

#ifndef PYLOTOS_MOD_DISPLAY_UI
#define PYLOTOS_MOD_DISPLAY_UI 1
#endif

#if PYLOTOS_MOD_DISPLAY_UI

#include <stdio.h>
#include <string.h>
#include "esp_heap_caps.h"

/* Official PylotOS 2B-2 RGB565 Brand Tokens (docs/assets/brand/BRAND.md) */
#define COL_BG       0x0884u /* #0B1120 Deep Midnight */
#define COL_DARK     0x0842u /* #0F172A Chip Outline */
#define COL_SLATE    0x1947u /* #1E293B Silicon Slate */
#define COL_BEVEL    0x320Au /* #334155 Bevel Slate */
#define COL_CYAN     0x3DFFu /* #38BDF8 Aviator Cyan */
#define COL_GOLD     0xF4E1u /* #F59E0B Pin Amber */
#define COL_GOLD_HI  0xFDE4u /* #FBBF24 Wing Highlight */
#define COL_GREEN    0x166Au /* #10B981 Pass Green */
#define COL_WHITE    0xFFDFu /* #F8FAFC Cloud White */
#define COL_MUTED    0x94B2u /* #94A3B8 Muted Label */

#define STRIP_H      16
#define MAX_W        320

typedef struct {
    uint16_t *buf;
    int reg_w;
    int reg_x0;
    int strip_y0;
    int strip_h;
} strip_ctx_t;

/* Compact 5x7 uppercase + digit + punctuation ROM bitmap table (columns packed LSB=top) */
static const char s_punct_5x7[12] = {
    '.', ',', ':', '-', '_', '+', '/', '%', '!', '(', ')', '&'
};

static const uint8_t s_font_5x7[48][5] = {
    { 0x7E, 0x11, 0x11, 0x11, 0x7E }, /* [ 0] 'A' */
    { 0x7F, 0x49, 0x49, 0x49, 0x36 }, /* [ 1] 'B' */
    { 0x3E, 0x41, 0x41, 0x41, 0x22 }, /* [ 2] 'C' */
    { 0x7F, 0x41, 0x41, 0x22, 0x1C }, /* [ 3] 'D' */
    { 0x7F, 0x49, 0x49, 0x49, 0x41 }, /* [ 4] 'E' */
    { 0x7F, 0x09, 0x09, 0x09, 0x01 }, /* [ 5] 'F' */
    { 0x3E, 0x41, 0x49, 0x49, 0x7A }, /* [ 6] 'G' */
    { 0x7F, 0x08, 0x08, 0x08, 0x7F }, /* [ 7] 'H' */
    { 0x00, 0x41, 0x7F, 0x41, 0x00 }, /* [ 8] 'I' */
    { 0x20, 0x40, 0x41, 0x3F, 0x01 }, /* [ 9] 'J' */
    { 0x7F, 0x08, 0x14, 0x22, 0x41 }, /* [10] 'K' */
    { 0x7F, 0x40, 0x40, 0x40, 0x40 }, /* [11] 'L' */
    { 0x7F, 0x02, 0x0C, 0x02, 0x7F }, /* [12] 'M' */
    { 0x7F, 0x04, 0x08, 0x10, 0x7F }, /* [13] 'N' */
    { 0x3E, 0x41, 0x41, 0x41, 0x3E }, /* [14] 'O' */
    { 0x7F, 0x09, 0x09, 0x09, 0x06 }, /* [15] 'P' */
    { 0x3E, 0x41, 0x51, 0x21, 0x5E }, /* [16] 'Q' */
    { 0x7F, 0x09, 0x19, 0x29, 0x46 }, /* [17] 'R' */
    { 0x46, 0x49, 0x49, 0x49, 0x31 }, /* [18] 'S' */
    { 0x01, 0x01, 0x7F, 0x01, 0x01 }, /* [19] 'T' */
    { 0x3F, 0x40, 0x40, 0x40, 0x3F }, /* [20] 'U' */
    { 0x1F, 0x20, 0x40, 0x20, 0x1F }, /* [21] 'V' */
    { 0x3F, 0x40, 0x38, 0x40, 0x3F }, /* [22] 'W' */
    { 0x63, 0x14, 0x08, 0x14, 0x63 }, /* [23] 'X' */
    { 0x07, 0x08, 0x70, 0x08, 0x07 }, /* [24] 'Y' */
    { 0x61, 0x51, 0x49, 0x45, 0x43 }, /* [25] 'Z' */
    { 0x3E, 0x51, 0x49, 0x45, 0x3E }, /* [26] '0' */
    { 0x00, 0x42, 0x7F, 0x40, 0x00 }, /* [27] '1' */
    { 0x42, 0x61, 0x51, 0x49, 0x46 }, /* [28] '2' */
    { 0x21, 0x41, 0x45, 0x4B, 0x31 }, /* [29] '3' */
    { 0x18, 0x14, 0x12, 0x7F, 0x10 }, /* [30] '4' */
    { 0x27, 0x45, 0x45, 0x45, 0x39 }, /* [31] '5' */
    { 0x3C, 0x4A, 0x49, 0x49, 0x30 }, /* [32] '6' */
    { 0x01, 0x71, 0x09, 0x05, 0x03 }, /* [33] '7' */
    { 0x36, 0x49, 0x49, 0x49, 0x36 }, /* [34] '8' */
    { 0x06, 0x49, 0x49, 0x29, 0x1E }, /* [35] '9' */
    { 0x00, 0x60, 0x60, 0x00, 0x00 }, /* [36] '.' */
    { 0x00, 0x50, 0x30, 0x00, 0x00 }, /* [37] ',' */
    { 0x00, 0x36, 0x36, 0x00, 0x00 }, /* [38] ':' */
    { 0x08, 0x08, 0x08, 0x08, 0x08 }, /* [39] '-' */
    { 0x40, 0x40, 0x40, 0x40, 0x40 }, /* [40] '_' */
    { 0x08, 0x08, 0x3E, 0x08, 0x08 }, /* [41] '+' */
    { 0x20, 0x10, 0x08, 0x04, 0x02 }, /* [42] '/' */
    { 0x23, 0x13, 0x08, 0x64, 0x62 }, /* [43] '%' */
    { 0x00, 0x00, 0x5F, 0x00, 0x00 }, /* [44] '!' */
    { 0x00, 0x1C, 0x22, 0x41, 0x00 }, /* [45] '(' */
    { 0x00, 0x41, 0x22, 0x1C, 0x00 }, /* [46] ')' */
    { 0x36, 0x49, 0x55, 0x22, 0x50 }, /* [47] '&' */
};

static const uint8_t *glyph_5x7(char c) {
    if (c >= 'a' && c <= 'z') {
        c = (char)(c - 32);
    }
    if (c >= 'A' && c <= 'Z') {
        return s_font_5x7[(unsigned char)(c - 'A')];
    }
    if (c >= '0' && c <= '9') {
        return s_font_5x7[26u + (unsigned char)(c - '0')];
    }
    for (unsigned i = 0; i < sizeof(s_punct_5x7); ++i) {
        if (s_punct_5x7[i] == c) {
            return s_font_5x7[36u + i];
        }
    }
    return NULL;
}

static inline void put_px_region(const strip_ctx_t *ctx, int x, int y, uint16_t col) {
    int lx = x - ctx->reg_x0;
    if (lx >= 0 && lx < ctx->reg_w && y >= ctx->strip_y0 && y < ctx->strip_y0 + ctx->strip_h) {
        ctx->buf[(y - ctx->strip_y0) * ctx->reg_w + lx] = col;
    }
}

static void draw_rect_region(const strip_ctx_t *ctx, int rx, int ry, int rw, int rh,
                             uint16_t col) {
    int y_start = (ry > ctx->strip_y0) ? ry : ctx->strip_y0;
    int y_lim = ctx->strip_y0 + ctx->strip_h;
    int y_end = ((ry + rh) < y_lim) ? (ry + rh) : y_lim;
    int x_start = (rx > ctx->reg_x0) ? rx : ctx->reg_x0;
    int x_lim = ctx->reg_x0 + ctx->reg_w;
    int x_end = ((rx + rw) < x_lim) ? (rx + rw) : x_lim;
    for (int y = y_start; y < y_end; ++y) {
        uint16_t *row = &ctx->buf[(y - ctx->strip_y0) * ctx->reg_w];
        for (int x = x_start; x < x_end; ++x) {
            row[x - ctx->reg_x0] = col;
        }
    }
}

static void draw_text_region(const strip_ctx_t *ctx, int x, int y, const char *s,
                             int scale, uint16_t col, int max_x) {
    if (s == NULL) {
        return;
    }
    int cur_x = x;
    for (size_t idx = 0; s[idx] != '\0'; ++idx) {
        if (max_x > 0 && (cur_x + 5 * scale) > max_x) {
            break;
        }
        const uint8_t *cols = glyph_5x7(s[idx]);
        if (cols != NULL) {
            for (int gx = 0; gx < 5; ++gx) {
                uint8_t bits = cols[gx];
                for (int gy = 0; gy < 7; ++gy) {
                    if ((bits & (1u << gy)) != 0) {
                        draw_rect_region(ctx, cur_x + gx * scale, y + gy * scale,
                                         scale, scale, col);
                    }
                }
            }
        }
        cur_x += 6 * scale;
    }
}

/** Draw the 2B-2 Winged Microchip Aviator icon centered at `(cx, cy)` with half-size `sz`. */
static void draw_mascot_2b2(const strip_ctx_t *ctx, int cx, int cy, int sz) {
    int chip_w = (sz * 11) / 10;
    int chip_h = (sz * 13) / 10;
    int chip_x = cx - chip_w / 2;
    int chip_y = cy - chip_h / 2 + 2;

    /* 1. OTA Signal Arcs above chip (scaled proportionally to sz) */
    int dot_s = (sz >= 32) ? 5 : 4;
    draw_rect_region(ctx, cx - dot_s / 2, chip_y - (sz * 28) / 100, dot_s, dot_s, COL_CYAN);
    static const uint8_t s_arcs[2][2] = { { 34, 44 }, { 55, 64 } };
    for (int a = 0; a < 2; ++a) {
        int aw = (sz * (int)s_arcs[a][0]) / 100;
        int ay0 = chip_y - (sz * (int)s_arcs[a][1]) / 100;
        for (int dx = -aw; dx <= aw; ++dx) {
            int ay = ay0 + (dx * dx) / (aw * 2 + 2);
            put_px_region(ctx, cx + dx, ay, COL_CYAN);
            put_px_region(ctx, cx + dx, ay + 1, COL_CYAN);
        }
    }

    /* 2. Symmetrical 3-Feather Swept Golden Wings (scaled to chip_h) */
    int wing_span = (sz * 13) / 10;
    for (int side = -1; side <= 1; side += 2) {
        int anchor_x = (side < 0) ? chip_x : (chip_x + chip_w - 1);
        for (int i = 0; i < wing_span; ++i) {
            int wx = anchor_x + side * i;
            /* Feather 1 (top longest swept blade + bright gold leading edge) */
            int f1_top = chip_y + (chip_h * 16) / 100 - (i * 5) / 10;
            int f1_bot = chip_y + (chip_h * 40) / 100 - (i * 2) / 10;
            if (f1_bot > f1_top) {
                draw_rect_region(ctx, wx, f1_top, 1, 2, COL_GOLD_HI);
                if (f1_bot - f1_top > 2) {
                    draw_rect_region(ctx, wx, f1_top + 2, 1, f1_bot - f1_top - 2, COL_GOLD);
                }
            }
            /* Feather 2 (middle blade) */
            if (i < (wing_span * 80) / 100) {
                int f2_top = chip_y + (chip_h * 46) / 100 - (i * 2) / 10;
                int f2_bot = chip_y + (chip_h * 66) / 100 - (i * 1) / 10;
                if (f2_bot > f2_top) {
                    draw_rect_region(ctx, wx, f2_top, 1, f2_bot - f2_top, COL_GOLD);
                }
            }
            /* Feather 3 (lower blade) */
            if (i < (wing_span * 58) / 100) {
                int f3_top = chip_y + (chip_h * 72) / 100 - (i * 1) / 10;
                int f3_bot = chip_y + (chip_h * 90) / 100;
                if (f3_bot > f3_top) {
                    draw_rect_region(ctx, wx, f3_top, 1, f3_bot - f3_top, COL_GOLD);
                }
            }
        }
    }

    /* 3. Three Chunky Golden Bottom IC Pins */
    int pin_w = (chip_w >= 36) ? 6 : 4;
    int pin_h = (sz * 28) / 100 + 3;
    int gap = chip_w / 4;
    for (int k = -1; k <= 1; ++k) {
        draw_rect_region(ctx, cx + k * gap - pin_w / 2, chip_y + chip_h, pin_w, pin_h, COL_GOLD);
    }

    /* 4. Dark Rounded Silicon Chip Body + Top Bevel */
    draw_rect_region(ctx, chip_x - 1, chip_y - 1, chip_w + 2, chip_h + 2, COL_DARK);
    draw_rect_region(ctx, chip_x, chip_y, chip_w, chip_h, COL_SLATE);
    draw_rect_region(ctx, chip_x + 2, chip_y + 1, chip_w - 4, 2, COL_BEVEL);

    /* 5. Electric-Cyan Wrap-Around Aviator Goggles + White Diagonal Shine */
    int gog_w = chip_w + 6;
    int gog_h = (chip_h * 38) / 100;
    int gog_x = cx - gog_w / 2;
    int gog_y = chip_y + (chip_h * 20) / 100;
    draw_rect_region(ctx, gog_x, gog_y, gog_w, gog_h, COL_DARK);
    draw_rect_region(ctx, gog_x + 2, gog_y + 2, gog_w - 4, gog_h - 4, COL_CYAN);
    /* Nose bridge notch */
    draw_rect_region(ctx, cx - 2, gog_y + gog_h - 4, 5, 4, COL_DARK);
    /* Crisp diagonal white specular slash on left lens */
    for (int dy = 2; dy < gog_h - 2; ++dy) {
        int sx = gog_x + 6 + (gog_h - dy) / 2;
        draw_rect_region(ctx, sx, gog_y + dy, 2, 1, COL_WHITE);
    }

    /* 6. Confident Aviator Smirk */
    int sm_y = gog_y + gog_h + (chip_h * 14) / 100;
    int sm_half = (chip_w * 28) / 100;
    for (int dx = -sm_half; dx <= sm_half + 1; ++dx) {
        int curve = (dx * dx) / (sm_half * 2 + 4) - dx / 4;
        draw_rect_region(ctx, cx + dx, sm_y + 2 - curve, 1, 2, COL_WHITE);
    }
}

void hal_boot_splash_render(const hal_display_ops_t *disp, const char *board_label,
                            const char *version_str) {
    if (disp == NULL || disp->width == 0 || disp->height == 0 || disp->width > MAX_W) {
        return;
    }

    int w = disp->width;
    int h = disp->height;
    int alloc_h = (h < STRIP_H) ? h : STRIP_H;
    uint16_t *strip = (uint16_t *)heap_caps_malloc(
        (size_t)w * (size_t)alloc_h * sizeof(uint16_t), MALLOC_CAP_8BIT);
    if (strip == NULL) {
        return;
    }

    bool landscape_wide = (w >= 220 && h <= 160); /* e.g., Cardputer ADV 240x135 */
    strip_ctx_t ctx = { .buf = strip, .reg_w = w, .reg_x0 = 0, .strip_y0 = 0, .strip_h = 0 };

    for (int y0 = 0; y0 < h; y0 += STRIP_H) {
        int sh = ((y0 + STRIP_H) <= h) ? STRIP_H : (h - y0);
        ctx.strip_y0 = y0;
        ctx.strip_h = sh;
        for (int i = 0; i < w * sh; ++i) {
            strip[i] = COL_BG;
        }

        if (h <= 72) {
            /* Compact monochrome OLED layout (`128x64` Heltec V3 & `72x40` C3 OLED) */
            if (w >= 110) {
                draw_mascot_2b2(&ctx, 24, 22, 13);
                draw_text_region(&ctx, 48, 8, "PYLOTOS", 1, COL_WHITE, w - 2);
                draw_text_region(&ctx, 48, 20, board_label ? board_label : "OLED", 1, COL_CYAN,
                                 w - 2);
                draw_rect_region(&ctx, 2, 39, w - 4, 1, COL_WHITE);
            } else {
                draw_text_region(&ctx, 4, 3, "PYLOTOS", 1, COL_WHITE, w - 2);
                draw_text_region(&ctx, 4, 13, board_label ? board_label : "C3", 1, COL_CYAN,
                                 w - 2);
            }
        } else if (landscape_wide) {
            /* Clean non-overlapping split: mascot x=5..105 (cx=55, sz=27), text x=118..234 */
            draw_mascot_2b2(&ctx, 55, h / 2 + 6, 27);
            draw_text_region(&ctx, 118, 16, "PYLOT", 2, COL_WHITE, w - 4);
            draw_text_region(&ctx, 118 + 5 * 12, 16, "OS", 2, COL_GOLD, w - 4);
            draw_text_region(&ctx, 118, 38, board_label ? board_label : "ESP32 OS", 1,
                             COL_CYAN, w - 4);
            draw_text_region(&ctx, 118, 50, version_str ? version_str : "0.1.0", 1, COL_MUTED,
                             w - 2);
            draw_rect_region(&ctx, 118, 63, w - 124, 1, COL_BEVEL);
        } else {
            /* Big centered vertical 2B-2 hero leaving bottom strip for live POST */
            int sz = (h >= 220) ? 42 : 24;
            int icon_cy = (h >= 220) ? (h / 2 - 36) : (h / 2 - 20);
            draw_mascot_2b2(&ctx, w / 2, icon_cy, sz);

            int scale = (w >= 200) ? 2 : 1;
            int title_w = 7 * 6 * scale;
            int tx = (w - title_w) / 2;
            int ty = icon_cy + sz + 14;
            draw_text_region(&ctx, tx, ty, "PYLOT", scale, COL_WHITE, w - 2);
            draw_text_region(&ctx, tx + 5 * 6 * scale, ty, "OS", scale, COL_GOLD, w - 2);

            if (board_label != NULL && h >= 180) {
                int bl_w = (int)strlen(board_label) * 6;
                draw_text_region(&ctx, (w - bl_w) / 2, ty + 8 * scale + 5, board_label, 1,
                                 COL_CYAN, w - 4);
            }
        }

        (void)hal_panel_blit_rgb565_le(0, y0, w, sh, strip);
    }

    heap_caps_free(strip);
    hal_boot_splash_progress(disp, "BOOTING", "INIT HAL", 12, true);
}

void hal_boot_splash_progress(const hal_display_ops_t *disp, const char *step_label,
                              const char *detail_label, uint8_t pct, bool ok) {
    if (disp == NULL || disp->width == 0 || disp->height == 0 || disp->width > MAX_W) {
        return;
    }
    if (pct > 100) {
        pct = 100;
    }

    int w = disp->width;
    int h = disp->height;
    bool landscape_wide = (w >= 220 && h <= 160);

    int rx = landscape_wide ? 118 : (h <= 72 ? 2 : 8);
    int ry = landscape_wide ? 70 : (h >= 180 ? (h - 48) : (h <= 72 ? (h - 19) : (h - 30)));
    int rw = landscape_wide ? (w - 124) : (h <= 72 ? (w - 4) : (w - 16));
    int rh = h - ry - (h <= 72 ? 1 : 4);
    if (rw <= 16 || rh <= 12 || rw > MAX_W) {
        return;
    }

    int alloc_h = (rh < STRIP_H) ? rh : STRIP_H;
    uint16_t *strip = (uint16_t *)heap_caps_malloc(
        (size_t)rw * (size_t)alloc_h * sizeof(uint16_t), MALLOC_CAP_8BIT);
    if (strip == NULL) {
        return;
    }

    char pct_buf[8];
    snprintf(pct_buf, sizeof(pct_buf), "%u%%", (unsigned)pct);
    uint16_t accent = ok ? COL_GREEN : COL_GOLD_HI;
    uint16_t bar_col = ok ? COL_CYAN : COL_GOLD;
    strip_ctx_t ctx = { .buf = strip, .reg_w = rw, .reg_x0 = rx, .strip_y0 = 0, .strip_h = 0 };

    for (int y0 = ry; y0 < ry + rh; y0 += STRIP_H) {
        int sh = ((y0 + STRIP_H) <= (ry + rh)) ? STRIP_H : ((ry + rh) - y0);
        ctx.strip_y0 = y0;
        ctx.strip_h = sh;
        for (int i = 0; i < rw * sh; ++i) {
            strip[i] = COL_BG;
        }

        if (landscape_wide || h >= 180) {
            draw_text_region(&ctx, rx, ry + 2, step_label ? step_label : "SELF-TEST", 1,
                             COL_WHITE, rx + rw - 26);
            draw_text_region(&ctx, rx + rw - (int)strlen(pct_buf) * 6, ry + 2, pct_buf, 1,
                             COL_MUTED, rx + rw);
            draw_text_region(&ctx, rx, ry + 15, detail_label ? detail_label : "", 1, accent,
                             rx + rw);

            int bar_y = ry + 30;
            int bar_h = 10;
            draw_rect_region(&ctx, rx, bar_y, rw, bar_h, COL_BEVEL);
            draw_rect_region(&ctx, rx + 1, bar_y + 1, rw - 2, bar_h - 2, COL_SLATE);
            int fill_w = ((rw - 2) * pct) / 100;
            if (fill_w > 0) {
                draw_rect_region(&ctx, rx + 1, bar_y + 1, fill_w, bar_h - 2, bar_col);
            }
        } else {
            /* Ultra-compact 128x128 bottom bar */
            draw_text_region(&ctx, rx, ry + 1, step_label ? step_label : "POST", 1, accent,
                             rx + rw);
            int bar_y = ry + 12;
            draw_rect_region(&ctx, rx, bar_y, rw, 7, COL_SLATE);
            int fill_w = (rw * pct) / 100;
            if (fill_w > 0) {
                draw_rect_region(&ctx, rx, bar_y, fill_w, 7, bar_col);
            }
        }

        (void)hal_panel_blit_rgb565_le(rx, y0, rw, sh, strip);
    }

    heap_caps_free(strip);
}

#else /* PYLOTOS_MOD_DISPLAY_UI == 0 */

void hal_boot_splash_render(const hal_display_ops_t *disp, const char *board_name,
                            const char *version_str) {
    (void)disp;
    (void)board_name;
    (void)version_str;
}

void hal_boot_splash_progress(const hal_display_ops_t *disp, const char *step_label,
                              const char *detail_label, uint8_t pct, bool ok) {
    (void)disp;
    (void)step_label;
    (void)detail_label;
    (void)pct;
    (void)ok;
}

#endif /* PYLOTOS_MOD_DISPLAY_UI */
