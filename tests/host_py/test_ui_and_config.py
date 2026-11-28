"""Host unit tests for PylotOS Python OS layer (`config`, `post`, `ui`, `apps`, `tty`)."""

from __future__ import annotations

import importlib
import json
import os
import sys
import types


def _install_mock_firmware_modules(
    board_id: str = "m5stack_cardputer_adv",
    width: int = 240,
    height: int = 135,
    psram_bytes: int = 0,
):
    """Register deterministic `hal`, `sys_ota`, and `framebuf` mocks in `sys.modules`."""
    nvs_store: dict[tuple[str, str], str] = {}
    blits: list[tuple[int, int, int, int]] = []
    splash_updates: list[tuple[str, str, int, bool]] = []
    beeps: list[tuple[int, int, int]] = []
    backlight_history: list[int] = []

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "sdcard", "battery", "imu", "audio", "wifi", "ble"]
    if psram_bytes > 0:
        caps.append("psram")

    hal_mod.board_info = lambda: {
        "board_id": board_id,
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps
    hal_mod.describe = lambda: {
        "kernel_version": "0.1.0-test",
        "api_version": 2,
        "board_id": board_id,
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": {"heap_free_bytes": 196608, "psram_bytes": psram_bytes},
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }
    hal_mod.display_info = lambda: {
        "present": width > 0 and height > 0,
        "controller": "ST7789V2",
        "width": width,
        "height": height,
    }
    hal_mod.display_backlight = lambda pct: backlight_history.append(int(pct))
    hal_mod.display_fill = lambda _c: None
    hal_mod.display_blit = lambda _b, x, y, w, h: blits.append((x, y, w, h))
    hal_mod.boot_splash = lambda: splash_updates.append(("SPLASH", "", 0, True))
    hal_mod.boot_splash_progress = lambda s, d, p, ok=True: splash_updates.append((s, d, p, ok))
    hal_mod.power_status = lambda: {
        "pmic": "GPIO_ADC",
        "present": True,
        "battery_mv": 4080,
        "battery_pct": 91,
        "charging": False,
    }
    hal_mod.power_off = lambda: None
    hal_mod.i2c_scan = lambda _p=0: [0x18, 0x34, 0x68]
    hal_mod.input_poll = lambda: None
    hal_mod.input_matrix = lambda: (1 << 0) | (1 << 27)
    hal_mod.boot_btn_pressed = lambda: False
    hal_mod.beep = lambda f=880, ms=45, v=40: beeps.append((f, ms, v))
    hal_mod.nvs_get_str = lambda ns, k: nvs_store.get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (nvs_store.__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (nvs_store.pop((ns, k), None) is not None)

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "running_slot": "ota_0",
        "next_slot": "ota_1",
        "rollback_pending": False,
    }
    ota_mod.confirm_boot = lambda: None

    fb_mod = types.ModuleType("framebuf")
    fb_mod.RGB565 = 1

    class DummyFrameBuffer:
        def __init__(self, buf, w, h, fmt):
            self.buf = buf
            self.w = w
            self.h = h
            self.fmt = fmt

        def fill(self, _c):
            pass

        def rect(self, *_a):
            pass

        def fill_rect(self, *_a):
            pass

        def hline(self, *_a):
            pass

        def vline(self, *_a):
            pass

        def text(self, *_a):
            pass

    fb_mod.FrameBuffer = DummyFrameBuffer

    sys.modules["hal"] = hal_mod
    sys.modules["sys_ota"] = ota_mod
    sys.modules["framebuf"] = fb_mod
    if not hasattr(os, "statvfs"):
        os.statvfs = lambda _p: (4096, 4096, 480, 420, 420, 0, 0, 0, 0, 255)  # type: ignore[attr-defined]

    for mod_name in [m for m in list(sys.modules) if m == "pylot" or m.startswith("pylot.")]:
        sys.modules.pop(mod_name, None)

    return {
        "nvs": nvs_store,
        "blits": blits,
        "splash_updates": splash_updates,
        "beeps": beeps,
        "backlight": backlight_history,
    }


def test_config_store_nvs_persistence_and_masking() -> None:
    """Verify pre-flashed NVS config loading, updates, secret masking, and reset."""
    state = _install_mock_firmware_modules()
    # Simulate Web Flasher pre-provisioned NVS JSON string
    state["nvs"][("pylotos", "cfg")] = json.dumps(
        {"ver": 1, "wifi_ssid": "PreFlashedNet", "wifi_pass": "TopSecret", "brightness": 70}
    )

    cfg_mod = importlib.import_module("pylot.config")
    cfg = cfg_mod.cfg
    assert cfg.get("wifi_ssid") == "PreFlashedNet"
    assert cfg.get("wifi_pass") == "TopSecret"
    assert cfg.get("brightness") == 70
    assert cfg.get("hostname") == "pylot-cardputer-adv"

    masked = cfg.public_dict()
    assert masked["wifi_pass"] == "********"

    cfg.set("brightness", 100, save=True)
    assert state["backlight"][-1] == 100
    saved = json.loads(state["nvs"][("pylotos", "cfg")])
    assert saved["brightness"] == 100

    cfg.reset()
    assert cfg.get("wifi_ssid") == ""
    assert cfg.get("brightness") == 80


def test_post_self_test_and_canvas_modes() -> None:
    """Verify 7-stage POST checks on Cardputer ADV + tiled low-RAM fallback on 320x240."""
    state = _install_mock_firmware_modules(width=240, height=135, psram_bytes=0)
    post = importlib.import_module("pylot.post")
    canvas_mod = importlib.import_module("pylot.ui.canvas")

    cv = canvas_mod.Canvas()
    assert cv.present is True
    assert len(cv.buf) == 240 * 135 * 2  # Fits in single full-frame buffer!

    report = post.run_boot_post(cv)
    assert report["passed"] is True
    assert len(report["checks"]) == 7
    assert len(state["splash_updates"]) >= 8  # 7 checks + final 100% READY beside big logo
    assert len(state["beeps"]) == 1

    # Now verify a 320x240 board WITHOUT PSRAM (Core Basic) uses 60-row tiled bands!
    state2 = _install_mock_firmware_modules(
        board_id="m5stack_core_basic", width=320, height=240, psram_bytes=0
    )
    canvas_mod2 = importlib.import_module("pylot.ui.canvas")
    cv_tiled = canvas_mod2.Canvas()
    assert len(cv_tiled.buf) == 320 * 60 * 2
    cv_tiled.render(lambda c: c.fill(0))
    assert state2["blits"] == [(0, 0, 320, 60), (0, 60, 320, 60), (0, 120, 320, 60), (0, 180, 320, 60)]


def test_shell_screens_and_usb_tty_commands() -> None:
    """Exercise Launcher, Settings, Diagnostics, and `pylot>` USB CLI commands."""
    _install_mock_firmware_modules()
    os_mod = importlib.import_module("pylot.os")
    tty_mod = importlib.import_module("pylot.tty")
    theme = importlib.import_module("pylot.ui.theme")
    cfg = importlib.import_module("pylot.config").cfg

    shell = os_mod.PylotOSShell()
    shell.cv.render(lambda _c: shell._screens["launcher"].draw(shell.cv))

    # Navigate Launcher -> Settings (index 1) and press Enter
    launcher = shell._screens["launcher"]
    launcher.handle_event((theme.EVT_KEY_DOWN, theme.KEY_DOWN, "", 0, 0, 0), shell.cv)
    launcher.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
    assert shell.active_name == "settings"

    # Edit Primary SSID via TextInputModal on QWERTY keyboard
    settings = shell._screens["settings"]
    settings.menu.index = 3  # Primary SSID (after Back, Scan, Reconnect)
    settings.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
    assert settings.modal is not None
    for ch in "LabNet":
        settings.handle_event((theme.EVT_KEY_DOWN, ord(ch), ch, 0, 0, 0), shell.cv)
    settings.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
    assert cfg.get("wifi_ssid") == "LabNet"

    # Exercise Diagnostics modes (input matrix, color bars, I2C scanner, power)
    shell.open_screen("diagnostics")
    diag = shell._screens["diagnostics"]
    for mode_idx in (1, 2, 3, 4):
        diag.mode = "menu"
        diag.menu.index = mode_idx
        diag.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
        shell.cv.render(diag.draw)

    # Exercise USB TTY CLI commands
    out_help, act = tty_mod.execute_command("help", shell)
    assert "selftest" in out_help and act is None

    out_st, _ = tty_mod.execute_command("status", shell)
    assert "Cardputer ADV" in out_st

    out_post, _ = tty_mod.execute_command("selftest", shell)
    assert "ALL CHECKS PASSED" in out_post

    out_set, _ = tty_mod.execute_command("set brightness 60", shell)
    assert "60" in out_set and cfg.get("brightness") == 60

    _out_repl, act_repl = tty_mod.execute_command("repl", shell)
    assert act_repl == "repl"
