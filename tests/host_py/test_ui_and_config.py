"""Host unit tests for PylotOS Python OS layer (`config`, `post`, `ui`, `apps`, `tty`)."""

from __future__ import annotations

import base64
import importlib
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest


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
    stream_state = {"enabled": False, "frames": [], "snaps": 0}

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
    mem_snapshot = {
        "heap_free_bytes": 196608,
        "heap_min_free_bytes": 163840,
        "heap_largest_block_bytes": 131072,
        "dma_free_bytes": 180224,
        "dma_largest_block_bytes": 114688,
        "psram_bytes": psram_bytes,
        "oom_count": 0,
        "oom_last_size": 0,
        "oom_last_caps": 0,
    }

    def _buf_hash(buf, off=0, length=None):
        mv = memoryview(buf)
        if length is None:
            length = len(mv) - off
        h = 2166136261
        for b in mv[off : off + length]:
            h = ((h ^ b) * 16777619) & 0xFFFFFFFF
        return h

    hal_mod.mem_info = lambda: dict(mem_snapshot)
    hal_mod.buf_hash = _buf_hash
    hal_mod.describe = lambda: {
        "kernel_version": "0.1.0-test",
        "api_version": 2,
        "board_id": board_id,
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": dict(mem_snapshot),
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
    def _display_stream(enable=None):
        if enable is not None:
            stream_state["enabled"] = bool(enable) and width > 0 and height > 0
        return stream_state["enabled"]

    def _display_blit(_b, x, y, w, h):
        blits.append((x, y, w, h))
        if stream_state["enabled"]:
            stream_state["frames"].append((x, y, w, h))

    hal_mod.display_blit = _display_blit
    hal_mod.display_stream = _display_stream
    hal_mod.display_emit_frame = lambda _b, x, y, w, h: (
        stream_state["frames"].append((x, y, w, h)) is None
    )
    hal_mod.display_emit_snap = lambda: (
        stream_state.__setitem__("snaps", stream_state["snaps"] + 1) is None
    )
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

    for mod_name in [m for m in list(sys.modules) if m == "pylotos" or m.startswith("pylotos.")]:
        sys.modules.pop(mod_name, None)

    return {
        "nvs": nvs_store,
        "blits": blits,
        "splash_updates": splash_updates,
        "beeps": beeps,
        "backlight": backlight_history,
        "stream": stream_state,
    }


def test_config_store_nvs_persistence_and_masking() -> None:
    """Verify pre-flashed NVS config loading, updates, secret masking, and reset."""
    state = _install_mock_firmware_modules()
    # Simulate Web Flasher pre-provisioned NVS JSON string
    state["nvs"][("pylotos", "cfg")] = json.dumps(
        {
            "ver": 1,
            "wifi_ssid": "PreFlashedNet",
            "wifi_pass": "TopSecret",
            "ota_key": "FleetKey42",
            "brightness": 70,
        }
    )

    cfg_mod = importlib.import_module("pylotos.config")
    cfg = cfg_mod.cfg
    assert cfg.get("wifi_ssid") == "PreFlashedNet"
    assert cfg.get("wifi_pass") == "TopSecret"
    assert cfg.get("ota_key") == "FleetKey42"
    assert cfg.get("lan_ota") is True
    assert cfg.get("brightness") == 70
    assert cfg.get("hostname") == "pylot-cardputer-adv"

    masked = cfg.public_dict()
    assert masked["wifi_pass"] == "********"
    assert masked["ota_key"] == "********"

    cfg.set("brightness", 100, save=True)
    assert state["backlight"][-1] == 100
    saved = json.loads(state["nvs"][("pylotos", "cfg")])
    assert saved["brightness"] == 100

    cfg.reset()
    assert cfg.get("wifi_ssid") == ""
    assert cfg.get("brightness") == 80


def test_post_self_test_and_canvas_modes() -> None:
    """Verify 7-stage POST checks + 16-row strip mode (no PSRAM) and full-frame mode (PSRAM)."""
    state = _install_mock_firmware_modules(width=240, height=135, psram_bytes=0)
    post = importlib.import_module("pylotos.post")
    canvas_mod = importlib.import_module("pylotos.ui.canvas")

    cv = canvas_mod.Canvas()
    assert cv.present is True
    assert len(cv.buf) == 240 * 16 * 2  # Compact 16-row strip buffer without PSRAM

    report = post.run_boot_post(cv)
    assert report["passed"] is True
    assert len(report["checks"]) == 7
    assert len(state["splash_updates"]) >= 8  # 7 checks + final 100% READY beside big logo
    assert len(state["beeps"]) == 1

    # Verify a 320x240 board WITHOUT PSRAM (Core Basic) uses 16-row strips (15 bands)
    state2 = _install_mock_firmware_modules(
        board_id="m5stack_core_basic", width=320, height=240, psram_bytes=0
    )
    canvas_mod2 = importlib.import_module("pylotos.ui.canvas")
    cv_tiled = canvas_mod2.Canvas()
    assert len(cv_tiled.buf) == 320 * 16 * 2
    cv_tiled.render(lambda c: c.fill(0))
    assert len(state2["blits"]) == 15
    assert state2["blits"][0] == (0, 0, 320, 16)
    assert state2["blits"][-1] == (0, 224, 320, 16)

    # Verify a 320x240 board WITH PSRAM (Core2) uses a full-frame buffer
    _install_mock_firmware_modules(
        board_id="m5stack_core2", width=320, height=240, psram_bytes=8 * 1024 * 1024
    )
    canvas_mod3 = importlib.import_module("pylotos.ui.canvas")
    cv_psram = canvas_mod3.Canvas()
    assert len(cv_psram.buf) == 320 * 240 * 2


def test_shell_screens_and_usb_tty_commands() -> None:
    """Exercise Launcher, Settings, Diagnostics, and `pylot>` USB CLI commands."""
    _install_mock_firmware_modules()
    os_mod = importlib.import_module("pylotos.os")
    tty_mod = importlib.import_module("pylotos.tty")
    theme = importlib.import_module("pylotos.ui.theme")
    cfg = importlib.import_module("pylotos.config").cfg

    shell = os_mod.PylotOSShell()
    shell.cv.render(lambda _c: shell._screens["launcher"].draw(shell.cv))

    # Navigate Launcher -> Settings (index 1) and press Enter
    launcher = shell._screens["launcher"]
    launcher.handle_event((theme.EVT_KEY_DOWN, theme.KEY_DOWN, "", 0, 0, 0), shell.cv)
    launcher.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
    assert shell.active_name == "settings"

    # Open Network & IP category in Control Center and edit Primary SSID via TextInputModal
    settings = shell._screens["settings"]
    settings.open_category("network", cv=shell.cv)
    assert settings._sub_app is not None
    # Focus the Primary SSID TextField (`id="wifi_ssid"`)
    fl = settings._sub_app._focus_lists[0]
    ssid_idx = next(i for i, w in enumerate(fl) if w.id == "wifi_ssid")
    settings._sub_app.focus_idx = ssid_idx
    settings.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
    assert settings._sub_app._modal is not None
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
    assert "maxblk" in out_st

    out_mem, _ = tty_mod.execute_command("mem", shell)
    assert "largest block" in out_mem and "Display:" in out_mem

    out_mem_json, _ = tty_mod.execute_command("mem json", shell)
    mem_obj = json.loads(out_mem_json)
    assert mem_obj["heap"]["heap_largest_block_bytes"] == 131072
    assert "display" in mem_obj

    out_post, _ = tty_mod.execute_command("selftest", shell)
    assert "ALL CHECKS PASSED" in out_post

    out_set, _ = tty_mod.execute_command("set brightness 60", shell)
    assert "60" in out_set and cfg.get("brightness") == 60

    # Exercise USB display streaming, screenshot, and remote key injection
    out_shot, _ = tty_mod.execute_command("screenshot", shell)
    assert "240x135" in out_shot

    out_son, _ = tty_mod.execute_command("stream on", shell)
    assert "ON" in out_son

    out_soff, _ = tty_mod.execute_command("stream off", shell)
    assert "OFF" in out_soff

    out_key, _ = tty_mod.execute_command("key home", shell)
    assert out_key == "" and shell.active_name == "launcher"

    out_splash, _ = tty_mod.execute_command("splash", shell)
    assert "Replayed" in out_splash

    out_ota, _ = tty_mod.execute_command("ota status", shell)
    ota_obj = json.loads(out_ota)
    assert ota_obj["service"] == "pylotos-ota"
    assert ota_obj["lan_port"] == 8266

    _out_repl, act_repl = tty_mod.execute_command("repl", shell)
    assert act_repl == "repl"


def _encode_rle565_ref(pixels: list[int]) -> bytes:
    """Reference RLE-565 encoder matching `drivers/display/panel_mipi_spi.c`."""
    out = bytearray()
    total = len(pixels)
    i = 0
    while i < total:
        px = pixels[i]
        run = 1
        while run < 128 and (i + run) < total and pixels[i + run] == px:
            run += 1
        if run >= 2:
            out.append(0x80 | (run - 1))
            out.append(px & 0xFF)
            out.append((px >> 8) & 0xFF)
            i += run
        else:
            lit = 1
            while lit < 128 and (i + lit) < total:
                if (i + lit + 1) < total and pixels[i + lit] == pixels[i + lit + 1]:
                    break
                lit += 1
            out.append(lit - 1)
            for k in range(lit):
                lp = pixels[i + k]
                out.append(lp & 0xFF)
                out.append((lp >> 8) & 0xFF)
            i += lit
    return bytes(out)


def test_js_rle565_decoder_and_stream_splitter() -> None:
    """Verify `website/fb_stream.js` decodes C RLE-565 packets and isolates TTY text."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed")

    # 16x10 test image: 130 midnight pixels (>128 run!), 3 distinct literals, 27 cyan pixels
    pixels = [0x0884] * 130 + [0xF4E1, 0x166A, 0xFFDF] + [0x3DFF] * 27
    assert len(pixels) == 16 * 10
    b64 = base64.b64encode(_encode_rle565_ref(pixels)).decode("ascii")
    packet = f"@@PYFB:R,240,135,10,20,16,10,{b64}\r\n"

    fb_js = (Path(__file__).resolve().parent.parent.parent / "website" / "fb_stream.js").as_posix()
    script = f"""
const fb = require({json.dumps(fb_js)});
const texts = [];
const pkts = [];
const splitter = fb.createStreamSplitter((t) => texts.push(t), (p) => pkts.push(p));

// Feed prompt + arbitrarily fragmented frame packet + fill + snap + trailing status
const stream = "pylot> " + {json.dumps(packet)} + "@@PYFB:F,240,135,F4E1\\r\\n@@PYFB:S,240,135\\r\\nOK\\r\\n";
for (let i = 0; i < stream.length; i += 5) {{
  splitter.push(stream.slice(i, i + 5));
}}

if (pkts.length !== 3) throw new Error("Expected 3 packets, got " + pkts.length);
const r = pkts[0];
if (r.type !== "R" || r.x !== 10 || r.y !== 20 || r.w !== 16 || r.h !== 10) {{
  throw new Error("Bad R header");
}}
// Pixel 130 is COL_GOLD (0xF4E1 -> R=247, G=158, B=8)
const gOff = 130 * 4;
if (r.rgba[gOff] !== 247 || r.rgba[gOff + 1] !== 158 || r.rgba[gOff + 2] !== 8) {{
  throw new Error("Bad GOLD decode: " + Array.from(r.rgba.slice(gOff, gOff + 4)));
}}
// Pixel 159 is COL_CYAN (0x3DFF -> R=57, G=190, B=255)
const cOff = 159 * 4;
if (r.rgba[cOff] !== 57 || r.rgba[cOff + 1] !== 190 || r.rgba[cOff + 2] !== 255) {{
  throw new Error("Bad CYAN decode: " + Array.from(r.rgba.slice(cOff, cOff + 4)));
}}
if (pkts[1].type !== "F" || pkts[1].rgb565 !== 0xF4E1) throw new Error("Bad F packet");
if (pkts[2].type !== "S" || pkts[2].scrW !== 240) throw new Error("Bad S packet");
const joined = texts.join("");
if (joined.includes("@@PYFB")) throw new Error("Frame leaked into TTY: " + joined);
if (!joined.includes("pylot> ") || !joined.includes("OK")) {{
  throw new Error("Missing TTY text: " + JSON.stringify(joined));
}}
console.log("FB_STREAM_OK");
"""
    res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    assert "FB_STREAM_OK" in res.stdout
