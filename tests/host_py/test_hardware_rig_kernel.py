"""Host verification tests for M4 C-HAL dynamic display, pin guard slot, overlays, and AppRunner cleanup."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVERS_INC = REPO_ROOT / "drivers" / "include"
KERNEL_DIR = REPO_ROOT / "kernel"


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


def test_pin_guard_display_slot_c11(tmp_path: Path) -> None:
    c_src = r"""
#include <assert.h>
#include "hal_pin_guard.h"

int main(void) {
    assert(HAL_PIN_GUARD_DISPLAY_SLOT == (HAL_PIN_GUARD_MAX_SLOTS - 3));
    assert(HAL_PIN_GUARD_DISPLAY_SLOT >= HAL_PIN_GUARD_WIRELESS_SLOTS);
    assert(HAL_PIN_GUARD_DISPLAY_SLOT < HAL_PIN_GUARD_CAN_SLOT);
    assert(HAL_PIN_GUARD_CAN_SLOT < HAL_PIN_GUARD_RS485_SLOT);
    assert(HAL_PIN_GUARD_RS485_SLOT < HAL_PIN_GUARD_MAX_SLOTS);

    hal_pin_guard_t g;
    hal_pin_guard_init(&g, hal_gpio_bit(0), hal_gpio_bit(12) | hal_gpio_bit(13) | hal_gpio_bit(14));

    assert(hal_pin_guard_claim(&g, HAL_PIN_GUARD_DISPLAY_SLOT, hal_gpio_bit(12) | hal_gpio_bit(13), false));
    assert(!hal_pin_guard_claim(&g, 0, hal_gpio_bit(13), false));
    assert(hal_pin_guard_claim(&g, HAL_PIN_GUARD_CAN_SLOT, hal_gpio_bit(14), false));

    hal_pin_guard_release(&g, HAL_PIN_GUARD_DISPLAY_SLOT);
    assert(hal_pin_guard_claim(&g, 0, hal_gpio_bit(13), false));
    return 0;
}
"""
    _compile_and_run_c11(c_src, tmp_path, "test_display_pin_guard")


def test_c_hal_dynamic_display_and_panel_invariants() -> None:
    panel_cfg = (DRIVERS_INC / "hal_panel_cfg.h").read_text(encoding="utf-8")
    for tok in ("HAL_PANEL_SH1106_I2C", "HAL_PANEL_SH1107_I2C", "hal_panel_unbind"):
        assert tok in panel_cfg

    panel_c = (REPO_ROOT / "drivers" / "display" / "panel_mipi_spi.c").read_text(encoding="utf-8")
    assert "#define OLED_MAX_PAGES 16" in panel_c
    assert "((77u * r8 + 150u * g8 + 29u * b8) >> 8) > 80u" in panel_c
    assert "HAL_PANEL_SH1106_I2C" in panel_c
    assert "HAL_PANEL_SH1107_I2C" in panel_c
    assert "free(s_oled_fb)" not in panel_c.replace("heap_caps_free(s_oled_fb)", "")
    unbind_match = re.search(
        r"void hal_panel_unbind\(void\)\s*\{.*?\n\}",
        panel_c,
        flags=re.DOTALL,
    )
    assert unbind_match is not None
    unbind_body = unbind_match.group(0)
    assert "#if PYLOTOS_HAS_OLED" in unbind_body
    assert "heap_caps_free(s_oled_fb);" in unbind_body

    mod_hal = (REPO_ROOT / "cmodules" / "hal" / "mod_hal.c").read_text(encoding="utf-8")
    for tok in (
        "CONFIG_PYLOT_HAL_DYNAMIC_DISPLAY",
        "hal_active_display(desc)",
        "hal_py_display_attach",
        "hal_py_display_detach",
        "MP_QSTR_display_attach",
        "MP_QSTR_display_detach",
        "HAL_PIN_GUARD_DISPLAY_SLOT",
    ):
        assert tok in mod_hal


def test_display_overlays_and_app_runner_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    from pylotos_sim.mock_hal import install_sim

    install_sim("seeed_xiao_esp32s3")
    if str(KERNEL_DIR) not in sys.path:
        sys.path.insert(0, str(KERNEL_DIR))

    for mod_name in list(sys.modules):
        if mod_name == "pylotos" or mod_name.startswith("pylotos."):
            monkeypatch.delitem(sys.modules, mod_name, raising=False)

    import hal
    from pylotos import overlays
    from pylotos.apps import app_runner

    cat = overlays.load_overlays()
    for oid in (
        "ext_oled_ssd1306_i2c",
        "ext_oled_sh1107_m5",
        "ext_tft_st7789_240x240",
        "xiao_round_gc9a01",
    ):
        assert oid in cat
        assert cat[oid]["subsystem"] == "display"

    assert overlays.validate_overlay(cat["xiao_round_gc9a01"], board_id="seeed_xiao_esp32s3") is True
    with pytest.raises(ValueError, match="incompatible"):
        overlays.validate_overlay(cat["xiao_round_gc9a01"], board_id="m5stack_core2")

    assert hal.display_info()["present"] is False
    res = overlays.apply_overlay("ext_oled_ssd1306_i2c")
    assert res["ok"] and res["subsystem"] == "display"
    assert hal.display_info()["present"] is True
    assert hal.display_info()["controller"] == "SSD1306"
    assert (hal.display_info()["width"], hal.display_info()["height"]) == (128, 64)

    overlays.remove_overlay("ext_oled_ssd1306_i2c")
    assert hal.display_info()["present"] is False

    calls: list[str] = []
    spy_hal = SimpleNamespace(
        wireless_reset_app_handles=lambda: calls.append("wireless_reset_app_handles"),
        wired_reset_app_handles=lambda: calls.append("wired_reset_app_handles"),
        audio_close=lambda: calls.append("audio_close"),
        display_detach=lambda: calls.append("display_detach"),
    )
    monkeypatch.setattr(app_runner, "hal", spy_hal)

    fake_runner = SimpleNamespace(
        _cancel_child_tasks=lambda: calls.append("_cancel_child_tasks"),
        _added_sys_paths=[],
        _modules_snapshot=None,
    )
    app_runner.AppRunnerScreen._teardown_isolation(fake_runner)
    assert calls == [
        "_cancel_child_tasks",
        "wireless_reset_app_handles",
        "wired_reset_app_handles",
        "audio_close",
        "display_detach",
    ]
