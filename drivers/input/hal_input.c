/**
 * @file hal_input.c
 * @brief Unified input HAL: Cardputer ADV `TCA8418`, Cardputer `74HC138`, `FT6336U` touch,
 *        rotary encoder, and active-low GPIO buttons.
 *
 * Implements the hardware-verified M5Stack Cardputer `4x14` (56-key) 3-layer keymap
 * (`Normal`, `Shift`/`CapsLock`, and `Fn` navigation layer) so every key on both the
 * Cardputer ADV (`TCA8418` I2C FIFO) and original Cardputer (`74HC138` matrix) produces
 * identical ASCII characters and navigation keycodes (`UP`, `DOWN`, `LEFT`, `RIGHT`,
 * `ENTER`, `ESC`, `BACKSPACE`, `DEL`, `TAB`).
 */

#include "hal_input.h"

#ifndef PYLOTOS_HAS_KBD_TCA8418
#define PYLOTOS_HAS_KBD_TCA8418 1
#endif
#ifndef PYLOTOS_HAS_KBD_74HC138
#define PYLOTOS_HAS_KBD_74HC138 1
#endif
#ifndef PYLOTOS_HAS_KBD_TDECK
#define PYLOTOS_HAS_KBD_TDECK 1
#endif
#ifndef PYLOTOS_HAS_TOUCH
#define PYLOTOS_HAS_TOUCH 1
#endif
#ifndef PYLOTOS_HAS_TOUCH_XPT2046
#define PYLOTOS_HAS_TOUCH_XPT2046 1
#endif
#ifndef PYLOTOS_HAS_TOUCH_GT911
#define PYLOTOS_HAS_TOUCH_GT911 1
#endif
#ifndef PYLOTOS_HAS_TOUCH_FT_CST
#define PYLOTOS_HAS_TOUCH_FT_CST 1
#endif
#ifndef PYLOTOS_HAS_ENCODER
#define PYLOTOS_HAS_ENCODER 1
#endif
#ifndef PYLOTOS_HAS_TRACKBALL
#define PYLOTOS_HAS_TRACKBALL 1
#endif

#define PYLOTOS_HAS_KBD_MATRIX (PYLOTOS_HAS_KBD_TCA8418 || PYLOTOS_HAS_KBD_74HC138)

#include <string.h>
#include "driver/gpio.h"
#if PYLOTOS_HAS_KBD_74HC138 || (PYLOTOS_HAS_TOUCH && PYLOTOS_HAS_TOUCH_XPT2046)
#include "esp_rom_sys.h"
#endif
#include "esp_timer.h"
#if PYLOTOS_HAS_KBD_TCA8418 || PYLOTOS_HAS_KBD_TDECK || \
    (PYLOTOS_HAS_TOUCH && (PYLOTOS_HAS_TOUCH_GT911 || PYLOTOS_HAS_TOUCH_FT_CST))
#include "hal_bus.h"
#endif
#include "sdkconfig.h"

#if PYLOTOS_HAS_KBD_TCA8418
/* TCA8418 Register Map (`0x34` on Cardputer ADV I2C0) */
#define TCA8418_REG_CFG         0x01
#define TCA8418_REG_INT_STAT    0x02
#define TCA8418_REG_KEY_LCK_EC  0x03
#define TCA8418_REG_KEY_EVENT_A 0x04
#define TCA8418_REG_KP_GPIO_1   0x1D
#define TCA8418_REG_KP_GPIO_2   0x1E
#define TCA8418_REG_KP_GPIO_3   0x1F
#define TCA8418_REG_DEBOUNCE_1  0x29
#define TCA8418_REG_DEBOUNCE_2  0x2A
#define TCA8418_REG_DEBOUNCE_3  0x2B
#endif

#if PYLOTOS_HAS_KBD_MATRIX || PYLOTOS_HAS_KBD_TDECK || PYLOTOS_HAS_TOUCH
#define EVT_QUEUE_SIZE 32
#else
#define EVT_QUEUE_SIZE 8
#endif

#if PYLOTOS_HAS_KBD_MATRIX
/* Special sentinel codes inside the 4x14 keymap table */
#define KM_NONE  0x00
#define KM_BS    0x08
#define KM_TAB   0x09
#define KM_ENTER 0x0D
#define KM_ESC   0x1B
#define KM_DEL   0x7F
#define KM_UP    0x80
#define KM_DOWN  0x81
#define KM_LEFT  0x82
#define KM_RIGHT 0x83
#define KM_FN    0xF0
#define KM_SHIFT 0xF1
#define KM_CTRL  0xF2
#define KM_OPT   0xF3
#define KM_ALT   0xF4

typedef struct {
    uint8_t normal;
    uint8_t shifted;
    uint8_t fn_layer;
} keymap_cell_t;

/* Exact M5Stack Cardputer / Cardputer ADV 4x14 physical matrix layout */
static const keymap_cell_t s_cardputer_map[4][14] = {
    /* Row 0: ` 1 2 3 4 5 6 7 8 9 0 - = Backspace */
    {
        { '`', '~', KM_ESC },   { '1', '!', KM_NONE }, { '2', '@', KM_NONE },
        { '3', '#', KM_NONE },  { '4', '$', KM_NONE }, { '5', '%', KM_NONE },
        { '6', '^', KM_NONE },  { '7', '&', KM_NONE }, { '8', '*', KM_NONE },
        { '9', '(', KM_NONE },  { '0', ')', KM_NONE }, { '-', '_', KM_NONE },
        { '=', '+', KM_NONE },  { KM_BS, KM_BS, KM_DEL },
    },
    /* Row 1: Tab q w e r t y u i o p [ ] \ */
    {
        { KM_TAB, KM_TAB, KM_NONE }, { 'q', 'Q', KM_NONE }, { 'w', 'W', KM_NONE },
        { 'e', 'E', KM_NONE },       { 'r', 'R', KM_NONE }, { 't', 'T', KM_NONE },
        { 'y', 'Y', KM_NONE },       { 'u', 'U', KM_NONE }, { 'i', 'I', KM_NONE },
        { 'o', 'O', KM_NONE },       { 'p', 'P', KM_NONE }, { '[', '{', KM_NONE },
        { ']', '}', KM_NONE },       { '\\', '|', KM_NONE },
    },
    /* Row 2: Fn Shift a s d f g h j k l ; ' Enter */
    {
        { KM_FN, KM_FN, KM_FN },          { KM_SHIFT, KM_SHIFT, KM_NONE },
        { 'a', 'A', KM_NONE },            { 's', 'S', KM_NONE },
        { 'd', 'D', KM_NONE },            { 'f', 'F', KM_NONE },
        { 'g', 'G', KM_NONE },            { 'h', 'H', KM_NONE },
        { 'j', 'J', KM_NONE },            { 'k', 'K', KM_NONE },
        { 'l', 'L', KM_NONE },            { ';', ':', KM_UP },
        { '\'', '"', KM_NONE },           { KM_ENTER, KM_ENTER, KM_NONE },
    },
    /* Row 3: Ctrl Opt Alt z x c v b n m , . / Space */
    {
        { KM_CTRL, KM_CTRL, KM_NONE }, { KM_OPT, KM_OPT, KM_NONE },
        { KM_ALT, KM_ALT, KM_NONE },   { 'z', 'Z', KM_NONE },
        { 'x', 'X', KM_NONE },         { 'c', 'C', KM_NONE },
        { 'v', 'V', KM_NONE },         { 'b', 'B', KM_NONE },
        { 'n', 'N', KM_NONE },         { 'm', 'M', KM_NONE },
        { ',', '<', KM_LEFT },         { '.', '>', KM_DOWN },
        { '/', '?', KM_RIGHT },        { ' ', ' ', KM_NONE },
    },
};
#endif /* PYLOTOS_HAS_KBD_MATRIX */

static hal_input_cfg_t s_cfg;
static bool s_inited = false;
#if PYLOTOS_HAS_KBD_TCA8418
static bool s_tca_ready = false;
#endif

static hal_input_event_t s_queue[EVT_QUEUE_SIZE];
static uint8_t s_q_head = 0;
static uint8_t s_q_tail = 0;

#if PYLOTOS_HAS_KBD_MATRIX
static uint64_t s_matrix_bits = 0;
static uint8_t s_modifiers = 0; /* bit0=Shift, bit1=Ctrl, bit2=Alt, bit3=Fn, bit4=Opt */
static bool s_caps_lock = false;
#endif

/* Button debounce, long-press, and 1-button multi-click state */
static bool s_btn_prev[3] = { false, false, false };
static int64_t s_btn_down_us[3] = { 0, 0, 0 };
static bool s_btn_long_fired[3] = { false, false, false };
static uint8_t s_sbtn_clicks = 0;
static int64_t s_sbtn_last_up_us = 0;

#if PYLOTOS_HAS_TOUCH
/* Touch state (tap, drag >= 4 px, swipe >= 24 px) */
static bool s_touch_down = false;
static int16_t s_touch_start_x = 0;
static int16_t s_touch_start_y = 0;
static int16_t s_touch_last_x = 0;
static int16_t s_touch_last_y = 0;
#endif

#if PYLOTOS_HAS_ENCODER
/* Rotary encoder previous AB state */
static uint8_t s_enc_prev = 0x03;
static int8_t s_enc_accum = 0;
#endif

#if PYLOTOS_HAS_TRACKBALL
/* 4-way trackball previous GPIO levels (`UP, DOWN, LEFT, RIGHT`) */
static uint8_t s_tb_prev[4] = { 1, 1, 1, 1 };
#endif

static void push_event(const hal_input_event_t *evt) {
    uint8_t next = (uint8_t)((s_q_head + 1) % EVT_QUEUE_SIZE);
    if (next == s_q_tail) {
        s_q_tail = (uint8_t)((s_q_tail + 1) % EVT_QUEUE_SIZE); /* drop oldest */
    }
    s_queue[s_q_head] = *evt;
    s_q_head = next;
}

#if PYLOTOS_HAS_KBD_MATRIX
static void handle_matrix_transition(uint8_t row, uint8_t col, bool pressed) {
    if (row >= 4 || col >= 14) {
        return;
    }
    uint64_t bit = (1ULL << (row * 14 + col));
    if (pressed) {
        s_matrix_bits |= bit;
    } else {
        s_matrix_bits &= ~bit;
    }

    const keymap_cell_t *cell = &s_cardputer_map[row][col];
    uint8_t base = cell->normal;

    /* Track modifier keys */
    if (base == KM_SHIFT) {
        if (pressed) {
            s_modifiers |= 0x01;
            if ((s_modifiers & 0x10) != 0) {
                s_caps_lock = !s_caps_lock; /* Opt + Shift toggles CapsLock */
            }
        } else {
            s_modifiers &= ~0x01;
        }
        return;
    }
    if (base == KM_CTRL) {
        if (pressed) s_modifiers |= 0x02; else s_modifiers &= ~0x02;
        return;
    }
    if (base == KM_ALT) {
        if (pressed) s_modifiers |= 0x04; else s_modifiers &= ~0x04;
        return;
    }
    if (base == KM_FN) {
        if (pressed) s_modifiers |= 0x08; else s_modifiers &= ~0x08;
        return;
    }
    if (base == KM_OPT) {
        if (pressed) s_modifiers |= 0x10; else s_modifiers &= ~0x10;
        return;
    }

    uint8_t sym = base;
    if ((s_modifiers & 0x08) != 0 && cell->fn_layer != KM_NONE) {
        sym = cell->fn_layer;
    } else if ((s_modifiers & 0x01) != 0) {
        sym = cell->shifted;
    } else if (s_caps_lock && base >= 'a' && base <= 'z') {
        sym = cell->shifted;
    }

    if (sym == KM_NONE) {
        return;
    }

    hal_input_event_t evt = {
        .type = pressed ? HAL_EVT_KEY_DOWN : HAL_EVT_KEY_UP,
        .code = sym,
        .ch = 0,
        .modifiers = s_modifiers,
        .x = (int16_t)col,
        .y = (int16_t)row,
    };

    switch (sym) {
        case KM_UP:    evt.code = HAL_KEY_UP;        break;
        case KM_DOWN:  evt.code = HAL_KEY_DOWN;      break;
        case KM_LEFT:  evt.code = HAL_KEY_LEFT;      break;
        case KM_RIGHT: evt.code = HAL_KEY_RIGHT;     break;
        case KM_ENTER: evt.code = HAL_KEY_ENTER;     break;
        case KM_ESC:   evt.code = HAL_KEY_ESC;       break;
        case KM_BS:    evt.code = HAL_KEY_BACKSPACE; break;
        case KM_TAB:   evt.code = HAL_KEY_TAB;       break;
        case KM_DEL:   evt.code = HAL_KEY_DEL;       break;
        default:
            if (sym >= 0x20 && sym <= 0x7E) {
                evt.ch = (char)sym;
            }
            break;
    }

    /* Opt + ` acts as quick HOME / Launcher hotkey */
    if (pressed && base == '`' && (s_modifiers & 0x10) != 0) {
        evt.code = HAL_KEY_HOME;
        evt.ch = 0;
    }

    push_event(&evt);
}
#endif /* PYLOTOS_HAS_KBD_MATRIX */

#if PYLOTOS_HAS_KBD_TCA8418
/** Initialize TI `TCA8418` (`0x34`) 7x8 keypad matrix controller on Cardputer ADV. */
static void init_tca8418(void) {
    if (!hal_i2c_bus_is_ready(s_cfg.i2c_port) ||
        hal_i2c_probe(s_cfg.i2c_port, s_cfg.kbd_i2c_addr) != ESP_OK) {
        return;
    }
    int p = s_cfg.i2c_port;
    uint8_t a = s_cfg.kbd_i2c_addr;

    /* Select ROW0..ROW6 (7 rows -> 0x7F) and COL0..COL7 (8 cols -> 0xFF) as keypad matrix */
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_KP_GPIO_1, 0x7F);
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_KP_GPIO_2, 0xFF);
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_KP_GPIO_3, 0x00);

    /* Enable hardware debounce on all matrix pins */
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_DEBOUNCE_1, 0x00);
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_DEBOUNCE_2, 0x00);
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_DEBOUNCE_3, 0x00);

    /* Flush any stale FIFO events */
    for (int i = 0; i < 12; ++i) {
        if (hal_i2c_read_reg8(p, a, TCA8418_REG_KEY_EVENT_A) <= 0) {
            break;
        }
    }
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_INT_STAT, 0x1F);
    /* Enable key event interrupt & FIFO overflow protection */
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_CFG, 0x21);

    if (s_cfg.kbd_irq_gpio >= 0) {
        gpio_reset_pin((gpio_num_t)s_cfg.kbd_irq_gpio);
        gpio_set_direction((gpio_num_t)s_cfg.kbd_irq_gpio, GPIO_MODE_INPUT);
        gpio_set_pull_mode((gpio_num_t)s_cfg.kbd_irq_gpio, GPIO_PULLUP_ONLY);
    }
    s_tca_ready = true;
}

static void poll_tca8418(void) {
    if (!s_tca_ready) {
        return;
    }
    int p = s_cfg.i2c_port;
    uint8_t a = s_cfg.kbd_i2c_addr;
    int ec = hal_i2c_read_reg8(p, a, TCA8418_REG_KEY_LCK_EC);
    if (ec <= 0 || (ec & 0x0F) == 0) {
        return;
    }

    int count = ec & 0x0F;
    for (int i = 0; i < count; ++i) {
        int raw = hal_i2c_read_reg8(p, a, TCA8418_REG_KEY_EVENT_A);
        if (raw <= 0) {
            break;
        }
        bool pressed = ((raw & 0x80) != 0);
        uint8_t idx = (uint8_t)((raw & 0x7F) - 1);
        uint8_t tca_r = idx / 10;
        uint8_t tca_c = idx % 10;

        /* Hardware-verified M5Cardputer ADV -> 4x14 coordinate remap */
        uint8_t col = (uint8_t)(tca_r * 2 + ((tca_c > 3) ? 1 : 0));
        uint8_t row = (uint8_t)((tca_c + 4) % 4);
        handle_matrix_transition(row, col, pressed);
    }
    (void)hal_i2c_write_reg8(p, a, TCA8418_REG_INT_STAT, 0x01);
}
#endif /* PYLOTOS_HAS_KBD_TCA8418 */

#if PYLOTOS_HAS_KBD_74HC138
/* Original Cardputer 74HC138 column remap table matching IOMatrix.cpp */
static const uint8_t s_hc138_x1[7] = { 1, 3, 5, 7, 9, 11, 13 };
static const uint8_t s_hc138_x2[7] = { 0, 2, 4, 6, 8, 10, 12 };

static void poll_74hc138(void) {
    uint64_t new_bits = 0;
    for (uint8_t i = 0; i < 8; ++i) {
        gpio_set_level((gpio_num_t)s_cfg.dec_a0_gpio, (i >> 0) & 1);
        gpio_set_level((gpio_num_t)s_cfg.dec_a1_gpio, (i >> 1) & 1);
        gpio_set_level((gpio_num_t)s_cfg.dec_a2_gpio, (i >> 2) & 1);
        esp_rom_delay_us(15);

        for (uint8_t j = 0; j < 7; ++j) {
            if (gpio_get_level((gpio_num_t)s_cfg.col_gpios[j]) == 0) {
                uint8_t col = (i > 3) ? s_hc138_x1[j] : s_hc138_x2[j];
                uint8_t y = (i > 3) ? (uint8_t)(i - 4) : i;
                uint8_t row = (uint8_t)(3 - y);
                new_bits |= (1ULL << (row * 14 + col));
            }
        }
    }

    uint64_t diff = new_bits ^ s_matrix_bits;
    if (diff != 0) {
        for (uint8_t r = 0; r < 4; ++r) {
            for (uint8_t c = 0; c < 14; ++c) {
                uint64_t bit = (1ULL << (r * 14 + c));
                if ((diff & bit) != 0) {
                    handle_matrix_transition(r, c, (new_bits & bit) != 0);
                }
            }
        }
    }
}
#endif /* PYLOTOS_HAS_KBD_74HC138 */

static void poll_gpio_buttons(void) {
    int64_t now_us = esp_timer_get_time();
    const uint16_t btn_codes[3] = { HAL_KEY_ENTER, HAL_KEY_DOWN, HAL_KEY_UP };

    /* Flush pending 1-button multi-click once 240 ms double-click window expires */
    if (s_cfg.single_btn_nav && s_sbtn_clicks > 0 && !s_btn_prev[0] &&
        (now_us - s_sbtn_last_up_us) > 240000) {
        uint16_t code = (s_sbtn_clicks >= 3) ? HAL_KEY_HOME
                      : (s_sbtn_clicks == 2) ? HAL_KEY_ESC
                                             : HAL_KEY_DOWN;
        s_sbtn_clicks = 0;
        hal_input_event_t evt = { .type = HAL_EVT_KEY_DOWN, .code = code, .x = 0 };
        push_event(&evt);
    }

    for (int i = 0; i < 3; ++i) {
        int pin = s_cfg.btn_gpios[i];
        if (pin < 0) {
            continue;
        }
        bool down = (gpio_get_level((gpio_num_t)pin) == 0);
        if (down && !s_btn_prev[i]) {
            s_btn_down_us[i] = now_us;
            s_btn_long_fired[i] = false;
        } else if (down && s_btn_prev[i] && !s_btn_long_fired[i]) {
            int64_t hold_thresh = s_cfg.single_btn_nav ? 550000 : 600000;
            if ((now_us - s_btn_down_us[i]) > hold_thresh) {
                s_btn_long_fired[i] = true;
                if (s_cfg.single_btn_nav && i == 0) {
                    s_sbtn_clicks = 0;
                }
                hal_input_event_t evt = {
                    .type = HAL_EVT_KEY_DOWN,
                    .code = s_cfg.single_btn_nav ? HAL_KEY_ENTER : HAL_KEY_ESC,
                    .x = (int16_t)i,
                };
                push_event(&evt);
            }
        } else if (!down && s_btn_prev[i]) {
            if (!s_btn_long_fired[i] && (now_us - s_btn_down_us[i]) > 25000) {
                if (s_cfg.single_btn_nav && i == 0) {
                    s_sbtn_clicks++;
                    s_sbtn_last_up_us = now_us;
                    if (s_sbtn_clicks >= 3) {
                        s_sbtn_clicks = 0;
                        hal_input_event_t evt = {
                            .type = HAL_EVT_KEY_DOWN, .code = HAL_KEY_HOME, .x = 0
                        };
                        push_event(&evt);
                    }
                } else {
                    hal_input_event_t evt = {
                        .type = HAL_EVT_KEY_DOWN,
                        .code = btn_codes[i],
                        .x = (int16_t)i,
                    };
                    push_event(&evt);
                }
            }
        }
        s_btn_prev[i] = down;
    }
}

#if PYLOTOS_HAS_ENCODER
static void poll_encoder(void) {
    if (s_cfg.enc_a_gpio < 0 || s_cfg.enc_b_gpio < 0) {
        return;
    }
    uint8_t a = (uint8_t)gpio_get_level((gpio_num_t)s_cfg.enc_a_gpio);
    uint8_t b = (uint8_t)gpio_get_level((gpio_num_t)s_cfg.enc_b_gpio);
    uint8_t cur = (uint8_t)((a << 1) | b);
    if (cur != s_enc_prev) {
        static const int8_t s_qdec[16] = {
            0, -1, 1, 0, 1, 0, 0, -1, -1, 0, 0, 1, 0, 1, -1, 0
        };
        s_enc_accum += s_qdec[(s_enc_prev << 2) | cur];
        s_enc_prev = cur;
        if (s_enc_accum >= 2) {
            s_enc_accum = 0;
            hal_input_event_t evt = { .type = HAL_EVT_KEY_DOWN, .code = HAL_KEY_DOWN };
            push_event(&evt);
        } else if (s_enc_accum <= -2) {
            s_enc_accum = 0;
            hal_input_event_t evt = { .type = HAL_EVT_KEY_DOWN, .code = HAL_KEY_UP };
            push_event(&evt);
        }
    }
}
#endif /* PYLOTOS_HAS_ENCODER */

#if PYLOTOS_HAS_KBD_TDECK
static void poll_tdeck_kbd(void) {
    if (s_cfg.kbd_i2c_addr == 0 || !hal_i2c_bus_is_ready(s_cfg.i2c_port)) {
        return;
    }
    for (int iter = 0; iter < 8; ++iter) {
        uint8_t key = 0;
        if (hal_i2c_readfrom(s_cfg.i2c_port, s_cfg.kbd_i2c_addr, &key, 1) != ESP_OK || key == 0) {
            break;
        }
        hal_input_event_t evt = { .type = HAL_EVT_KEY_DOWN };
        if (key == 0x08 || key == 0x7F) {
            evt.code = HAL_KEY_BACKSPACE;
        } else if (key == 0x0D || key == 0x0A) {
            evt.code = HAL_KEY_ENTER;
        } else if (key == 0x1B) {
            evt.code = HAL_KEY_ESC;
        } else if (key == 0x09) {
            evt.code = HAL_KEY_TAB;
        } else if (key >= 0x20 && key <= 0x7E) {
            evt.code = key;
            evt.ch = (char)key;
        } else {
            continue;
        }
        push_event(&evt);
    }
}
#endif /* PYLOTOS_HAS_KBD_TDECK */

#if PYLOTOS_HAS_TRACKBALL
static void poll_trackball(void) {
    if (!s_cfg.trackball_enabled) {
        return;
    }
    const int pins[4] = {
        s_cfg.tb_up_gpio, s_cfg.tb_down_gpio, s_cfg.tb_left_gpio, s_cfg.tb_right_gpio
    };
    const uint16_t codes[4] = { HAL_KEY_UP, HAL_KEY_DOWN, HAL_KEY_LEFT, HAL_KEY_RIGHT };
    for (int i = 0; i < 4; ++i) {
        if (pins[i] < 0) {
            continue;
        }
        uint8_t lvl = (uint8_t)gpio_get_level((gpio_num_t)pins[i]);
        if (lvl != s_tb_prev[i]) {
            s_tb_prev[i] = lvl;
            hal_input_event_t evt = { .type = HAL_EVT_KEY_DOWN, .code = codes[i] };
            push_event(&evt);
        }
    }
}
#endif /* PYLOTOS_HAS_TRACKBALL */

#if PYLOTOS_HAS_TOUCH
#if PYLOTOS_HAS_TOUCH_XPT2046
static uint16_t xpt2046_xfer12(uint8_t cmd) {
    gpio_set_level((gpio_num_t)s_cfg.xpt_cs_gpio, 0);
    for (int bit = 7; bit >= 0; --bit) {
        gpio_set_level((gpio_num_t)s_cfg.xpt_mosi_gpio, (cmd >> bit) & 1);
        gpio_set_level((gpio_num_t)s_cfg.xpt_sclk_gpio, 1);
        esp_rom_delay_us(1);
        gpio_set_level((gpio_num_t)s_cfg.xpt_sclk_gpio, 0);
        esp_rom_delay_us(1);
    }
    uint16_t val = 0;
    for (int bit = 15; bit >= 0; --bit) {
        gpio_set_level((gpio_num_t)s_cfg.xpt_sclk_gpio, 1);
        esp_rom_delay_us(1);
        val = (uint16_t)((val << 1) | (gpio_get_level((gpio_num_t)s_cfg.xpt_miso_gpio) & 1));
        gpio_set_level((gpio_num_t)s_cfg.xpt_sclk_gpio, 0);
        esp_rom_delay_us(1);
    }
    gpio_set_level((gpio_num_t)s_cfg.xpt_cs_gpio, 1);
    return (uint16_t)((val >> 3) & 0x0FFFu);
}
#endif /* PYLOTOS_HAS_TOUCH_XPT2046 */

static void touch_emit_point(int16_t tx, int16_t ty) {
    if (!s_touch_down) {
        s_touch_down = true;
        s_touch_start_x = tx;
        s_touch_start_y = ty;
        s_touch_last_x = tx;
        s_touch_last_y = ty;
        hal_input_event_t tevt = {
            .type = HAL_EVT_TOUCH, .code = HAL_KEY_ENTER, .x = tx, .y = ty
        };
        push_event(&tevt);
    } else {
        int dx = (int)tx - (int)s_touch_last_x;
        int dy = (int)ty - (int)s_touch_last_y;
        if (dx < 0) dx = -dx;
        if (dy < 0) dy = -dy;
        if (dx >= 4 || dy >= 4) {
            s_touch_last_x = tx;
            s_touch_last_y = ty;
            hal_input_event_t mevt = {
                .type = HAL_EVT_TOUCH_MOVE, .code = HAL_KEY_NONE, .x = tx, .y = ty
            };
            push_event(&mevt);
        }
    }
}

static void touch_emit_release(void) {
    if (!s_touch_down) {
        return;
    }
    s_touch_down = false;
    int dx = (int)s_touch_last_x - (int)s_touch_start_x;
    int dy = (int)s_touch_last_y - (int)s_touch_start_y;
    int adx = (dx < 0) ? -dx : dx;
    int ady = (dy < 0) ? -dy : dy;
    uint16_t swipe = HAL_KEY_NONE;
    if (adx >= 24 && adx >= ady) {
        swipe = (dx > 0) ? HAL_KEY_RIGHT : HAL_KEY_LEFT;
    } else if (ady >= 24) {
        swipe = (dy > 0) ? HAL_KEY_DOWN : HAL_KEY_UP;
    }
    hal_input_event_t uevt = {
        .type = HAL_EVT_TOUCH_UP, .code = swipe, .x = s_touch_last_x, .y = s_touch_last_y
    };
    push_event(&uevt);
}

#if PYLOTOS_HAS_TOUCH_XPT2046
static void poll_touch_xpt2046(void) {
    if (s_cfg.xpt_cs_gpio < 0 || s_cfg.xpt_sclk_gpio < 0 ||
        s_cfg.xpt_mosi_gpio < 0 || s_cfg.xpt_miso_gpio < 0) {
        return;
    }
    if (s_cfg.touch_irq_gpio >= 0 && gpio_get_level((gpio_num_t)s_cfg.touch_irq_gpio) != 0) {
        touch_emit_release();
        return;
    }
    uint16_t z1 = xpt2046_xfer12(0xB1); /* Z1 pressure */
    if (z1 < 120) {
        touch_emit_release();
        return;
    }
    uint16_t rx = xpt2046_xfer12(0xD0); /* X raw (12-bit) */
    uint16_t ry = xpt2046_xfer12(0x90); /* Y raw (12-bit) */
    int w = (s_cfg.touch_width > 0) ? (int)s_cfg.touch_width : 320;
    int h = (s_cfg.touch_height > 0) ? (int)s_cfg.touch_height : 240;
    int tx = ((int)rx - 200) * w / 3600;
    int ty = ((int)ry - 200) * h / 3600;
    if (tx < 0) tx = 0;
    if (tx >= w) tx = w - 1;
    if (ty < 0) ty = 0;
    if (ty >= h) ty = h - 1;
    touch_emit_point((int16_t)tx, (int16_t)ty);
}
#endif /* PYLOTOS_HAS_TOUCH_XPT2046 */

static void poll_touch(void) {
#if PYLOTOS_HAS_TOUCH_XPT2046
    if (s_cfg.touch_kind == HAL_TOUCH_XPT2046) {
        poll_touch_xpt2046();
        return;
    }
#endif
#if PYLOTOS_HAS_TOUCH_GT911 || PYLOTOS_HAS_TOUCH_FT_CST
    if (s_cfg.touch_i2c_addr == 0 || !hal_i2c_bus_is_ready(s_cfg.i2c_port)) {
        return;
    }
#endif
#if PYLOTOS_HAS_TOUCH_GT911
    if (s_cfg.touch_kind == HAL_TOUCH_GT911) {
        uint8_t status = 0;
        if (hal_i2c_read_mem(s_cfg.i2c_port, s_cfg.touch_i2c_addr, 0x814E, 16, &status, 1) != ESP_OK) {
            return;
        }
        if ((status & 0x80u) == 0) {
            return;
        }
        uint8_t pts = status & 0x0Fu;
        if (pts > 0 && pts <= 5) {
            uint8_t pt[4] = { 0 };
            if (hal_i2c_read_mem(s_cfg.i2c_port, s_cfg.touch_i2c_addr, 0x8150, 16, pt, 4) == ESP_OK) {
                int16_t tx = (int16_t)((uint16_t)pt[0] | ((uint16_t)pt[1] << 8));
                int16_t ty = (int16_t)((uint16_t)pt[2] | ((uint16_t)pt[3] << 8));
                touch_emit_point(tx, ty);
            }
        } else {
            touch_emit_release();
        }
        uint8_t clr = 0;
        (void)hal_i2c_write_mem(s_cfg.i2c_port, s_cfg.touch_i2c_addr, 0x814E, 16, &clr, 1);
        return;
    }
#endif
#if PYLOTOS_HAS_TOUCH_FT_CST
    /* FT6336U / FT3267 (`0x38`) and CST816S/D (`0x15`) share regs 0x02..0x06 layout */
    uint8_t buf[5] = { 0 };
    if (hal_i2c_read_regs(s_cfg.i2c_port, s_cfg.touch_i2c_addr, 0x02, buf, 5) != ESP_OK) {
        return;
    }
    uint8_t pts = buf[0] & 0x0F;
    if (pts > 0 && pts <= 2) {
        int16_t tx = (int16_t)(((buf[1] & 0x0F) << 8) | buf[2]);
        int16_t ty = (int16_t)(((buf[3] & 0x0F) << 8) | buf[4]);
        /* M5Stack Core2 capacitive bottom bezel zones (y >= 240) map to UP / ENTER / ESC */
        if (s_cfg.touch_kind == HAL_TOUCH_FT6336 && ty >= 240) {
            if (!s_touch_down) {
                s_touch_down = true;
                uint16_t code = (tx < 106) ? HAL_KEY_UP : (tx < 214) ? HAL_KEY_ENTER : HAL_KEY_ESC;
                hal_input_event_t kevt = {
                    .type = HAL_EVT_KEY_DOWN, .code = code, .x = tx, .y = ty
                };
                push_event(&kevt);
            }
        } else {
            touch_emit_point(tx, ty);
        }
    } else {
        touch_emit_release();
    }
#endif
}
#endif /* PYLOTOS_HAS_TOUCH */

esp_err_t hal_input_init(const hal_input_cfg_t *cfg) {
    if (cfg == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    s_cfg = *cfg;
    s_q_head = s_q_tail = 0;
#if PYLOTOS_HAS_KBD_MATRIX
    s_matrix_bits = 0;
    s_modifiers = 0;
#endif
#if PYLOTOS_HAS_KBD_TCA8418
    s_tca_ready = false;
    if (cfg->kbd_kind == HAL_KBD_TCA8418) {
        init_tca8418();
    }
#endif
#if PYLOTOS_HAS_KBD_74HC138
    if (cfg->kbd_kind == HAL_KBD_74HC138) {
        const int outs[3] = { cfg->dec_a0_gpio, cfg->dec_a1_gpio, cfg->dec_a2_gpio };
        for (int i = 0; i < 3; ++i) {
            gpio_reset_pin((gpio_num_t)outs[i]);
            gpio_set_direction((gpio_num_t)outs[i], GPIO_MODE_OUTPUT);
            gpio_set_level((gpio_num_t)outs[i], 0);
        }
        for (int j = 0; j < 7; ++j) {
            gpio_reset_pin((gpio_num_t)cfg->col_gpios[j]);
            gpio_set_direction((gpio_num_t)cfg->col_gpios[j], GPIO_MODE_INPUT);
            gpio_set_pull_mode((gpio_num_t)cfg->col_gpios[j], GPIO_PULLUP_ONLY);
        }
    }
#endif

    for (int i = 0; i < 3; ++i) {
        int pin = cfg->btn_gpios[i];
        if (pin >= 0) {
            gpio_reset_pin((gpio_num_t)pin);
            gpio_set_direction((gpio_num_t)pin, GPIO_MODE_INPUT);
            /* GPIOs 34..39 on classic ESP32 are input-only without internal pull-ups */
#if CONFIG_IDF_TARGET_ESP32
            if (pin < 34 || pin > 39) {
                gpio_set_pull_mode((gpio_num_t)pin, GPIO_PULLUP_ONLY);
            }
#else
            gpio_set_pull_mode((gpio_num_t)pin, GPIO_PULLUP_ONLY);
#endif
        }
    }

#if PYLOTOS_HAS_ENCODER
    if (cfg->enc_a_gpio >= 0 && cfg->enc_b_gpio >= 0) {
        gpio_reset_pin((gpio_num_t)cfg->enc_a_gpio);
        gpio_set_direction((gpio_num_t)cfg->enc_a_gpio, GPIO_MODE_INPUT);
        gpio_set_pull_mode((gpio_num_t)cfg->enc_a_gpio, GPIO_PULLUP_ONLY);
        gpio_reset_pin((gpio_num_t)cfg->enc_b_gpio);
        gpio_set_direction((gpio_num_t)cfg->enc_b_gpio, GPIO_MODE_INPUT);
        gpio_set_pull_mode((gpio_num_t)cfg->enc_b_gpio, GPIO_PULLUP_ONLY);
    }
#endif

#if PYLOTOS_HAS_TRACKBALL
    if (cfg->trackball_enabled) {
        const int tb_pins[4] = {
            cfg->tb_up_gpio, cfg->tb_down_gpio, cfg->tb_left_gpio, cfg->tb_right_gpio
        };
        for (int i = 0; i < 4; ++i) {
            if (tb_pins[i] >= 0) {
                gpio_reset_pin((gpio_num_t)tb_pins[i]);
                gpio_set_direction((gpio_num_t)tb_pins[i], GPIO_MODE_INPUT);
                gpio_set_pull_mode((gpio_num_t)tb_pins[i], GPIO_PULLUP_ONLY);
                s_tb_prev[i] = (uint8_t)gpio_get_level((gpio_num_t)tb_pins[i]);
            }
        }
    }
#endif

#if PYLOTOS_HAS_TOUCH && PYLOTOS_HAS_TOUCH_XPT2046
    if (cfg->touch_kind == HAL_TOUCH_XPT2046) {
        if (cfg->xpt_cs_gpio >= 0) {
            gpio_reset_pin((gpio_num_t)cfg->xpt_cs_gpio);
            gpio_set_direction((gpio_num_t)cfg->xpt_cs_gpio, GPIO_MODE_OUTPUT);
            gpio_set_level((gpio_num_t)cfg->xpt_cs_gpio, 1);
        }
        if (cfg->xpt_sclk_gpio >= 0) {
            gpio_reset_pin((gpio_num_t)cfg->xpt_sclk_gpio);
            gpio_set_direction((gpio_num_t)cfg->xpt_sclk_gpio, GPIO_MODE_OUTPUT);
            gpio_set_level((gpio_num_t)cfg->xpt_sclk_gpio, 0);
        }
        if (cfg->xpt_mosi_gpio >= 0) {
            gpio_reset_pin((gpio_num_t)cfg->xpt_mosi_gpio);
            gpio_set_direction((gpio_num_t)cfg->xpt_mosi_gpio, GPIO_MODE_OUTPUT);
            gpio_set_level((gpio_num_t)cfg->xpt_mosi_gpio, 0);
        }
        if (cfg->xpt_miso_gpio >= 0) {
            gpio_reset_pin((gpio_num_t)cfg->xpt_miso_gpio);
            gpio_set_direction((gpio_num_t)cfg->xpt_miso_gpio, GPIO_MODE_INPUT);
        }
        if (cfg->touch_irq_gpio >= 0) {
            gpio_reset_pin((gpio_num_t)cfg->touch_irq_gpio);
            gpio_set_direction((gpio_num_t)cfg->touch_irq_gpio, GPIO_MODE_INPUT);
        }
    }
#endif

    s_inited = true;
    return ESP_OK;
}

bool hal_input_poll(hal_input_event_t *out_evt) {
    if (!s_inited || out_evt == NULL) {
        return false;
    }

#if PYLOTOS_HAS_KBD_TCA8418
    if (s_cfg.kbd_kind == HAL_KBD_TCA8418) {
        poll_tca8418();
    }
#endif
#if PYLOTOS_HAS_KBD_74HC138
    if (s_cfg.kbd_kind == HAL_KBD_74HC138) {
        poll_74hc138();
    }
#endif
#if PYLOTOS_HAS_KBD_TDECK
    if (s_cfg.kbd_kind == HAL_KBD_TDECK_I2C) {
        poll_tdeck_kbd();
    }
#endif
    poll_gpio_buttons();
#if PYLOTOS_HAS_ENCODER
    poll_encoder();
#endif
#if PYLOTOS_HAS_TRACKBALL
    poll_trackball();
#endif
#if PYLOTOS_HAS_TOUCH
    poll_touch();
#endif

    if (s_q_head == s_q_tail) {
        return false;
    }
    *out_evt = s_queue[s_q_tail];
    s_q_tail = (uint8_t)((s_q_tail + 1) % EVT_QUEUE_SIZE);
    return true;
}

uint64_t hal_input_get_matrix_state(void) {
#if PYLOTOS_HAS_KBD_MATRIX
    if (s_inited) {
#if PYLOTOS_HAS_KBD_TCA8418
        if (s_cfg.kbd_kind == HAL_KBD_TCA8418) {
            poll_tca8418();
        }
#endif
#if PYLOTOS_HAS_KBD_74HC138
        if (s_cfg.kbd_kind == HAL_KBD_74HC138) {
            poll_74hc138();
        }
#endif
    }
    return s_matrix_bits;
#else
    return 0ULL;
#endif
}

void hal_input_get_caps(hal_input_caps_t *out) {
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (!s_inited) {
        return;
    }
    out->keyboard = (s_cfg.kbd_kind != HAL_KBD_NONE);
    out->touch = (s_cfg.touch_kind == HAL_TOUCH_XPT2046)
                     ? (s_cfg.xpt_cs_gpio >= 0)
                     : (s_cfg.touch_i2c_addr != 0);
    out->encoder = (s_cfg.enc_a_gpio >= 0 && s_cfg.enc_b_gpio >= 0);
    out->trackball = s_cfg.trackball_enabled;
    uint8_t btns = 0;
    for (int i = 0; i < 3; ++i) {
        if (s_cfg.btn_gpios[i] >= 0) {
            btns++;
        }
    }
    out->buttons = btns;
    out->single_btn = s_cfg.single_btn_nav;
}

bool hal_input_is_boot_btn_pressed(void) {
    if (!s_inited) {
        return false;
    }
    for (int i = 0; i < 3; ++i) {
        if (s_cfg.btn_gpios[i] >= 0 && gpio_get_level((gpio_num_t)s_cfg.btn_gpios[i]) == 0) {
            return true;
        }
    }
    return false;
}
