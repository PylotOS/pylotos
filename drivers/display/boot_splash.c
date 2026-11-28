/**
 * @file boot_splash.c
 * @brief Zero-heap C boot splash renderer drawing the PylotOS 2B-2 Winged Microchip Aviator.
 *
 * Renders directly in 16-row scanline strips so it requires zero dynamic heap allocation,
 * runs in `< 60 ms` during `hal_board_init()`, and adapts cleanly across all PylotOS
 * display resolutions (`240x135` Cardputer ADV, `320x240` Core2/CoreS3, `128x128` AtomS3,
 * `135x240` StickC Plus2, and `240x240` Dial).
 */

#include "hal_panel_cfg.h"

#include <string.h>

/* Official PylotOS 2B-2 RGB565 Brand Tokens (docs/assets/brand/BRAND.md) */
#define COL_BG       0x0884u /* #0B1120 Deep Midnight */
#define COL_DARK     0x0842u /* #0F172A Chip Outline */
#define COL_SLATE    0x1947u /* #1E293B Silicon Slate */
#define COL_BEVEL    0x320Au /* #334155 Bevel Slate */
#define COL_CYAN     0x3DFFu /* #38BDF8 Aviator Cyan */
#define COL_GOLD     0xF4E1u /* #F59E0B Pin Amber */
#define COL_GOLD_HI  0xFDE4u /* #FBBF24 Wing Highlight */
#define COL_WHITE    0xFFDFu /* #F8FAFC Cloud White */
#define COL_MUTED    0x94B2u /* #94A3B8 Muted Label */

#define STRIP_H      16
#define MAX_W        320

static uint16_t s_strip[MAX_W * STRIP_H];

/* Compact 5x7 uppercase + digit + symbol bitmap font (columns packed LSB=top) */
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
        case 'K': out[0]=0x7F; out[1]=0x08; out[2]=0x14; out[3]=0x22; out[4]=0x41; break;
        case 'L': out[0]=0x7F; out[1]=0x40; out[2]=0x40; out[3]=0x40; out[4]=0x40; break;
        case 'M': out[0]=0x7F; out[1]=0x02; out[2]=0x0C; out[3]=0x02; out[4]=0x7F; break;
        case 'N': out[0]=0x7F; out[1]=0x04; out[2]=0x08; out[3]=0x10; out[4]=0x7F; break;
        case 'O': out[0]=0x3E; out[1]=0x41; out[2]=0x41; out[3]=0x41; out[4]=0x3E; break;
        case 'P': out[0]=0x7F; out[1]=0x09; out[2]=0x09; out[3]=0x09; out[4]=0x06; break;
        case 'R': out[0]=0x7F; out[1]=0x09; out[2]=0x19; out[3]=0x29; out[4]=0x46; break;
        case 'S': out[0]=0x46; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x31; break;
        case 'T': out[0]=0x01; out[1]=0x01; out[2]=0x7F; out[3]=0x01; out[4]=0x01; break;
        case 'U': out[0]=0x3F; out[1]=0x40; out[2]=0x40; out[3]=0x40; out[4]=0x3F; break;
        case 'V': out[0]=0x1F; out[1]=0x20; out[2]=0x40; out[3]=0x20; out[4]=0x1F; break;
        case 'W': out[0]=0x3F; out[1]=0x40; out[2]=0x38; out[3]=0x40; out[4]=0x3F; break;
        case 'X': out[0]=0x63; out[1]=0x14; out[2]=0x08; out[3]=0x14; out[4]=0x63; break;
        case 'Y': out[0]=0x07; out[1]=0x08; out[2]=0x70; out[3]=0x08; out[4]=0x07; break;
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
        case '-': out[0]=0x08; out[1]=0x08; out[2]=0x08; out[3]=0x08; out[4]=0x08; break;
        case '+': out[0]=0x08; out[1]=0x08; out[2]=0x3E; out[3]=0x08; out[4]=0x08; break;
        default: break;
    }
}

static inline void put_px(int w, int strip_y0, int x, int y, uint16_t col) {
    if (x >= 0 && x < w && y >= strip_y0 && y < strip_y0 + STRIP_H) {
        s_strip[(y - strip_y0) * w + x] = col;
    }
}

static void draw_rect(int scr_w, int strip_y0, int rx, int ry, int rw, int rh, uint16_t col) {
    int y_start = (ry > strip_y0) ? ry : strip_y0;
    int y_end = ((ry + rh) < (strip_y0 + STRIP_H)) ? (ry + rh) : (strip_y0 + STRIP_H);
    int x_start = (rx > 0) ? rx : 0;
    int x_end = ((rx + rw) < scr_w) ? (rx + rw) : scr_w;
    for (int y = y_start; y < y_end; ++y) {
        uint16_t *row = &s_strip[(y - strip_y0) * scr_w];
        for (int x = x_start; x < x_end; ++x) {
            row[x] = col;
        }
    }
}

static void draw_text(int scr_w, int strip_y0, int x, int y, const char *s, int scale,
                      uint16_t col) {
    if (s == NULL) {
        return;
    }
    int cur_x = x;
    for (size_t idx = 0; s[idx] != '\0'; ++idx) {
        uint8_t cols[5];
        glyph_5x7(s[idx], cols);
        for (int gx = 0; gx < 5; ++gx) {
            uint8_t bits = cols[gx];
            for (int gy = 0; gy < 7; ++gy) {
                if ((bits & (1u << gy)) != 0) {
                    draw_rect(scr_w, strip_y0, cur_x + gx * scale, y + gy * scale, scale, scale,
                              col);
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
    int chip_y = cy - chip_h / 2 + 4;

    /* 1. OTA Signal Arcs above chip */
    draw_rect(scr_w, strip_y0, cx - 2, chip_y - 10, 5, 5, COL_CYAN);
    for (int dx = -12; dx <= 12; ++dx) {
        int dy1 = (dx * dx) / 26;
        put_px(scr_w, strip_y0, cx + dx, chip_y - 16 + dy1, COL_CYAN);
        put_px(scr_w, strip_y0, cx + dx, chip_y - 15 + dy1, COL_CYAN);
    }
    for (int dx = -20; dx <= 20; ++dx) {
        int dy2 = (dx * dx) / 42;
        put_px(scr_w, strip_y0, cx + dx, chip_y - 23 + dy2, COL_CYAN);
        put_px(scr_w, strip_y0, cx + dx, chip_y - 22 + dy2, COL_CYAN);
    }

    /* 2. Symmetrical 3-Feather Swept Golden Wings */
    int wing_span = (sz * 11) / 8;
    for (int side = -1; side <= 1; side += 2) {
        int anchor_x = (side < 0) ? chip_x : (chip_x + chip_w - 1);
        for (int i = 0; i < wing_span; ++i) {
            int wx = anchor_x + side * i;
            /* Feather 1 (top longest swept blade + bright gold leading edge) */
            int f1_top = chip_y + 8 - (i * 6) / 10;
            int f1_bot = chip_y + 18 - (i * 3) / 10;
            if (f1_bot > f1_top) {
                draw_rect(scr_w, strip_y0, wx, f1_top, 1, 2, COL_GOLD_HI);
                draw_rect(scr_w, strip_y0, wx, f1_top + 2, 1, f1_bot - f1_top - 2, COL_GOLD);
            }
            /* Feather 2 (middle blade) */
            if (i < (wing_span * 8) / 10) {
                int f2_top = chip_y + 21 - (i * 3) / 10;
                int f2_bot = chip_y + 29 - (i * 1) / 10;
                if (f2_bot > f2_top) {
                    draw_rect(scr_w, strip_y0, wx, f2_top, 1, f2_bot - f2_top, COL_GOLD);
                }
            }
            /* Feather 3 (lower blade) */
            if (i < (wing_span * 6) / 10) {
                int f3_top = chip_y + 32 - (i * 1) / 10;
                int f3_bot = chip_y + 39;
                if (f3_bot > f3_top) {
                    draw_rect(scr_w, strip_y0, wx, f3_top, 1, f3_bot - f3_top, COL_GOLD);
                }
            }
        }
    }

    /* 3. Three Chunky Golden Bottom IC Pins */
    int pin_w = (chip_w >= 40) ? 6 : 4;
    int pin_h = (sz * 3) / 10 + 4;
    int gap = chip_w / 4;
    draw_rect(scr_w, strip_y0, cx - gap - pin_w / 2, chip_y + chip_h, pin_w, pin_h, COL_GOLD);
    draw_rect(scr_w, strip_y0, cx - pin_w / 2,       chip_y + chip_h, pin_w, pin_h, COL_GOLD);
    draw_rect(scr_w, strip_y0, cx + gap - pin_w / 2, chip_y + chip_h, pin_w, pin_h, COL_GOLD);

    /* 4. Dark Rounded Silicon Chip Body + Top Bevel */
    draw_rect(scr_w, strip_y0, chip_x - 1, chip_y - 1, chip_w + 2, chip_h + 2, COL_DARK);
    draw_rect(scr_w, strip_y0, chip_x, chip_y, chip_w, chip_h, COL_SLATE);
    draw_rect(scr_w, strip_y0, chip_x + 2, chip_y + 1, chip_w - 4, 3, COL_BEVEL);

    /* 5. Electric-Cyan Wrap-Around Aviator Goggles + White Diagonal Shine */
    int gog_w = chip_w + 6;
    int gog_h = (chip_h * 38) / 100;
    int gog_x = cx - gog_w / 2;
    int gog_y = chip_y + (chip_h * 22) / 100;
    draw_rect(scr_w, strip_y0, gog_x, gog_y, gog_w, gog_h, COL_DARK);
    draw_rect(scr_w, strip_y0, gog_x + 2, gog_y + 2, gog_w - 4, gog_h - 4, COL_CYAN);
    /* Nose bridge notch */
    draw_rect(scr_w, strip_y0, cx - 3, gog_y + gog_h - 5, 6, 5, COL_DARK);
    /* Crisp diagonal white specular slash on left lens */
    for (int dy = 2; dy < gog_h - 2; ++dy) {
        int sx = gog_x + 8 + (gog_h - dy) / 2;
        draw_rect(scr_w, strip_y0, sx, gog_y + dy, 3, 1, COL_WHITE);
    }

    /* 6. Confident Aviator Smirk */
    int sm_y = gog_y + gog_h + (chip_h * 14) / 100;
    for (int dx = -8; dx <= 10; ++dx) {
        int curve = (dx * dx) / 24 - dx / 5;
        draw_rect(scr_w, strip_y0, cx + dx, sm_y + 3 - curve, 1, 2, COL_WHITE);
    }
}

void hal_boot_splash_render(const hal_display_ops_t *disp, const char *board_label,
                            const char *version_str) {
    if (disp == NULL || disp->width == 0 || disp->height == 0 || disp-> width > MAX_W) {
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

        if (landscape_wide) {
            /* Horizontal split hero for 240x135 widescreen (Cardputer ADV) */
            draw_mascot_2b2(w, y0, 62, h / 2 + 2, 34);
            draw_text(w, y0, 118, 38, "PYLOT", 2, COL_WHITE);
            draw_text(w, y0, 118 + 5 * 12, 38, "OS", 2, COL_GOLD);
            draw_text(w, y0, 118, 62, board_label ? board_label : "ESP32 OS", 1, COL_CYAN);
            draw_text(w, y0, 118, 76, version_str ? version_str : "0.1.0", 1, COL_MUTED);
            /* Subtle boot progress track */
            draw_rect(w, y0, 118, 96, 102, 4, COL_SLATE);
            draw_rect(w, y0, 118, 96, 36, 4, COL_CYAN);
        } else {
            /* Centered vertical hero for 320x240, 240x240, 135x240, 128x128 */
            int sz = (h >= 220) ? 40 : 26;
            int icon_cy = (h >= 220) ? (h / 2 - 28) : (h / 2 - 18);
            draw_mascot_2b2(w, y0, w / 2, icon_cy, sz);

            int scale = (w >= 200) ? 2 : 1;
            int title_w = 7 * 6 * scale;
            int tx = (w - title_w) / 2;
            int ty = icon_cy + sz + 14;
            draw_text(w, y0, tx, ty, "PYLOT", scale, COL_WHITE);
            draw_text(w, y0, tx + 5 * 6 * scale, ty, "OS", scale, COL_GOLD);

            if (board_label != NULL && h >= 160) {
                int bl_w = (int)strlen(board_label) * 6;
                draw_text(w, y0, (w - bl_w) / 2, ty + 8 * scale + 6, board_label, 1, COL_CYAN);
            }
        }

        (void)hal_panel_blit_rgb565_le(0, y0, w, sh, s_strip);
    }
}
