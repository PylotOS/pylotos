/**
 * @file boot_splash.c
 * @brief Zero-heap C boot splash & live POST progress renderer for PylotOS 2B-2 Aviator.
 *
 * Renders directly in 16-row scanline strips with zero dynamic heap allocation.
 * `hal_boot_splash_render()` draws the full-screen big 2B-2 Winged Microchip Aviator
 * logo immediately during `hal_board_init()`, and `hal_boot_splash_progress()` updates
 * ONLY the compact self-test status/progress region so the large logo stays continuously
 * visible without flicker throughout the entire 7-stage Power-On Self-Test!
 */

#include "hal_panel_cfg.h"

#include <stdio.h>
#include <string.h>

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

static uint16_t s_strip[MAX_W * STRIP_H];

/* Complete 5x7 uppercase + digit + punctuation bitmap font (columns packed LSB=top) */
static void glyph_5x7(char c, uint8_t out[5]) {
    memset(out, 0, 5);
    if (c >= 'a' && c <= 'z') {
        c = (char)(c - 32);
    }
    switch (c) {
        case 'A': out[0]=0x7E; out[1]=0x11; out[2]=0x11; out[3]=0x11; out[4]=0x7E; break;
        case 'B': out[0]=0x7F; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x36; break;
        case 'C': out[0]=0x3E; out[1]=0x41; out[2]=0x41; out[3]=0x41; out[4]=0x22; break;
        case 'D': out[0]=0x7F; out[1]=0x41; out[2]=0x41; out[3]=0x22; out[4]=0x1C; break;
        case 'E': out[0]=0x7F; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x41; break;
        case 'F': out[0]=0x7F; out[1]=0x09; out[2]=0x09; out[3]=0x09; out[4]=0x01; break;
        case 'G': out[0]=0x3E; out[1]=0x41; out[2]=0x49; out[3]=0x49; out[4]=0x7A; break;
        case 'H': out[0]=0x7F; out[1]=0x08; out[2]=0x08; out[3]=0x08; out[4]=0x7F; break;
        case 'I': out[0]=0x00; out[1]=0x41; out[2]=0x7F; out[3]=0x41; out[4]=0x00; break;
        case 'J': out[0]=0x20; out[1]=0x40; out[2]=0x41; out[3]=0x3F; out[4]=0x01; break;
        case 'K': out[0]=0x7F; out[1]=0x08; out[2]=0x14; out[3]=0x22; out[4]=0x41; break;
        case 'L': out[0]=0x7F; out[1]=0x40; out[2]=0x40; out[3]=0x40; out[4]=0x40; break;
        case 'M': out[0]=0x7F; out[1]=0x02; out[2]=0x0C; out[3]=0x02; out[4]=0x7F; break;
        case 'N': out[0]=0x7F; out[1]=0x04; out[2]=0x08; out[3]=0x10; out[4]=0x7F; break;
        case 'O': out[0]=0x3E; out[1]=0x41; out[2]=0x41; out[3]=0x41; out[4]=0x3E; break;
        case 'P': out[0]=0x7F; out[1]=0x09; out[2]=0x09; out[3]=0x09; out[4]=0x06; break;
        case 'Q': out[0]=0x3E; out[1]=0x41; out[2]=0x51; out[3]=0x21; out[4]=0x5E; break;
        case 'R': out[0]=0x7F; out[1]=0x09; out[2]=0x19; out[3]=0x29; out[4]=0x46; break;
        case 'S': out[0]=0x46; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x31; break;
        case 'T': out[0]=0x01; out[1]=0x01; out[2]=0x7F; out[3]=0x01; out[4]=0x01; break;
        case 'U': out[0]=0x3F; out[1]=0x40; out[2]=0x40; out[3]=0x40; out[4]=0x3F; break;
        case 'V': out[0]=0x1F; out[1]=0x20; out[2]=0x40; out[3]=0x20; out[4]=0x1F; break;
        case 'W': out[0]=0x3F; out[1]=0x40; out[2]=0x38; out[3]=0x40; out[4]=0x3F; break;
        case 'X': out[0]=0x63; out[1]=0x14; out[2]=0x08; out[3]=0x14; out[4]=0x63; break;
        case 'Y': out[0]=0x07; out[1]=0x08; out[2]=0x70; out[3]=0x08; out[4]=0x07; break;
        case 'Z': out[0]=0x61; out[1]=0x51; out[2]=0x49; out[3]=0x45; out[4]=0x43; break;
        case '0': out[0]=0x3E; out[1]=0x51; out[2]=0x49; out[3]=0x45; out[4]=0x3E; break;
        case '1': out[0]=0x00; out[1]=0x42; out[2]=0x7F; out[3]=0x40; out[4]=0x00; break;
        case '2': out[0]=0x42; out[1]=0x61; out[2]=0x51; out[3]=0x49; out[4]=0x46; break;
        case '3': out[0]=0x21; out[1]=0x41; out[2]=0x45; out[3]=0x4B; out[4]=0x31; break;
        case '4': out[0]=0x18; out[1]=0x14; out[2]=0x12; out[3]=0x7F; out[4]=0x10; break;
        case '5': out[0]=0x27; out[1]=0x45; out[2]=0x45; out[3]=0x45; out[4]=0x39; break;
        case '6': out[0]=0x3C; out[1]=0x4A; out[2]=0x49; out[3]=0x49; out[4]=0x30; break;
        case '7': out[0]=0x01; out[1]=0x71; out[2]=0x09; out[3]=0x05; out[4]=0x03; break;
        case '8': out[0]=0x36; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x36; break;
        case '9': out[0]=0x06; out[1]=0x49; out[2]=0x49; out[3]=0x29; out[4]=0x1E; break;
        case '.': out[0]=0x00; out[1]=0x60; out[2]=0x60; out[3]=0x00; out[4]=0x00; break;
        case ',': out[0]=0x00; out[1]=0x50; out[2]=0x30; out[3]=0x00; out[4]=0x00; break;
        case ':': out[0]=0x00; out[1]=0x36; out[2]=0x36; out[3]=0x00; out[4]=0x00; break;
        case '-': out[0]=0x08; out[1]=0x08; out[2]=0x08; out[3]=0x08; out[4]=0x08; break;
        case '_': out[0]=0x40; out[1]=0x40; out[2]=0x40; out[3]=0x40; out[4]=0x40; break;
        case '+': out[0]=0x08; out[1]=0x08; out[2]=0x3E; out[3]=0x08; out[4]=0x08; break;
        case '/': out[0]=0x20; out[1]=0x10; out[2]=0x08; out[3]=0x04; out[4]=0x02; break;
        case '%': out[0]=0x23; out[1]=0x13; out[2]=0x08; out[3]=0x64; out[4]=0x62; break;
        case '!': out[0]=0x00; out[1]=0x00; out[2]=0x5F; out[3]=0x00; out[4]=0x00; break;
        case '(': out[0]=0x00; out[1]=0x1C; out[2]=0x22; out[3]=0x41; out[4]=0x00; break;
        case ')': out[0]=0x00; out[1]=0x41; out[2]=0x22; out[3]=0x1C; out[4]=0x00; break;
        case '&': out[0]=0x36; out[1]=0x49; out[2]=0x55; out[3]=0x22; out[4]=0x50; break;
        default: break;
    }
}

static inline void put_px_region(int reg_w, int reg_x0, int strip_y0, int x, int y, uint16_t col) {
    int lx = x - reg_x0;
    if (lx >= 0 && lx < reg_w && y >= strip_y0 && y < strip_y0 + STRIP_H) {
        s_strip[(y - strip_y0) * reg_w + lx] = col;
    }
}

static void draw_rect_region(int reg_w, int reg_x0, int strip_y0, int rx, int ry, int rw, int rh,
                             uint16_t col) {
    int y_start = (ry > strip_y0) ? ry : strip_y0;
    int y_end = ((ry + rh) < (strip_y0 + STRIP_H)) ? (ry + rh) : (strip_y0 + STRIP_H);
    int x_start = (rx > reg_x0) ? rx : reg_x0;
    int x_end = ((rx + rw) < (reg_x0 + reg_w)) ? (rx + rw) : (reg_x0 + reg_w);
    for (int y = y_start; y < y_end; ++y) {
        uint16_t *row = &s_strip[(y - strip_y0) * reg_w];
        for (int x = x_start; x < x_end; ++x) {
            row[x - reg_x0] = col;
        }
    }
}

static void draw_text_region(int reg_w, int reg_x0, int strip_y0, int x, int y, const char *s,
                             int scale, uint16_t col, int max_x) {
    if (s == NULL) {
        return;
    }
    int cur_x = x;
    for (size_t idx = 0; s[idx] != '\0'; ++idx) {
        if (max_x > 0 && (cur_x + 5 * scale) > max_x) {
            break;
        }
        uint8_t cols[5];
        glyph_5x7(s[idx], cols);
        for (int gx = 0; gx < 5; ++gx) {
            uint8_t bits = cols[gx];
            for (int gy = 0; gy < 7; ++gy) {
                if ((bits & (1u << gy)) != 0) {
                    draw_rect_region(reg_w, reg_x0, strip_y0, cur_x + gx * scale,
                                     y + gy * scale, scale, scale, col);
                }
            }
        }
        cur_x += 6 * scale;
    }
}

/** Draw the 2B-2 Winged Microchip Aviator icon centered at `(cx, cy)` with half-size `sz`. */
static void draw_mascot_2b2(int scr_w, int strip_y0, int cx, int cy, int sz) {
    int chip_w = (sz * 11) / 10;
    int chip_h = (sz * 13) / 10;
    int chip_x = cx - chip_w / 2;
    int chip_y = cy - chip_h / 2 + 2;

    /* 1. OTA Signal Arcs above chip (scaled proportionally to sz) */
    int dot_s = (sz >= 32) ? 5 : 4;
    int arc1_w = (sz * 34) / 100;
    int arc2_w = (sz * 55) / 100;
    draw_rect_region(scr_w, 0, strip_y0, cx - dot_s / 2, chip_y - (sz * 28) / 100, dot_s, dot_s,
                     COL_CYAN);
    for (int dx = -arc1_w; dx <= arc1_w; ++dx) {
        int dy1 = (dx * dx) / (arc1_w * 2 + 2);
        int ay = chip_y - (sz * 44) / 100 + dy1;
        put_px_region(scr_w, 0, strip_y0, cx + dx, ay, COL_CYAN);
        put_px_region(scr_w, 0, strip_y0, cx + dx, ay + 1, COL_CYAN);
    }
    for (int dx = -arc2_w; dx <= arc2_w; ++dx) {
        int dy2 = (dx * dx) / (arc2_w * 2 + 2);
        int ay = chip_y - (sz * 64) / 100 + dy2;
        put_px_region(scr_w, 0, strip_y0, cx + dx, ay, COL_CYAN);
        put_px_region(scr_w, 0, strip_y0, cx + dx, ay + 1, COL_CYAN);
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
                draw_rect_region(scr_w, 0, strip_y0, wx, f1_top, 1, 2, COL_GOLD_HI);
                if (f1_bot - f1_top > 2) {
                    draw_rect_region(scr_w, 0, strip_y0, wx, f1_top + 2, 1, f1_bot - f1_top - 2,
                                     COL_GOLD);
                }
            }
            /* Feather 2 (middle blade) */
            if (i < (wing_span * 80) / 100) {
                int f2_top = chip_y + (chip_h * 46) / 100 - (i * 2) / 10;
                int f2_bot = chip_y + (chip_h * 66) / 100 - (i * 1) / 10;
                if (f2_bot > f2_top) {
                    draw_rect_region(scr_w, 0, strip_y0, wx, f2_top, 1, f2_bot - f2_top, COL_GOLD);
                }
            }
            /* Feather 3 (lower blade) */
            if (i < (wing_span * 58) / 100) {
                int f3_top = chip_y + (chip_h * 72) / 100 - (i * 1) / 10;
                int f3_bot = chip_y + (chip_h * 90) / 100;
                if (f3_bot > f3_top) {
                    draw_rect_region(scr_w, 0, strip_y0, wx, f3_top, 1, f3_bot - f3_top, COL_GOLD);
                }
            }
        }
    }

    /* 3. Three Chunky Golden Bottom IC Pins */
    int pin_w = (chip_w >= 36) ? 6 : 4;
    int pin_h = (sz * 28) / 100 + 3;
    int gap = chip_w / 4;
    draw_rect_region(scr_w, 0, strip_y0, cx - gap - pin_w / 2, chip_y + chip_h, pin_w, pin_h,
                     COL_GOLD);
    draw_rect_region(scr_w, 0, strip_y0, cx - pin_w / 2, chip_y + chip_h, pin_w, pin_h, COL_GOLD);
    draw_rect_region(scr_w, 0, strip_y0, cx + gap - pin_w / 2, chip_y + chip_h, pin_w, pin_h,
                     COL_GOLD);

    /* 4. Dark Rounded Silicon Chip Body + Top Bevel */
    draw_rect_region(scr_w, 0, strip_y0, chip_x - 1, chip_y - 1, chip_w + 2, chip_h + 2, COL_DARK);
    draw_rect_region(scr_w, 0, strip_y0, chip_x, chip_y, chip_w, chip_h, COL_SLATE);
    draw_rect_region(scr_w, 0, strip_y0, chip_x + 2, chip_y + 1, chip_w - 4, 2, COL_BEVEL);

    /* 5. Electric-Cyan Wrap-Around Aviator Goggles + White Diagonal Shine */
    int gog_w = chip_w + 6;
    int gog_h = (chip_h * 38) / 100;
    int gog_x = cx - gog_w / 2;
    int gog_y = chip_y + (chip_h * 20) / 100;
    draw_rect_region(scr_w, 0, strip_y0, gog_x, gog_y, gog_w, gog_h, COL_DARK);
    draw_rect_region(scr_w, 0, strip_y0, gog_x + 2, gog_y + 2, gog_w - 4, gog_h - 4, COL_CYAN);
    /* Nose bridge notch */
    draw_rect_region(scr_w, 0, strip_y0, cx - 2, gog_y + gog_h - 4, 5, 4, COL_DARK);
    /* Crisp diagonal white specular slash on left lens */
    for (int dy = 2; dy < gog_h - 2; ++dy) {
        int sx = gog_x + 6 + (gog_h - dy) / 2;
        draw_rect_region(scr_w, 0, strip_y0, sx, gog_y + dy, 2, 1, COL_WHITE);
    }

    /* 6. Confident Aviator Smirk */
    int sm_y = gog_y + gog_h + (chip_h * 14) / 100;
    int sm_half = (chip_w * 28) / 100;
    for (int dx = -sm_half; dx <= sm_half + 1; ++dx) {
        int curve = (dx * dx) / (sm_half * 2 + 4) - dx / 4;
        draw_rect_region(scr_w, 0, strip_y0, cx + dx, sm_y + 2 - curve, 1, 2, COL_WHITE);
    }
}

void hal_boot_splash_render(const hal_display_ops_t *disp, const char *board_label,
                            const char *version_str) {
    if (disp == NULL || disp->width == 0 || disp->height == 0 || disp->width > MAX_W) {
        return;
    }

    int w = disp->width;
    int h = disp->height;
    bool landscape_wide = (w >= 220 && h <= 160); /* e.g., Cardputer ADV 240x135 */

    for (int y0 = 0; y0 < h; y0 += STRIP_H) {
        int sh = ((y0 + STRIP_H) <= h) ? STRIP_H : (h - y0);
        for (int i = 0; i < w * sh; ++i) {
            s_strip[i] = COL_BG;
        }

        if (h <= 72) {
            /* Compact monochrome OLED layout (`128x64` Heltec V3 & `72x40` C3 OLED) */
            if (w >= 110) {
                draw_mascot_2b2(w, y0, 24, 22, 13);
                draw_text_region(w, 0, y0, 48, 8, "PYLOTOS", 1, COL_WHITE, w - 2);
                draw_text_region(w, 0, y0, 48, 20, board_label ? board_label : "OLED", 1, COL_CYAN,
                                 w - 2);
                draw_rect_region(w, 0, y0, 2, 39, w - 4, 1, COL_WHITE);
            } else {
                draw_text_region(w, 0, y0, 4, 3, "PYLOTOS", 1, COL_WHITE, w - 2);
                draw_text_region(w, 0, y0, 4, 13, board_label ? board_label : "C3", 1, COL_CYAN,
                                 w - 2);
            }
        } else if (landscape_wide) {
            /* Clean non-overlapping split: mascot x=5..105 (cx=55, sz=27), text x=118..234 */
            draw_mascot_2b2(w, y0, 55, h / 2 + 6, 27);
            draw_text_region(w, 0, y0, 118, 16, "PYLOT", 2, COL_WHITE, w - 4);
            draw_text_region(w, 0, y0, 118 + 5 * 12, 16, "OS", 2, COL_GOLD, w - 4);
            draw_text_region(w, 0, y0, 118, 38, board_label ? board_label : "ESP32 OS", 1,
                             COL_CYAN, w - 4);
            draw_text_region(w, 0, y0, 118, 50, version_str ? version_str : "0.1.0", 1, COL_MUTED,
                             w - 2);
            draw_rect_region(w, 0, y0, 118, 63, w - 124, 1, COL_BEVEL);
        } else {
            /* Big centered vertical 2B-2 hero leaving bottom strip for live POST */
            int sz = (h >= 220) ? 42 : 24;
            int icon_cy = (h >= 220) ? (h / 2 - 36) : (h / 2 - 20);
            draw_mascot_2b2(w, y0, w / 2, icon_cy, sz);

            int scale = (w >= 200) ? 2 : 1;
            int title_w = 7 * 6 * scale;
            int tx = (w - title_w) / 2;
            int ty = icon_cy + sz + 14;
            draw_text_region(w, 0, y0, tx, ty, "PYLOT", scale, COL_WHITE, w - 2);
            draw_text_region(w, 0, y0, tx + 5 * 6 * scale, ty, "OS", scale, COL_GOLD, w - 2);

            if (board_label != NULL && h >= 180) {
                int bl_w = (int)strlen(board_label) * 6;
                draw_text_region(w, 0, y0, (w - bl_w) / 2, ty + 8 * scale + 5, board_label, 1,
                                 COL_CYAN, w - 4);
            }
        }

        (void)hal_panel_blit_rgb565_le(0, y0, w, sh, s_strip);
    }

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

    char pct_buf[8];
    snprintf(pct_buf, sizeof(pct_buf), "%u%%", (unsigned)pct);
    uint16_t accent = ok ? COL_GREEN : COL_GOLD_HI;
    uint16_t bar_col = ok ? COL_CYAN : COL_GOLD;

    for (int y0 = ry; y0 < ry + rh; y0 += STRIP_H) {
        int sh = ((y0 + STRIP_H) <= (ry + rh)) ? STRIP_H : ((ry + rh) - y0);
        for (int i = 0; i < rw * sh; ++i) {
            s_strip[i] = COL_BG;
        }

        if (landscape_wide || h >= 180) {
            draw_text_region(rw, rx, y0, rx, ry + 2, step_label ? step_label : "SELF-TEST", 1,
                             COL_WHITE, rx + rw - 26);
            draw_text_region(rw, rx, y0, rx + rw - (int)strlen(pct_buf) * 6, ry + 2, pct_buf, 1,
                             COL_MUTED, rx + rw);
            draw_text_region(rw, rx, y0, rx, ry + 15, detail_label ? detail_label : "", 1, accent,
                             rx + rw);

            int bar_y = ry + 30;
            int bar_h = 10;
            draw_rect_region(rw, rx, y0, rx, bar_y, rw, bar_h, COL_BEVEL);
            draw_rect_region(rw, rx, y0, rx + 1, bar_y + 1, rw - 2, bar_h - 2, COL_SLATE);
            int fill_w = ((rw - 2) * pct) / 100;
            if (fill_w > 0) {
                draw_rect_region(rw, rx, y0, rx + 1, bar_y + 1, fill_w, bar_h - 2, bar_col);
            }
        } else {
            /* Ultra-compact 128x128 bottom bar */
            draw_text_region(rw, rx, y0, rx, ry + 1, step_label ? step_label : "POST", 1, accent,
                             rx + rw);
            int bar_y = ry + 12;
            draw_rect_region(rw, rx, y0, rx, bar_y, rw, 7, COL_SLATE);
            int fill_w = (rw * pct) / 100;
            if (fill_w > 0) {
                draw_rect_region(rw, rx, y0, rx, bar_y, fill_w, 7, bar_col);
            }
        }

        (void)hal_panel_blit_rgb565_le(rx, y0, rw, sh, s_strip);
    }
}
