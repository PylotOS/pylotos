"""Milestone 2 verification tests for C HAL drivers, bindings, and sdkconfig/CMake slimming."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVERS_INC = REPO_ROOT / "drivers" / "include"
BOARDS_DIR = REPO_ROOT / "boards"


def _compile_and_run_c11(c_src: str, tmp_path: Path, name: str) -> None:
    src_file = tmp_path / f"{name}.c"
    bin_file = tmp_path / name
    src_file.write_text(c_src, encoding="utf-8")
    env = os.environ.copy()
    env["TMPDIR"] = str(tmp_path)
    res = subprocess.run(
        [
            "gcc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{DRIVERS_INC}",
            str(src_file),
            "-o",
            str(bin_file),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, f"gcc failed:\n{res.stderr}"
    run = subprocess.run([str(bin_file)], capture_output=True, text=True, env=env, check=False)
    assert run.returncode == 0, f"probe failed:\nstdout={run.stdout}\nstderr={run.stderr}"


def _derive_board_caps(board_dir: Path) -> dict[str, int]:
    """Mirror boards/common/pylotos_common.cmake capability derivation."""
    board_json = json.loads((board_dir / "board.json").read_text(encoding="utf-8"))
    src = (board_dir / "board_init.c").read_text(encoding="utf-8")

    def has_sub(needle: str) -> int:
        return 1 if needle in src else 0

    def has_re(pattern: str) -> int:
        return 1 if re.search(pattern, src) else 0

    caps: dict[str, int] = {
        "PYLOTOS_FLASH_MB": int(board_json.get("flash_mb", 4)),
        "PYLOTOS_HAS_DISPLAY": has_sub("hal_panel_bind("),
        "PYLOTOS_HAS_OLED": has_sub("HAL_PANEL_SSD1306_I2C"),
        "PYLOTOS_PANEL_ST7789V2": has_sub("HAL_PANEL_ST7789V2"),
        "PYLOTOS_PANEL_ILI9342C": has_sub("HAL_PANEL_ILI9342C"),
        "PYLOTOS_PANEL_ILI9341": has_sub("HAL_PANEL_ILI9341"),
        "PYLOTOS_PANEL_GC9107": has_sub("HAL_PANEL_GC9107"),
        "PYLOTOS_PANEL_GC9A01": has_sub("HAL_PANEL_GC9A01"),
        "PYLOTOS_HAS_AXP192": has_sub("HAL_AXP_VAR_CORE2"),
        "PYLOTOS_HAS_AXP_PMIC": has_sub("HAL_PWR_AXP_AUTODETECT"),
        "PYLOTOS_HAS_POWER_DRIVER": has_sub("hal_power_bind("),
        "PYLOTOS_HAS_SDCARD": has_sub("HAL_CAP_SDCARD"),
        "PYLOTOS_HAS_I2S_AUDIO": has_sub("HAL_AUDIO_I2S_"),
        "PYLOTOS_HAS_BUZZER": has_sub("HAL_AUDIO_PWM_BUZZER"),
        "PYLOTOS_HAS_KBD_TCA8418": has_sub("HAL_KBD_TCA8418"),
        "PYLOTOS_HAS_KBD_74HC138": has_sub("HAL_KBD_74HC138"),
        "PYLOTOS_HAS_KBD_TDECK": has_sub("HAL_KBD_TDECK_I2C"),
        "PYLOTOS_HAS_TOUCH": has_sub("HAL_CAP_TOUCH"),
        "PYLOTOS_HAS_TOUCH_XPT2046": has_sub("HAL_TOUCH_XPT2046"),
        "PYLOTOS_HAS_TOUCH_GT911": has_sub("HAL_TOUCH_GT911"),
        "PYLOTOS_HAS_ENCODER": has_re(r"\.enc_a_gpio[ \t]*=[ \t]*[^- \t]"),
        "PYLOTOS_HAS_TRACKBALL": has_re(r"\.trackball_enabled[ \t]*=[ \t]*true"),
    }
    caps["PYLOTOS_HAS_SPI_LCD"] = (
        1 if (caps["PYLOTOS_HAS_DISPLAY"] and not caps["PYLOTOS_HAS_OLED"]) else 0
    )
    caps["PYLOTOS_HAS_AXP2101"] = 1 if caps["PYLOTOS_HAS_AXP_PMIC"] else 0
    caps["PYLOTOS_HAS_AUDIO"] = (
        1 if (caps["PYLOTOS_HAS_I2S_AUDIO"] or caps["PYLOTOS_HAS_BUZZER"]) else 0
    )
    caps["PYLOTOS_HAS_TOUCH_FT_CST"] = (
        1
        if (
            caps["PYLOTOS_HAS_TOUCH"]
            and not caps["PYLOTOS_HAS_TOUCH_XPT2046"]
            and not caps["PYLOTOS_HAS_TOUCH_GT911"]
        )
        else 0
    )
    return caps


def test_pin_guard_slot_partition_c11(tmp_path: Path) -> None:
    """Verify non-overlapping wireless/CAN/RS-485 pin-guard slots and scoped release."""
    c_src = r"""
#include <assert.h>
#include "hal_pin_guard.h"

int main(void) {
    assert(HAL_PIN_GUARD_WIRELESS_SLOTS == 8);
    assert(HAL_PIN_GUARD_CAN_SLOT == 14);
    assert(HAL_PIN_GUARD_RS485_SLOT == 15);
    assert(HAL_PIN_GUARD_WIRELESS_SLOTS <= HAL_PIN_GUARD_CAN_SLOT);

    hal_pin_guard_t g;
    hal_pin_guard_init(&g, hal_gpio_bit(0), 0ULL);

    /* Claim wireless slot 0 (GPIO 4), CAN slot (GPIO 5,6), RS-485 slot (GPIO 7,8) */
    assert(hal_pin_guard_claim(&g, 0, hal_gpio_bit(4), false));
    assert(hal_pin_guard_claim(&g, HAL_PIN_GUARD_CAN_SLOT, hal_gpio_bit(5) | hal_gpio_bit(6), false));
    assert(hal_pin_guard_claim(&g, HAL_PIN_GUARD_RS485_SLOT, hal_gpio_bit(7) | hal_gpio_bit(8), false));

    /* Wireless cannot steal CAN pins */
    assert(!hal_pin_guard_claim(&g, 1, hal_gpio_bit(5), false));

    /* Scoped wireless reset releases [0..7] while preserving CAN and RS-485 claims */
    for (int i = 0; i < HAL_PIN_GUARD_WIRELESS_SLOTS; ++i) {
        hal_pin_guard_release(&g, i);
    }
    assert((hal_pin_guard_app_mask(&g) & hal_gpio_bit(4)) == 0ULL);
    assert((hal_pin_guard_app_mask(&g) & (hal_gpio_bit(5) | hal_gpio_bit(6))) != 0ULL);
    assert((hal_pin_guard_app_mask(&g) & (hal_gpio_bit(7) | hal_gpio_bit(8))) != 0ULL);

    /* CAN close-before-reopen allows moving to overlapping or new pins cleanly */
    hal_pin_guard_release(&g, HAL_PIN_GUARD_CAN_SLOT);
    assert(hal_pin_guard_claim(&g, HAL_PIN_GUARD_CAN_SLOT, hal_gpio_bit(6) | hal_gpio_bit(9), false));
    assert((hal_pin_guard_app_mask(&g) & hal_gpio_bit(5)) == 0ULL);
    assert((hal_pin_guard_app_mask(&g) & (hal_gpio_bit(6) | hal_gpio_bit(9))) != 0ULL);
    return 0;
}
"""
    _compile_and_run_c11(c_src, tmp_path, "pin_guard_partition")


def test_boot_splash_font_lut_exact_c11(tmp_path: Path) -> None:
    """Verify drivers/display/boot_splash.c ROM font LUT preserves every 5x7 glyph exactly."""
    splash_src = (REPO_ROOT / "drivers" / "display" / "boot_splash.c").read_text(encoding="utf-8")
    assert "static uint16_t s_strip[" not in splash_src, "s_strip static BSS must be removed"
    assert "heap_caps_malloc(" in splash_src and "heap_caps_free(" in splash_src

    m_lut = re.search(
        r"(static const char s_punct_5x7\[12\].*?static const uint8_t \*glyph_5x7\(char c\) \{.*?\n\})",
        splash_src,
        re.S,
    )
    assert m_lut is not None, "Could not locate compact s_font_5x7 / glyph_5x7 in boot_splash.c"

    c_src = f"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

{m_lut.group(1)}

int main(void) {{
    const uint8_t *gA = glyph_5x7('A');
    const uint8_t *ga = glyph_5x7('a');
    assert(gA != NULL && gA == ga);
    const uint8_t expA[5] = {{ 0x7E, 0x11, 0x11, 0x11, 0x7E }};
    assert(memcmp(gA, expA, 5) == 0);

    const uint8_t *gZ = glyph_5x7('Z');
    const uint8_t expZ[5] = {{ 0x61, 0x51, 0x49, 0x45, 0x43 }};
    assert(gZ != NULL && memcmp(gZ, expZ, 5) == 0);

    const uint8_t *g0 = glyph_5x7('0');
    const uint8_t exp0[5] = {{ 0x3E, 0x51, 0x49, 0x45, 0x3E }};
    assert(g0 != NULL && memcmp(g0, exp0, 5) == 0);

    const uint8_t *g9 = glyph_5x7('9');
    const uint8_t exp9[5] = {{ 0x06, 0x49, 0x49, 0x29, 0x1E }};
    assert(g9 != NULL && memcmp(g9, exp9, 5) == 0);

    const char *punct = ".,:-_+/%!()&";
    for (size_t i = 0; punct[i] != '\\0'; ++i) {{
        assert(glyph_5x7(punct[i]) != NULL);
    }}
    const uint8_t *gAmp = glyph_5x7('&');
    const uint8_t expAmp[5] = {{ 0x36, 0x49, 0x55, 0x22, 0x50 }};
    assert(memcmp(gAmp, expAmp, 5) == 0);

    assert(glyph_5x7(' ') == NULL);
    assert(glyph_5x7('?') == NULL);
    return 0;
}}
"""
    _compile_and_run_c11(c_src, tmp_path, "boot_splash_font")


def test_panel_init_byte_streams_c11(tmp_path: Path) -> None:
    """Verify all 5 packed SPI LCD init byte-streams decode cleanly with exact commands/delays."""
    panel_src = (REPO_ROOT / "drivers" / "display" / "panel_mipi_spi.c").read_text(encoding="utf-8")
    assert "static uint8_t s_oled_fb[" not in panel_src, "s_oled_fb static BSS must be dynamic"
    assert "lcd_init_cmd_t" not in panel_src, "legacy unpacked lcd_init_cmd_t struct must be removed"

    tables: list[str] = []
    for name in (
        "s_st7789_init",
        "s_gc9107_init",
        "s_gc9a01_init",
        "s_ili9342c_init",
        "s_ili9341_init",
    ):
        m = re.search(rf"(static const uint8_t {name}\[\] = \{{.*?\n\}};)", panel_src, re.S)
        assert m is not None, f"Missing packed table {name}"
        tables.append(m.group(1))

    c_src = (
        """
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

#define LCD_CMD_DELAY 0x80u

"""
        + "\n\n".join(tables)
        + """

typedef struct {
    size_t cmd_count;
    size_t delay_count;
    uint32_t total_delay_ms;
    uint8_t first_cmd;
    uint8_t last_cmd;
} stream_stats_t;

static stream_stats_t walk_stream(const uint8_t *p, size_t max_bytes) {
    stream_stats_t st = { 0, 0, 0, 0, 0 };
    const uint8_t *end = p + max_bytes;
    while (p < end && *p != 0x00u) {
        uint8_t cmd = *p++;
        assert(p < end);
        uint8_t meta = *p++;
        uint8_t len = (uint8_t)(meta & 0x7Fu);
        assert(p + len <= end);
        p += len;
        if ((meta & LCD_CMD_DELAY) != 0u) {
            assert(p < end);
            st.delay_count++;
            st.total_delay_ms += *p++;
        }
        if (st.cmd_count == 0) st.first_cmd = cmd;
        st.last_cmd = cmd;
        st.cmd_count++;
    }
    assert(p < end && *p == 0x00u);
    assert((size_t)(p - (end - max_bytes)) + 1u == max_bytes);
    return st;
}

int main(void) {
    stream_stats_t st7789 = walk_stream(s_st7789_init, sizeof(s_st7789_init));
    assert(st7789.cmd_count == 13 && st7789.delay_count == 1 && st7789.total_delay_ms == 130);
    assert(st7789.first_cmd == 0xB7 && st7789.last_cmd == 0x13);

    stream_stats_t gc9107 = walk_stream(s_gc9107_init, sizeof(s_gc9107_init));
    assert(gc9107.cmd_count == 18 && gc9107.delay_count == 3 && gc9107.total_delay_ms == 130);
    assert(gc9107.first_cmd == 0x11 && gc9107.last_cmd == 0xC7);

    stream_stats_t gc9a01 = walk_stream(s_gc9a01_init, sizeof(s_gc9a01_init));
    assert(gc9a01.cmd_count == 38 && gc9a01.delay_count == 1 && gc9a01.total_delay_ms == 120);
    assert(gc9a01.first_cmd == 0x11 && gc9a01.last_cmd == 0x35);

    stream_stats_t ili9342c = walk_stream(s_ili9342c_init, sizeof(s_ili9342c_init));
    assert(ili9342c.cmd_count == 10 && ili9342c.delay_count == 1 && ili9342c.total_delay_ms == 120);
    assert(ili9342c.first_cmd == 0x11 && ili9342c.last_cmd == 0xB6);

    stream_stats_t ili9341 = walk_stream(s_ili9341_init, sizeof(s_ili9341_init));
    assert(ili9341.cmd_count == 17 && ili9341.delay_count == 1 && ili9341.total_delay_ms == 120);
    assert(ili9341.first_cmd == 0xCF && ili9341.last_cmd == 0x11);
    return 0;
}
"""
    )
    _compile_and_run_c11(c_src, tmp_path, "panel_streams")


def test_board_capability_auto_derivation_matrix() -> None:
    """Verify CMake auto-derivation yields exact hardware flags across all 30 boards."""
    board_dirs = sorted(
        d for d in BOARDS_DIR.iterdir() if d.is_dir() and (d / "board.json").exists()
    )
    assert len(board_dirs) == 30

    four_mb_boards = []
    for d in board_dirs:
        caps = _derive_board_caps(d)
        if caps["PYLOTOS_FLASH_MB"] <= 4:
            four_mb_boards.append(d.name)
        # Mutual exclusion sanity: SPI LCD and OLED never both true
        assert not (caps["PYLOTOS_HAS_SPI_LCD"] and caps["PYLOTOS_HAS_OLED"]), d.name
        if caps["PYLOTOS_HAS_SPI_LCD"]:
            assert sum(
                caps[p]
                for p in (
                    "PYLOTOS_PANEL_ST7789V2",
                    "PYLOTOS_PANEL_ILI9342C",
                    "PYLOTOS_PANEL_ILI9341",
                    "PYLOTOS_PANEL_GC9107",
                    "PYLOTOS_PANEL_GC9A01",
                )
            ) == 1, f"{d.name} must derive exactly one SPI LCD panel family"

    assert len(four_mb_boards) == 14

    nanoc6 = _derive_board_caps(BOARDS_DIR / "m5stack_nanoc6")
    assert nanoc6["PYLOTOS_HAS_DISPLAY"] == 0
    assert nanoc6["PYLOTOS_HAS_SPI_LCD"] == 0
    assert nanoc6["PYLOTOS_HAS_OLED"] == 0
    assert nanoc6["PYLOTOS_HAS_AXP_PMIC"] == 0
    assert nanoc6["PYLOTOS_HAS_POWER_DRIVER"] == 0
    assert nanoc6["PYLOTOS_HAS_SDCARD"] == 0
    assert nanoc6["PYLOTOS_HAS_AUDIO"] == 0
    assert nanoc6["PYLOTOS_HAS_TOUCH"] == 0

    adv = _derive_board_caps(BOARDS_DIR / "m5stack_cardputer_adv")
    assert adv["PYLOTOS_FLASH_MB"] == 8
    assert adv["PYLOTOS_HAS_SPI_LCD"] == 1
    assert adv["PYLOTOS_PANEL_ST7789V2"] == 1
    assert adv["PYLOTOS_PANEL_GC9A01"] == 0
    assert adv["PYLOTOS_HAS_OLED"] == 0
    assert adv["PYLOTOS_HAS_AXP_PMIC"] == 0
    assert adv["PYLOTOS_HAS_POWER_DRIVER"] == 1
    assert adv["PYLOTOS_HAS_SDCARD"] == 1
    assert adv["PYLOTOS_HAS_I2S_AUDIO"] == 1
    assert adv["PYLOTOS_HAS_BUZZER"] == 0
    assert adv["PYLOTOS_HAS_KBD_TCA8418"] == 1
    assert adv["PYLOTOS_HAS_KBD_74HC138"] == 0
    assert adv["PYLOTOS_HAS_TOUCH"] == 0

    core2 = _derive_board_caps(BOARDS_DIR / "m5stack_core2")
    assert core2["PYLOTOS_HAS_AXP192"] == 1
    assert core2["PYLOTOS_HAS_AXP2101"] == 1
    assert core2["PYLOTOS_PANEL_ILI9342C"] == 1
    assert core2["PYLOTOS_HAS_TOUCH_FT_CST"] == 1

    cores3 = _derive_board_caps(BOARDS_DIR / "m5stack_cores3")
    assert cores3["PYLOTOS_HAS_AXP192"] == 0
    assert cores3["PYLOTOS_HAS_AXP2101"] == 1

    for oled_board in ("heltec_wifi_lora_32_v3", "generic_esp32c3_oled_042"):
        c = _derive_board_caps(BOARDS_DIR / oled_board)
        assert c["PYLOTOS_HAS_DISPLAY"] == 1
        assert c["PYLOTOS_HAS_OLED"] == 1
        assert c["PYLOTOS_HAS_SPI_LCD"] == 0

    tdeck = _derive_board_caps(BOARDS_DIR / "lilygo_t_deck")
    assert tdeck["PYLOTOS_HAS_KBD_TDECK"] == 1
    assert tdeck["PYLOTOS_HAS_TOUCH_GT911"] == 1
    assert tdeck["PYLOTOS_HAS_TRACKBALL"] == 1

    cyd = _derive_board_caps(BOARDS_DIR / "cyd_esp32_2432s028")
    assert cyd["PYLOTOS_PANEL_ILI9341"] == 1
    assert cyd["PYLOTOS_HAS_TOUCH_XPT2046"] == 1

    dial = _derive_board_caps(BOARDS_DIR / "m5stack_dial")
    assert dial["PYLOTOS_PANEL_GC9A01"] == 1
    assert dial["PYLOTOS_HAS_ENCODER"] == 1
    assert dial["PYLOTOS_HAS_BUZZER"] == 1
    assert dial["PYLOTOS_HAS_TOUCH_FT_CST"] == 1


def test_sdkconfig_layering_and_valid_idf_v556_keys() -> None:
    """Verify sdkconfig.common, sdkconfig.4mb_slim, and sdkconfig.c6_4mb_nimble invariants."""
    common = (BOARDS_DIR / "common" / "sdkconfig.common").read_text(encoding="utf-8")
    slim4 = (BOARDS_DIR / "common" / "sdkconfig.4mb_slim").read_text(encoding="utf-8")
    c6 = (BOARDS_DIR / "common" / "sdkconfig.c6_4mb_nimble").read_text(encoding="utf-8")

    # Curated common CA bundle (replaces full 69 KiB bundle)
    assert "CONFIG_MBEDTLS_CERTIFICATE_BUNDLE=y" in common
    assert "CONFIG_MBEDTLS_CERTIFICATE_BUNDLE_DEFAULT_FULL=n" in common
    assert "CONFIG_MBEDTLS_CERTIFICATE_BUNDLE_DEFAULT_CMN=y" in common
    assert "CONFIG_LOG_DEFAULT_LEVEL_WARN=y" in common

    # 4 MiB chip-agnostic slimming
    assert "CONFIG_COMPILER_OPTIMIZATION_SIZE=y" in slim4
    assert "CONFIG_COMPILER_OPTIMIZATION_CHECKS_SILENT=y" in slim4
    assert "CONFIG_COMPILER_OPTIMIZATION_ASSERTIONS_DISABLE=y" in slim4
    assert "CONFIG_ESP_ERR_TO_NAME_LOOKUP=n" in slim4

    # C6 overlay uses valid ESP-IDF v5.5.6 Kconfig names (none of the 6 invalid legacy keys)
    assert "CONFIG_LIBC_NEWLIB_NANO_FORMAT=n" in c6
    assert "CONFIG_BT_NIMBLE_ENABLED=y" in c6
    for removed_key in (
        "CONFIG_NEWLIB_NANO_FORMAT=",
        "CONFIG_MBEDTLS_KEY_EXCHANGE_RSA_ENABLED=",
        "CONFIG_MBEDTLS_KEY_EXCHANGE_DHE_RSA_ENABLED=",
        "CONFIG_MBEDTLS_CIPHER_MODE_CFB=",
        "CONFIG_MBEDTLS_CIPHER_MODE_OFB=",
        "CONFIG_MBEDTLS_AES_ROM_TABLES=",
    ):
        assert removed_key not in c6, f"Deprecated/invalid key {removed_key} still in sdkconfig.c6_4mb_nimble"
        assert removed_key not in common, f"Deprecated/invalid key {removed_key} in sdkconfig.common"

    # Level 1 zero-loss 4 MiB & C6 flash slimming (keeps full BLE roles enabled)
    assert "CONFIG_LWIP_IPV6=n" in slim4
    assert "CONFIG_MBEDTLS_PSK_MODES=n" in slim4
    assert "CONFIG_LOG_TAG_LEVEL_IMPL_NONE=y" in slim4
    assert "CONFIG_MBEDTLS_ARIA_C=" not in slim4

    assert "CONFIG_BT_ENABLED=y" in c6
    for kept_disabled_role in (
        "CONFIG_BT_NIMBLE_ROLE_CENTRAL=n",
        "CONFIG_BT_NIMBLE_ROLE_PERIPHERAL=n",
        "CONFIG_BT_NIMBLE_ROLE_OBSERVER=n",
        "CONFIG_BT_NIMBLE_ROLE_BROADCASTER=n",
        "CONFIG_BT_NIMBLE_SECURITY_ENABLE=n",
    ):
        assert kept_disabled_role not in c6
    for stripped_nimble in (
        "CONFIG_BT_NIMBLE_DTM_MODE_TEST=n",
        "CONFIG_BT_NIMBLE_PRINT_ERR_NAME=n",
        "CONFIG_BT_NIMBLE_PROX_SERVICE=n",
        "CONFIG_BT_NIMBLE_DIS_SERVICE=n",
    ):
        assert stripped_nimble in c6

    m4mb = (REPO_ROOT / "kernel" / "manifest_4mb.py").read_text(encoding="utf-8")
    assert 'package("pylotos", base_path=".", opt=3)' in m4mb
    assert 'package("pylotos/ui", base_path="../libs/pylotos-sdk/src", opt=3)' in m4mb
    assert 'module("pylotos/wireless.py", base_path="../libs/pylotos-sdk/src", opt=3)' in m4mb
    assert 'module("pylotos/wired.py", base_path="../libs/pylotos-sdk/src", opt=3)' in m4mb
    assert 'module("main.py", base_path=".", opt=3)' in m4mb

    cmake = (BOARDS_DIR / "common" / "pylotos_common.cmake").read_text(encoding="utf-8")
    assert "MICROPY_PY_MACHINE_SDCARD=0" in cmake
    assert "MICROPY_HW_ENABLE_SDCARD=0" in cmake
    assert "MICROPY_PY_MACHINE_I2S=0" in cmake


def test_audio_gpio0_lockstep_and_wired_bugfixes() -> None:
    """Verify P0-11 audio GPIO 0 lockstep, dead-code removal, and Ethernet teardown ordering."""
    # P0-11: hal_tone.c checks >= 0 and all 7 audio board_init.c structs explicitly set -1
    tone_src = (REPO_ROOT / "drivers" / "audio" / "hal_tone.c").read_text(encoding="utf-8")
    assert "s_acfg.i2s_din_gpio >= 0" in tone_src
    assert "s_acfg.i2s_mclk_gpio >= 0" in tone_src
    assert "s_acfg.i2s_din_gpio > 0" not in tone_src
    assert "s_acfg.i2s_mclk_gpio > 0" not in tone_src

    audio_boards = [
        "m5stack_cardputer_adv",
        "m5stack_cardputer",
        "m5stack_core2",
        "m5stack_core_basic",
        "m5stack_dial",
        "m5stack_fire",
        "m5stack_stickc_plus2",
    ]
    for board in audio_boards:
        src = (BOARDS_DIR / board / "board_init.c").read_text(encoding="utf-8")
        m = re.search(r"static const hal_audio_cfg_t s_audio_cfg = \{(.*?)\};", src, re.S)
        assert m is not None, f"Missing s_audio_cfg in {board}"
        body = m.group(1)
        assert ".i2s_din_gpio =" in body, f"{board} missing explicit .i2s_din_gpio"
        assert ".i2s_mclk_gpio = -1" in body, f"{board} missing explicit .i2s_mclk_gpio = -1"

    # Dead param functions removed from hal_wired.h, hal_can_bus.c, hal_rs485.c
    for rel in (
        "drivers/include/hal_wired.h",
        "drivers/wired/hal_can_bus.c",
        "drivers/wired/hal_rs485.c",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for sym in (
            "hal_can_bus_set_param",
            "hal_can_bus_get_param",
            "hal_rs485_set_param",
            "hal_rs485_get_param",
        ):
            assert sym not in text, f"Dead symbol {sym} still in {rel}"

    # hal_net_detach_eth destroys esp_netif and clears present AFTER hal_net_route_set_link
    net_src = (REPO_ROOT / "drivers" / "wired" / "hal_net_wired.c").read_text(encoding="utf-8")
    detach_m = re.search(r"esp_err_t hal_net_detach_eth\(void\) \{(.*?)\n\}", net_src, re.S)
    assert detach_m is not None
    detach_body = detach_m.group(1)
    assert "esp_netif_destroy(" in detach_body
    idx_set_link = detach_body.index("hal_net_route_set_link(")
    idx_clear_present = detach_body.index(".present = false;")
    assert idx_clear_present > idx_set_link


@pytest.mark.parametrize(
    "rel_path,table_name",
    [
        ("cmodules/hal/mod_hal.c", "hal_module_globals_table"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_net_globals"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_ble_globals"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_espnow_globals"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_rf_globals"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_nfc_globals"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_ir_globals"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_gnss_globals"),
        ("cmodules/hal/mod_hal_wireless.c", "hal_802154_globals"),
        ("cmodules/hal/mod_hal_wired.c", "hal_can_globals"),
        ("cmodules/hal/mod_hal_wired.c", "hal_rs485_globals"),
    ],
)
def test_qstr_tables_unconditional(rel_path: str, table_name: str) -> None:
    """Every QSTR table in mod_hal*.c must stay 100% #if-free for hal.pyi parity."""
    src = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    m = re.search(rf"static const mp_rom_map_elem_t {table_name}\[\] = \{{(.*?)\n\}};", src, re.S)
    assert m is not None, f"Table {table_name} not found in {rel_path}"
    assert "#if" not in m.group(1), f"#if found inside {table_name} in {rel_path}"


def test_mod_hal_binding_hygiene() -> None:
    """Verify describe() dict size 14, shared hal_check_err, and ARG_* enums."""
    mod_hal = (REPO_ROOT / "cmodules" / "hal" / "mod_hal.c").read_text(encoding="utf-8")
    mod_w = (REPO_ROOT / "cmodules" / "hal" / "mod_hal_wireless.c").read_text(encoding="utf-8")
    mod_wired = (REPO_ROOT / "cmodules" / "hal" / "mod_hal_wired.c").read_text(encoding="utf-8")

    assert "mp_obj_t root = mp_obj_new_dict(14);" in mod_hal
    assert "wired_check_err" not in mod_wired
    assert "ARG_driver" in mod_w
    assert "ARG_bus_port" in mod_w
    assert "ARG_phy_addr" in mod_wired
    assert "ARG_listen_only" in mod_wired
    assert "ARG_turnaround" in mod_wired


def test_c11_standalone_stub_headers_compile_without_stddef_leak(tmp_path: Path) -> None:
    """All 4 M2-stubbed headers must compile standalone in strict ISO C11 without <stddef.h> leak."""
    stub_inc = tmp_path / "stub_idf"
    stub_inc.mkdir()
    (stub_inc / "esp_err.h").write_text(
        "#pragma once\n"
        "typedef int esp_err_t;\n"
        "#define ESP_OK 0\n"
        "#define ESP_ERR_NOT_SUPPORTED 0x106\n",
        encoding="utf-8",
    )

    matrix: list[tuple[str, list[str]]] = [
        (
            "hal_power_cfg.h",
            [
                "-DPYLOTOS_HAS_AXP192=0",
                "-DPYLOTOS_HAS_AXP2101=0",
                "-DPYLOTOS_HAS_AXP_PMIC=0",
                "-DPYLOTOS_HAS_POWER_DRIVER=0",
            ],
        ),
        (
            "hal_power_cfg.h",
            [
                "-DPYLOTOS_HAS_AXP192=1",
                "-DPYLOTOS_HAS_AXP2101=1",
                "-DPYLOTOS_HAS_AXP_PMIC=1",
                "-DPYLOTOS_HAS_POWER_DRIVER=1",
            ],
        ),
        (
            "hal_power_cfg.h",
            [
                "-DPYLOTOS_HAS_AXP192=0",
                "-DPYLOTOS_HAS_AXP2101=1",
                "-DPYLOTOS_HAS_AXP_PMIC=1",
                "-DPYLOTOS_HAS_POWER_DRIVER=1",
            ],
        ),
        (
            "hal_power_cfg.h",
            [
                "-DPYLOTOS_HAS_AXP192=1",
                "-DPYLOTOS_HAS_AXP2101=0",
                "-DPYLOTOS_HAS_AXP_PMIC=1",
                "-DPYLOTOS_HAS_POWER_DRIVER=1",
            ],
        ),
        (
            "hal_power_cfg.h",
            [
                "-DPYLOTOS_HAS_AXP192=0",
                "-DPYLOTOS_HAS_AXP2101=0",
                "-DPYLOTOS_HAS_AXP_PMIC=0",
                "-DPYLOTOS_HAS_POWER_DRIVER=1",
            ],
        ),
        (
            "hal_power_cfg.h",
            [
                "-DPYLOTOS_HAS_AXP192=1",
                "-DPYLOTOS_HAS_AXP2101=1",
                "-DPYLOTOS_HAS_AXP_PMIC=1",
                "-DPYLOTOS_HAS_POWER_DRIVER=0",
            ],
        ),
        ("hal_panel_cfg.h", ["-DPYLOTOS_HAS_DISPLAY=0"]),
        ("hal_panel_cfg.h", ["-DPYLOTOS_HAS_DISPLAY=1"]),
        ("hal_sdcard.h", ["-DPYLOTOS_HAS_SDCARD=0"]),
        ("hal_sdcard.h", ["-DPYLOTOS_HAS_SDCARD=1"]),
        ("hal_audio.h", ["-DPYLOTOS_HAS_I2S_AUDIO=0", "-DPYLOTOS_HAS_BUZZER=0"]),
        ("hal_audio.h", ["-DPYLOTOS_HAS_I2S_AUDIO=1", "-DPYLOTOS_HAS_BUZZER=0"]),
        ("hal_audio.h", ["-DPYLOTOS_HAS_I2S_AUDIO=0", "-DPYLOTOS_HAS_BUZZER=1"]),
        ("hal_audio.h", ["-DPYLOTOS_HAS_I2S_AUDIO=1", "-DPYLOTOS_HAS_BUZZER=1"]),
    ]

    env = os.environ.copy()
    env["TMPDIR"] = str(tmp_path)

    for idx, (header, defs) in enumerate(matrix):
        src = tmp_path / f"hdr_{idx}.c"
        obj = tmp_path / f"hdr_{idx}.o"
        src.write_text(f'#include "{header}"\n', encoding="utf-8")
        res = subprocess.run(
            [
                "gcc",
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-pedantic",
                "-c",
                *defs,
                f"-I{stub_inc}",
                f"-I{DRIVERS_INC}",
                str(src),
                "-o",
                str(obj),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert res.returncode == 0, f"{header} {' '.join(defs)} failed:\n{res.stderr}"
