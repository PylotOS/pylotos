"""Host unit tests for dirty-band Canvas composition, PolicyEngine, and ConfirmDialog."""

from __future__ import annotations

import importlib
import sys
import types


def _install_pixel_framebuffer_mocks(width: int = 240, height: int = 135, psram_bytes: int = 0):
    """Install a real pixel-writing RGB565 FrameBuffer mock to test dirty-band hashing."""
    blits: list[tuple[int, int, int, int]] = []

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "wifi"]
    if psram_bytes > 0:
        caps.append("psram")

    def _buf_hash(buf, off=0, length=None):
        mv = memoryview(buf)
        if length is None:
            length = len(mv) - off
        h = 2166136261
        for b in mv[off : off + length]:
            h = ((h ^ b) * 16777619) & 0xFFFFFFFF
        return h

    hal_mod.has_cap = lambda c: c in caps
    hal_mod.buf_hash = _buf_hash
    hal_mod.display_info = lambda: {
        "present": True,
        "controller": "ST7789V2",
        "width": width,
        "height": height,
    }
    hal_mod.display_blit = lambda _b, x, y, w, h: blits.append((x, y, w, h))
    hal_mod.display_stream = lambda enable=None: False
    hal_mod.power_status = lambda: {"pmic": "NONE", "present": False}
    hal_mod.nvs_get_str = lambda _ns, _k: None
    hal_mod.nvs_set_str = lambda _ns, _k, _v: True
    hal_mod.nvs_erase = lambda _ns, _k: True
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0-test",
        "caps": list(caps),
    }
    hal_mod.describe = lambda: {
        "kernel_version": "0.1.0-test",
        "api_version": 2,
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": {
            "heap_free_bytes": 196608,
            "heap_min_free_bytes": 163840,
            "heap_largest_block_bytes": 131072,
            "dma_free_bytes": 180224,
            "dma_largest_block_bytes": 114688,
            "psram_bytes": psram_bytes,
            "oom_count": 0,
            "oom_last_size": 0,
            "oom_last_caps": 0,
        },
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "running_slot": "ota_0",
        "next_slot": "ota_1",
        "rollback_pending": False,
    }

    fb_mod = types.ModuleType("framebuf")
    fb_mod.RGB565 = 1

    class PixelFrameBuffer:
        """Minimal RGB565 FrameBuffer that actually writes bytes into `buf`."""

        def __init__(self, buf, w, h, _fmt):
            self.buf = buf
            self.w = w
            self.h = h

        def fill(self, col):
            lo = col & 0xFF
            hi = (col >> 8) & 0xFF
            pair = bytes((lo, hi))
            self.buf[: self.w * self.h * 2] = pair * (self.w * self.h)

        def fill_rect(self, x, y, w, h, col):
            lo = col & 0xFF
            hi = (col >> 8) & 0xFF
            x0 = max(0, x)
            y0 = max(0, y)
            x1 = min(self.w, x + w)
            y1 = min(self.h, y + h)
            if x1 <= x0 or y1 <= y0:
                return
            row_bytes = bytes((lo, hi)) * (x1 - x0)
            for py in range(y0, y1):
                off = (py * self.w + x0) * 2
                self.buf[off : off + len(row_bytes)] = row_bytes

        def rect(self, x, y, w, h, col):
            self.fill_rect(x, y, w, 1, col)
            self.fill_rect(x, y + h - 1, w, 1, col)
            self.fill_rect(x, y, 1, h, col)
            self.fill_rect(x + w - 1, y, 1, h, col)

        def hline(self, x, y, w, col):
            self.fill_rect(x, y, w, 1, col)

        def vline(self, x, y, h, col):
            self.fill_rect(x, y, 1, h, col)

        def text(self, s, x, y, col):
            # Stamp a deterministic signature for text inside the bounding box
            self.fill_rect(x, y, min(len(s) * 8, self.w - x), 8, (col ^ len(s)) & 0xFFFF)

    fb_mod.FrameBuffer = PixelFrameBuffer

    sys.modules["hal"] = hal_mod
    sys.modules["sys_ota"] = ota_mod
    sys.modules["framebuf"] = fb_mod
    for mod_name in [m for m in list(sys.modules) if m == "pylotos" or m.startswith("pylotos.")]:
        sys.modules.pop(mod_name, None)

    return blits


def test_compositor_skips_unchanged_bands_and_pushes_dirty_only() -> None:
    """Unchanged frames push 0 bands; partial updates push only touched bands."""
    blits = _install_pixel_framebuffer_mocks(width=240, height=135, psram_bytes=0)
    canvas_mod = importlib.import_module("pylotos.ui.canvas")
    cv = canvas_mod.Canvas()

    # 240x135 without PSRAM -> 16-row strip buffer (7680 B <= 8192 B), 9 bands total
    assert len(cv.buf) == 240 * 16 * 2
    assert len(cv.buf) <= 8192

    accent = {"col": 0x001F}

    def draw(c):
        c.fill(0x0000)
        # Lives strictly inside band 0 (y=2..10)
        c.fill_rect(4, 2, 40, 8, accent["col"])
        # Lives strictly inside band 3 (y=50..58)
        c.fill_rect(10, 50, 30, 8, 0x07E0)

    # Frame 1: cold cache -> all 9 bands pushed
    cv.render(draw)
    assert len(blits) == 9
    assert cv.stats["pushed"] == 9
    assert cv.stats["skipped"] == 0

    # Frame 2: identical content -> 0 bands pushed, 9 skipped
    blits.clear()
    cv.render(draw)
    assert blits == []
    assert cv.stats["skipped"] == 9

    # Frame 3: mutate only band 0 -> exactly 1 band (y=0, h=16) pushed
    accent["col"] = 0xF800
    cv.render(draw)
    assert blits == [(0, 0, 240, 16)]

    # Frame 4: invalidate() forces all 9 bands to be pushed again
    blits.clear()
    cv.invalidate()
    cv.render(draw)
    assert len(blits) == 9

    # Frame 5: force=True pushes all 9 bands even when unchanged (for USB screenshots)
    blits.clear()
    cv.render(draw, force=True)
    assert len(blits) == 9


def test_compositor_psram_full_frame_still_diffs_per_band() -> None:
    """PSRAM boards keep a full-frame buffer while still skipping unchanged 16-row bands."""
    blits = _install_pixel_framebuffer_mocks(width=320, height=240, psram_bytes=8 * 1024 * 1024)
    canvas_mod = importlib.import_module("pylotos.ui.canvas")
    cv = canvas_mod.Canvas()

    assert len(cv.buf) == 320 * 240 * 2

    y_bar = {"y": 0}

    def draw(c):
        c.fill(0x0000)
        c.fill_rect(0, y_bar["y"], 100, 8, 0xFFFF)

    cv.render(draw)
    assert len(blits) == 15

    blits.clear()
    cv.render(draw)
    assert blits == []

    # Move bar from band 0 to band 1 -> only bands 0 and 1 should blit
    y_bar["y"] = 18
    cv.render(draw)
    assert blits == [(0, 0, 320, 16), (0, 16, 320, 16)]


def test_policy_engine_allow_ask_and_hard_deny() -> None:
    """Verify read-only ALLOW, mutating ASK, and non-overridable credential DENY."""
    _install_pixel_framebuffer_mocks()
    pol_mod = importlib.import_module("pylotos.policy")
    eng = pol_mod.PolicyEngine()

    # Read-only operations allowed remotely
    dec, _ = eng.evaluate("board.describe", source="lan")
    assert dec == pol_mod.ALLOW
    dec, _ = eng.evaluate("sys.mem", source="lan")
    assert dec == pol_mod.ALLOW

    # Destructive / state-mutating operations require on-device confirmation
    for act in ("ota.flash", "nvs.reset", "power.off", "wifi.set"):
        dec, _ = eng.evaluate(act, target="slot", source="lan")
        assert dec == pol_mod.ASK

    # Protected credentials are hard-denied remotely
    for key in ("wifi_pass", "wifi2_pass", "bridge_pin", "ota_token", "ota_key", "custom_secret"):
        dec, _ = eng.evaluate("nvs.get", target=key, source="lan")
        assert dec == pol_mod.DENY

    # Session approval allows ASK actions, but NEVER overrides hard-denied secrets
    eng.session_allow_all = True
    dec, _ = eng.evaluate("ota.flash", source="lan")
    assert dec == pol_mod.ALLOW
    dec, _ = eng.evaluate("nvs.get", target="wifi_pass", source="lan")
    assert dec == pol_mod.DENY
    dec, _ = eng.evaluate("nvs.get", target="ota_key", source="lan")
    assert dec == pol_mod.DENY

    # Local interactive UI is always allowed
    dec, _ = eng.evaluate("nvs.get", target="wifi_pass", source="local")
    assert dec == pol_mod.ALLOW


def test_confirm_dialog_and_shell_modal_routing() -> None:
    """Verify ConfirmDialog Enter/Y approval, Esc/N denial, timeout, and shell routing."""
    _install_pixel_framebuffer_mocks()
    os_mod = importlib.import_module("pylotos.os")
    theme = importlib.import_module("pylotos.ui.theme")
    widgets = importlib.import_module("pylotos.ui.widgets")

    # Direct Y / N / Timeout tests
    results: list[bool] = []
    dlg_y = widgets.ConfirmDialog("ota.flash", target="v0.2.0", on_result=results.append)
    assert dlg_y.handle_event((theme.EVT_KEY_DOWN, ord("y"), "y", 0, 0, 0)) is True
    assert results == [True]

    dlg_n = widgets.ConfirmDialog("power.off", on_result=results.append)
    assert dlg_n.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ESC, "", 0, 0, 0)) is False
    assert results == [True, False]

    dlg_to = widgets.ConfirmDialog("nvs.reset", timeout_ms=5000, on_result=results.append)
    assert dlg_to.is_expired(now_ms=dlg_to._created_ms + 6000) is True
    assert results == [True, False, False]

    # Shell modal integration
    shell = os_mod.PylotOSShell()
    approved: list[bool] = []
    shell.request_confirmation("ota.flash", target="ota_1", on_result=approved.append)
    assert shell._modal is not None
    shell.cv.render(shell._draw_active)
    shell.inject_key(theme.KEY_ENTER)
    assert shell._modal is None
    assert approved == [True]
