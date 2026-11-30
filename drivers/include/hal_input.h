/**
 * @file hal_input.h
 * @brief Unified keyboard, touch, rotary encoder, and button event HAL for PylotOS.
 *
 * Normalizes disparate M5Stack input hardware (`TCA8418` I2C matrix on Cardputer ADV,
 * `74HC138` GPIO matrix on Cardputer, `FT6336U` touch on Core2/CoreS3/Dial, rotary
 * encoder on Dial, and discrete active-low buttons across all boards) into a single
 * non-blocking event stream consumed by `hal.input_poll()` in Python.
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Event types emitted by @ref hal_input_poll. */
typedef enum {
    HAL_EVT_NONE       = 0,
    HAL_EVT_KEY_DOWN   = 1,
    HAL_EVT_KEY_UP     = 2,
    HAL_EVT_TOUCH      = 3,
    HAL_EVT_TOUCH_MOVE = 4,
    HAL_EVT_TOUCH_UP   = 5,
} hal_event_type_t;

/** Semantic navigation & action keycodes normalized across all boards. */
typedef enum {
    HAL_KEY_NONE      = 0,
    HAL_KEY_UP        = 0x101,
    HAL_KEY_DOWN      = 0x102,
    HAL_KEY_LEFT      = 0x103,
    HAL_KEY_RIGHT     = 0x104,
    HAL_KEY_ENTER     = 0x0D,
    HAL_KEY_ESC       = 0x1B,
    HAL_KEY_BACKSPACE = 0x08,
    HAL_KEY_TAB       = 0x09,
    HAL_KEY_DEL       = 0x7F,
    HAL_KEY_HOME      = 0x105,
    HAL_KEY_MENU      = 0x106,
} hal_keycode_t;

/** Keyboard hardware backend type. */
typedef enum {
    HAL_KBD_NONE = 0,
    HAL_KBD_TCA8418,   /**< Cardputer ADV I2C `0x34` 7x8 matrix controller */
    HAL_KBD_74HC138,   /**< Original Cardputer 3-to-8 decoder + 7 GPIO columns */
    HAL_KBD_TDECK_I2C, /**< LilyGO T-Deck ESP32-C3 I2C `0x55` ASCII keyboard coprocessor */
} hal_kbd_kind_t;

/** Touch controller backend type (zero-init defaults to FT6336U/FT3267 when `touch_i2c_addr != 0`). */
typedef enum {
    HAL_TOUCH_FT6336 = 0, /**< FocalTech FT6336U / FT3267 I2C (`0x38`) */
    HAL_TOUCH_CST816,     /**< Hynitron CST816S / CST816D I2C (`0x15`) */
    HAL_TOUCH_GT911,      /**< Goodix GT911 I2C (`0x5D` / `0x14`) */
    HAL_TOUCH_XPT2046,    /**< Resistive XPT2046 bit-banged SPI touch (Sunton CYD) */
} hal_touch_kind_t;

/** Declarative input wiring passed by `boards/<board>/board_init.c`. */
typedef struct {
    hal_kbd_kind_t kbd_kind;
    int i2c_port;             /**< Shared I2C port for keyboard / touch (`-1` if unused) */
    uint8_t kbd_i2c_addr;     /**< `0x34` for TCA8418, `0x55` for LilyGO T-Deck */
    int kbd_irq_gpio;         /**< `GPIO11` on Cardputer ADV (`-1` if polled) */

    /* 74HC138 matrix pins (Original Cardputer only) */
    int dec_a0_gpio;
    int dec_a1_gpio;
    int dec_a2_gpio;
    int col_gpios[7];

    /* Touch controller (`FT6336U`, `CST816`, `GT911`, or `XPT2046`) */
    hal_touch_kind_t touch_kind;
    uint8_t touch_i2c_addr;   /**< `0x38` FT6336, `0x15` CST816, `0x5D` GT911, `0` if absent */
    int touch_irq_gpio;
    uint16_t touch_width;     /**< Logical display width for XPT2046 scaling (`0` -> 320) */
    uint16_t touch_height;    /**< Logical display height for XPT2046 scaling (`0` -> 240) */
    int xpt_sclk_gpio;        /**< XPT2046 SPI clock GPIO (unused if `touch_kind != HAL_TOUCH_XPT2046`) */
    int xpt_mosi_gpio;
    int xpt_miso_gpio;
    int xpt_cs_gpio;

    /* Quadrature rotary encoder (M5Stack Dial / LilyGO T-Embed) */
    int enc_a_gpio;           /**< `-1` if absent */
    int enc_b_gpio;           /**< `-1` if absent */

    /* 4-way Hall-effect trackball (LilyGO T-Deck: UP, DOWN, LEFT, RIGHT GPIOs) */
    bool trackball_enabled;
    int tb_up_gpio;
    int tb_down_gpio;
    int tb_left_gpio;
    int tb_right_gpio;

    /* Up to 3 discrete active-low buttons: [0]=Select/G0/BtnA, [1]=Down/BtnB, [2]=Up/Back/BtnC */
    int btn_gpios[3];
    bool single_btn_nav;      /**< True on 1-button boards (AtomS3/Lite/NanoC6): short=DOWN, long=ENTER */
} hal_input_cfg_t;

/** Single normalized input event returned by @ref hal_input_poll. */
typedef struct {
    hal_event_type_t type;
    uint16_t code;     /**< Semantic @ref hal_keycode_t or ASCII value */
    char ch;           /**< Printable ASCII character (`0` for non-printable keys) */
    uint8_t modifiers; /**< Bit0=Shift, Bit1=Ctrl, Bit2=Alt, Bit3=Fn, Bit4=Opt */
    int16_t x;         /**< Touch X or matrix column (`0..13`) */
    int16_t y;         /**< Touch Y or matrix row (`0..3`) */
} hal_input_event_t;

/**
 * @brief Initialize the board's configured input controllers.
 */
esp_err_t hal_input_init(const hal_input_cfg_t *cfg);

/**
 * @brief Poll hardware and pop the next normalized input event if available.
 * @param[out] out_evt Destination structure.
 * @return True if an event was popped, false if the queue is empty.
 */
bool hal_input_poll(hal_input_event_t *out_evt);

/**
 * @brief Return a 64-bit bitmask of currently held keys on the `4x14` (56-key) matrix.
 *
 * Bit `(row * 14 + col)` is `1` while key `(row, col)` is held down. Used by the
 * interactive Diagnostics Keyboard Matrix Tester.
 */
uint64_t hal_input_get_matrix_state(void);

/** Hardware input capability summary exposed to Python via `hal.input_info()`. */
typedef struct {
    bool keyboard;
    bool touch;
    bool encoder;
    bool trackball;
    uint8_t buttons;
    bool single_btn;
} hal_input_caps_t;

/**
 * @brief Populate normalized hardware input capabilities for the active board.
 */
void hal_input_get_caps(hal_input_caps_t *out);

/**
 * @brief Return true if any Boot/Diagnostic override button (e.g. `G0` or `BtnA`) is currently held.
 */
bool hal_input_is_boot_btn_pressed(void);

#ifdef __cplusplus
}
#endif
