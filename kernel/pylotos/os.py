"""Cooperative PylotOS shell orchestrating POST, LCD UI, Wi-Fi, and USB TTY (`pylotos.os`)."""

import hal

from pylotos._compat import (
    asleep_ms,
    asyncio,
    binascii,
    hard_reset,
    ticks_add,
    ticks_diff,
    ticks_ms,
)
from pylotos.admin import AdminController
from pylotos.apps.app_runner import AppRunnerScreen, consume_boot_once_app
from pylotos.config import cfg
from pylotos.events import TOPIC_INPUT_HOTKEY, TOPIC_POWER_BATTERY, TOPIC_WIFI_CHANGED, events
from pylotos.lan_ota import LanOtaServer
from pylotos.ota import ota_mgr
from pylotos.post import run_boot_post
from pylotos.services import services
from pylotos.telnet_srv import TelnetServer
from pylotos.tty import USBTTYService, execute_command
from pylotos.wifi import wifi

try:
    from pylotos.apps.diagnostics import DiagnosticsScreen
    from pylotos.apps.launcher import LauncherScreen
    from pylotos.apps.settings import ControlCenterScreen
    from pylotos.ui import theme
    from pylotos.ui.canvas import Canvas
    from pylotos.ui.widgets import ConfirmDialog, draw_footer, draw_status_bar
except ImportError:
    DiagnosticsScreen = None
    LauncherScreen = None
    ControlCenterScreen = None
    theme = None
    Canvas = None
    ConfirmDialog = None
    draw_footer = None
    draw_status_bar = None

try:
    from pylotos.captive_dns import captive_dns
except ImportError:
    captive_dns = None

try:
    from pylotos.git_sync import git_sync
except ImportError:
    git_sync = None

try:
    from pylotos.improv import improv_ble
except ImportError:
    improv_ble = None

try:
    from pylotos.mdns import mdns
except ImportError:
    mdns = None

try:
    from pylotos.tui import AdminTUI
except ImportError:
    AdminTUI = None

try:
    from pylotos.web_service import WebService
except ImportError:
    WebService = None


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


def _safe_hal(name, *args):
    fn = getattr(hal, name, None)
    return _safe(fn, *args) if fn is not None else None


class _HeadlessCanvas:
    """No-op Canvas substitute when `display_ui` is omitted from the firmware."""

    present = False
    width = 0
    height = 0
    frame_seq = 0
    buf = None
    _band_h = 0

    def render(self, fn=None, force=False):
        return None

    def invalidate(self):
        return None

    def capture_bands(self, fn=None, on_band=None):
        return None


class _HeadlessWebService:
    """No-op WebService substitute when all `sys_web` submodules are omitted."""

    running = False
    admin_running = False
    ssh_running = False

    def start(self):
        return False

    def stop(self):
        return None

    def sync_admin(self):
        return False

    def stop_admin(self):
        return None

    def sync_ssh(self):
        return False

    def stop_ssh(self):
        return None

    def stop_all(self):
        return None

    def pump_admin_requests(self, admin, lan_ota):
        return None

    def poll_ui_events(self, cb):
        return None

    def ssh_connected(self):
        return False

    def ssh_read(self, n=64):
        return b""

    def ssh_write(self, data):
        return 0

    def ssh_win_size(self):
        return (80, 24)

    def ssh_disconnect_client(self):
        return None


def _encode_rle_band_py(scr_w, scr_h, x, y, w, h, buf):
    """Pure-Python RLE-565 + Base64 fallback matching `panel_mipi_spi.c`."""
    mv, total, out, i = memoryview(buf), w * h, bytearray(), 0
    while i < total:
        lo0, hi0, run = mv[i * 2], mv[i * 2 + 1], 1
        while run < 128 and (i + run) < total:
            off = (i + run) * 2
            if mv[off] != lo0 or mv[off + 1] != hi0:
                break
            run += 1
        if run >= 2:
            out.append(0x80 | (run - 1))
            out.append(lo0)
            out.append(hi0)
            i += run
        else:
            lit = 1
            while lit < 128 and (i + lit) < total:
                off = (i + lit) * 2
                if (i + lit + 1) < total and mv[off] == mv[off + 2] and mv[off + 1] == mv[off + 3]:
                    break
                lit += 1
            out.append(lit - 1)
            end = i + lit
            while i < end:
                out.append(mv[i * 2])
                out.append(mv[i * 2 + 1])
                i += 1
    b64 = binascii.b2a_base64(bytes(out)).strip()
    return "@@PYFB:R,{},{},{},{},{},{},".format(scr_w, scr_h, x, y, w, h).encode("utf-8") + b64 + b"\r\n"


class PylotOSShell:
    """Main event-loop controller unifying display UI, Admin services, SSH TUI, and USB TTY."""

    def __init__(self):
        self.cv = Canvas() if Canvas is not None else _HeadlessCanvas()
        self.running = False
        self.exit_reason = "repl"
        self._dirty = True
        self.admin = AdminController(self)
        self._screens = {"apps": AppRunnerScreen(self)}
        if LauncherScreen is not None:
            self._screens["launcher"] = LauncherScreen(self)
        if ControlCenterScreen is not None:
            self._screens["settings"] = ControlCenterScreen(self)
        if DiagnosticsScreen is not None:
            self._screens["diagnostics"] = DiagnosticsScreen(self)
        self.active_name = "launcher" if "launcher" in self._screens else "apps"
        self._modal = None
        self._identify_until_ms = 0
        self.app_running = False
        self.app_stop_requested = False
        self.active_ui_app = None
        self._remote_keys = []
        self._ssh_tui = None
        self._ssh_cli_mode = False
        self._ssh_cli_buf = ""
        self.tty = USBTTYService(self)
        self.lan_ota = LanOtaServer(self)
        self.telnet = TelnetServer(self)
        self.web_svc = WebService(self) if WebService is not None else _HeadlessWebService()
        self.safe_mode = False
        self._post_health_ok = True
        self._boot_confirmed = False
        self._boot_fail_cleared = False
        self._last_activity_ms = ticks_ms()
        self._power_stage = "active"
        self._wifi_ps_active = False
        self._dfs_idle_active = False
        self._web_retry_after_ms = 0
        self._admin_retry_after_ms = 0
        self._ssh_retry_after_ms = 0

    def _has_active_net_servers(self):
        """Return True when any LAN/Web/Admin/SSH server is running and expects low latency."""
        ws = self.web_svc
        return bool(
            getattr(self.lan_ota, "is_running", False)
            or getattr(self.telnet, "is_running", False)
            or getattr(ws, "running", False)
            or getattr(ws, "admin_running", False)
            or getattr(ws, "ssh_running", False)
        )

    def wake_radio(self, now_ms=None):
        """Disable Wi-Fi modem-sleep and automatic light sleep on incoming LAN traffic."""
        if now_ms is not None:
            self._last_activity_ms = int(now_ms)
        if not self._wifi_ps_active and not self._dfs_idle_active:
            return False
        if self._wifi_ps_active:
            self._wifi_ps_active = False
            _safe(wifi.set_power_save, False)
        self._dfs_idle_active = False
        _safe_hal("pm_configure", 0, 80, False)
        return True

    def note_activity(self, now_ms=None):
        """Record user/remote interaction and immediately wake dimmed or sleeping display/radio."""
        self._last_activity_ms = ticks_ms() if now_ms is None else int(now_ms)
        if self._power_stage == "active":
            return False
        prev, self._power_stage = self._power_stage, "active"
        if prev == "sleep":
            _safe_hal("display_sleep", False)
        _safe_hal("display_backlight", int(cfg.get("brightness", 80) or 80))
        self.wake_radio()
        self._dirty = True
        return True

    def update_idle_power(self, now_ms=None):
        """Enforce `cfg.get('sleep_sec', 120)`: 50% dim, 100% display sleep + safe battery PM."""
        sleep_sec = int(cfg.get("sleep_sec", 120) or 0)
        if sleep_sec <= 0 or ota_mgr.busy or ota_mgr.stage == "rebooting":
            return self._power_stage
        idle_ms = ticks_diff(ticks_ms() if now_ms is None else int(now_ms), self._last_activity_ms)
        full_ms = sleep_sec * 1000
        if idle_ms >= full_ms and self._power_stage != "sleep":
            self._power_stage = "sleep"
            if self.cv.present:
                _safe_hal("display_sleep", True) if hasattr(hal, "display_sleep") else _safe_hal("display_backlight", 0)
            pwr = _safe_hal("power_status") or {}
            if pwr.get("present") and int(pwr.get("battery_mv", 0) or 0) > 2500 and not pwr.get("charging"):
                allow_radio = bool(cfg.get("wifi_power_save", False)) or (not self._has_active_net_servers())
                if allow_radio and wifi.set_power_save(True):
                    self._wifi_ps_active = True
                if hasattr(hal, "pm_configure"):
                    try:
                        hal.pm_configure(0, 80, allow_radio)
                        self._dfs_idle_active = True
                    except Exception:
                        pass
        elif idle_ms >= (full_ms // 2) and self._power_stage == "active":
            self._power_stage = "dim"
            if self.cv.present:
                _safe_hal("display_backlight", max(5, int(cfg.get("brightness", 80) or 80) // 5))
        return self._power_stage

    def start_app(self, name_or_path, rollback_guard_ms=0):
        """Start an installed `/apps` application on the active display."""
        return self._screens["apps"].start_app(name_or_path, cv=self.cv, rollback_guard_ms=rollback_guard_ms)

    async def start_app_async(self, name_or_path, rollback_guard_ms=0, debug=False, stop_on_entry=False):
        """Stop any running app and start `name_or_path` asynchronously (optionally under ICD)."""
        return await self._screens["apps"].start_app_async(
            name_or_path,
            cv=self.cv,
            rollback_guard_ms=rollback_guard_ms,
            debug=debug,
            stop_on_entry=stop_on_entry,
        )

    async def stop_app(self):
        """Cooperatively stop the currently running app and return to UI."""
        return await self._screens["apps"].stop_app()

    def app_status(self):
        """Return active app lifecycle, telemetry, and heap-delta status dict."""
        return self._screens["apps"].get_app_state()

    def mark_dirty(self):
        self._dirty = True

    def show_identify(self, duration_ms=2500):
        """Show a temporary visual Locate/Identify overlay on the device display."""
        self._identify_until_ms = ticks_add(ticks_ms(), max(500, int(duration_ms)))
        self._dirty = True

    def _draw_identify(self, cv):
        if theme is None or draw_status_bar is None or draw_footer is None:
            return
        wf, binfo = wifi.status(), hal.board_info()
        cv.fill(theme.BG_MIDNIGHT)
        draw_status_bar(cv, "LOCATE DEVICE")
        draw_footer(cv, "LAN OTA Identify")
        cv.rect(8, 22, cv.width - 16, max(48, cv.height - 40), theme.GOLD)
        cv.text_center("PYLOTOS LOCATE!", 28, theme.GOLD_HI)
        cv.text_center(cfg.get("hostname", "") or binfo.get("board_id", ""), 46, theme.CYAN)
        cv.text_center(wf.get("ip", "") or binfo.get("board_name", ""), 62, theme.WHITE)

    def request_confirmation(self, action, target="", source="LAN", timeout_ms=30000, on_result=None):
        """Show an on-device confirmation modal for a sensitive action."""
        if ConfirmDialog is None:
            if callable(on_result):
                on_result(False)
            return None
        self._modal = ConfirmDialog(action, target=target, source=source, timeout_ms=timeout_ms, on_result=on_result)
        self._dirty = True
        return self._modal

    def _draw_active(self, cv):
        if ota_mgr.busy or ota_mgr.stage == "rebooting":
            ota_mgr.render_overlay(cv)
        elif self._modal is not None:
            self._modal.draw(cv)
        elif self._identify_until_ms and ticks_diff(self._identify_until_ms, ticks_ms()) > 0:
            self._draw_identify(cv)
        else:
            self._screens[self.active_name].draw(cv)

    def open_screen(self, name):
        if name == "sysinfo":
            self.active_name = "settings"
            scr = self._screens["settings"]
            scr.refresh()
            if getattr(scr, "_pin_modal", None) is None:
                scr.open_category("firmware", cv=self.cv)
            self._dirty = True
            return
        if name in self._screens:
            self.active_name = name
            if hasattr(self._screens[name], "refresh"):
                self._screens[name].refresh()
            self._dirty = True

    def rerun_post(self):
        run_boot_post(self.cv, redraw_logo=True)
        self.cv.invalidate()
        self._dirty = True

    def set_usb_stream(self, enable):
        """Enable or disable real-time USB display mirroring and push an initial frame."""
        if not self.cv.present or not hasattr(hal, "display_stream"):
            return False
        active = bool(hal.display_stream(bool(enable)))
        if active:
            self.push_current_frame()
        return active

    def push_current_frame(self):
        """Emit the current UI screen over USB immediately (without flicker when cached)."""
        if not self.cv.present:
            return False
        if not self._dirty and self.cv.buf is not None and self.cv._band_h == self.cv.height and hasattr(hal, "display_emit_frame"):
            hal.display_emit_frame(self.cv.buf, 0, 0, self.cv.width, self.cv.height)
            return True
        prev = hal.display_stream() if hasattr(hal, "display_stream") else False
        if not prev and hasattr(hal, "display_stream"):
            hal.display_stream(True)
        try:
            self._dirty = False
            self.cv.render(self._draw_active, force=True)
        finally:
            if not prev and hasattr(hal, "display_stream"):
                hal.display_stream(False)
        return True

    def capture_screenshot(self):
        """Transmit a complete display snapshot over USB followed by a `@@PYFB:S` marker."""
        if not self.push_current_frame():
            return False
        if hasattr(hal, "display_emit_snap"):
            hal.display_emit_snap()
        return True

    def render_now(self):
        """Synchronously flush dirty UI state to LCD (modals take priority over running apps)."""
        if self.cv.present and (self._modal is not None or not self.app_running) and not (ota_mgr.busy or ota_mgr.stage == "rebooting"):
            self._dirty = False
            self.cv.render(self._draw_active)

    def encode_rle_frame(self):
        """Render active UI (or running app) bands to an RLE-565 + Base64 payload for WLAN."""
        if not self.cv.present:
            return (0, 0, 0, b"")
        parts, enc_fn, scr_w, scr_h = [], getattr(hal, "display_encode_rle", None), self.cv.width, self.cv.height

        def _on_band(mv, x, y, w, h):
            parts.append(enc_fn(mv, x, y, w, h) if enc_fn is not None else _encode_rle_band_py(scr_w, scr_h, x, y, w, h, mv))

        draw_fn = (
            self._draw_active
            if (ota_mgr.busy or ota_mgr.stage == "rebooting" or self._modal is not None)
            else (getattr(self.cv, "_last_draw_fn", None) or self._draw_active)
        )
        try:
            self.cv.capture_bands(draw_fn, _on_band)
        except Exception:
            parts.clear()
            self.cv.capture_bands(self._draw_active, _on_band)
        parts.append("@@PYFB:S,{},{}\r\n".format(scr_w, scr_h).encode("utf-8"))
        if self.cv.frame_seq == 0:
            self.cv.frame_seq = 1
        return (int(self.cv.frame_seq), scr_w, scr_h, b"".join(parts))

    def inject_key(self, key_code):
        """Inject a synthetic navigation key event into the active modal, UI screen, or running app."""
        if theme is None or (not self.cv.present and self._modal is None):
            return False
        evt = (theme.EVT_KEY_DOWN, key_code, "", 0, 0, 0)
        if self._modal is not None:
            if self._modal.handle_event(evt) is not None:
                self._modal = None
                if self.app_running:
                    self.cv.invalidate()
            self._dirty = True
            return True
        if self.app_running:
            if len(self._remote_keys) < 8:
                self._remote_keys.append(evt)
            return True
        if key_code == theme.KEY_HOME:
            self.open_screen("launcher")
        else:
            self._screens[self.active_name].handle_event(evt, self.cv)
            self._dirty = True
        return True

    def poll_input(self):
        """Return next queued remote key or physical HAL input event for apps."""
        if self._remote_keys:
            return self._remote_keys.pop(0)
        return hal.input_poll() if hasattr(hal, "input_poll") else None

    def exit_to_repl(self):
        _safe_hal("display_stream", False)
        self.exit_reason, self.running = "repl", False
        if self.cv.present and theme is not None and draw_status_bar is not None:
            def _draw_repl_banner(c):
                c.fill(theme.BG_MIDNIGHT)
                draw_status_bar(c, "USB REPL Mode")
                c.text_center("MicroPython >>> Active", c.height // 2 - 10, theme.CYAN)
                c.text_center("Ctrl+D to restart UI", c.height // 2 + 6, theme.MUTED)
            self.cv.render(_draw_repl_banner)

    def _open_ssh_tui(self):
        cols, rows = self.web_svc.ssh_win_size()
        self._ssh_tui = AdminTUI(self, write_fn=self.web_svc.ssh_write, cols=cols, rows=rows, transport="ssh")
        self._ssh_tui.open()

    def poll_ssh_once(self):
        """Pump active Core 0 SSHv2 session (`AdminTUI` by default, `F9` switches to `pylot>` CLI)."""
        ws = self.web_svc
        if not ws.ssh_connected():
            if self._ssh_tui is not None:
                self._ssh_tui.active = False
                self._ssh_tui = None
            self._ssh_cli_mode, self._ssh_cli_buf = False, ""
            return None

        if self._ssh_tui is None and not self._ssh_cli_mode:
            if AdminTUI is None:
                self._ssh_cli_mode = True
                self.web_svc.ssh_write("pylot> ")
                return None
            self._open_ssh_tui()
        if self._ssh_tui is not None and self._ssh_tui.active:
            cols, rows = ws.ssh_win_size()
            self._ssh_tui.resize(cols, rows)

        data = ws.ssh_read(64)
        if not data:
            if self._ssh_tui is not None and self._ssh_tui.active and self._ssh_tui.flush_esc() == "exit":
                self._ssh_tui = None
                ws.ssh_disconnect_client()
            return None

        if self._ssh_tui is not None and self._ssh_tui.active:
            res = self._ssh_tui.feed(data)
            if res == "cli":
                self._ssh_tui, self._ssh_cli_mode, self._ssh_cli_buf = None, True, ""
                ws.ssh_write("\r\nPylotOS SSH CLI (type 'admin' for TUI, 'exit' to disconnect)\r\npylot> ")
            elif res in ("exit", "raw_repl"):
                self._ssh_tui = None
                ws.ssh_disconnect_client()
            elif res == "reboot":
                self._ssh_tui = None
                return "reboot"
            return None

        text = data.decode("utf-8", "ignore") if isinstance(data, (bytes, bytearray)) else str(data)
        for ch in text:
            code = ord(ch)
            if code in (0x03, 0x04):
                self._ssh_cli_mode = False
                ws.ssh_disconnect_client()
                return None
            if ch in ("\r", "\n"):
                ws.ssh_write("\r\n")
                line, self._ssh_cli_buf = self._ssh_cli_buf.strip(), ""
                if line.lower() in ("exit", "quit", "logout"):
                    self._ssh_cli_mode = False
                    ws.ssh_disconnect_client()
                    return None
                out, action = execute_command(line, self)
                if out:
                    ws.ssh_write(out.replace("\n", "\r\n") + "\r\n")
                if action == "tui":
                    if AdminTUI is None:
                        self.web_svc.ssh_write("AdminTUI module not compiled in firmware.\r\n")
                        self.web_svc.ssh_write("pylot> ")
                        return None
                    self._ssh_cli_mode = False
                    self._open_ssh_tui()
                    return None
                if action == "reboot":
                    return "reboot"
                ws.ssh_write("pylot> ")
            elif code in (0x08, 0x7F):
                if self._ssh_cli_buf:
                    self._ssh_cli_buf = self._ssh_cli_buf[:-1]
                    ws.ssh_write("\b \b")
            elif 0x20 <= code <= 0x7E:
                self._ssh_cli_buf += ch
                ws.ssh_write(ch)
        return None

    def _sync_net_svc(self, attr, want, running, start_fn, stop_fn, now):
        if want and not running:
            retry_at = getattr(self, attr)
            if retry_at == 0 or ticks_diff(now, retry_at) >= 0:
                setattr(self, attr, 0 if _safe(start_fn) else ticks_add(now, 60000))
        elif not want:
            setattr(self, attr, 0)
            if running:
                stop_fn()

    async def run_async(self):
        """Cooperative loop polling input, rendering LCD, serving Admin/SSH TUI, and USB TTY."""
        import sys_ota

        import pylotos
        from pylotos import app_store

        self.running, self._dirty = True, True
        boot_start_ms = last_status_ms = last_live_ms = ticks_ms()
        self.tty.print_prompt()

        if hasattr(sys_ota, "boot_fail_inc"):
            fails = int(_safe(sys_ota.boot_fail_inc) or 0)
            if fails >= 3:
                self.safe_mode = True
                app_store.log_buf.append("[SAFE MODE] {} consecutive resets; skipping boot_app".format(fails), "warn")

        wifi.start_rescue_ap_if_unconfigured()
        if wifi.is_ap_active():
            if captive_dns is not None:
                captive_dns.start()
            if improv_ble is not None and cfg.get("improv_ble_auto", False):
                improv_ble.start()

        boot_held = bool(_safe_hal("boot_btn_pressed"))
        if boot_held and _safe_hal("has_cap", "sdcard"):
            try:
                from pylotos import storage

                storage.mount_sd()
                sd_rec = storage.inspect_sd_recovery()
                if sd_rec.get("has_config") or sd_rec.get("has_recovery_bin"):
                    res = storage.apply_sd_recovery()
                    app_store.log_buf.append("[SD-RECOVERY] cfg={} rec={}".format(res.get("config_restored"), res.get("recovery_flashed")), "info")
            except Exception:
                pass

        if theme is not None:
            _safe(theme.theme_manager.set_theme, cfg.get("theme", "dark"))

        target_boot_app = consume_boot_once_app() or (cfg.get("boot_app", "") if cfg.get("boot_mode", "launcher") == "app" else "")
        if target_boot_app and not boot_held and not self.safe_mode:
            try:
                await self.start_app_async(target_boot_app, rollback_guard_ms=5000)
            except ImportError as exc:
                from pylotos import app_store

                app_store.log_buf.append(
                    "[AUTOSTART] paused {}: missing firmware module ({})".format(
                        target_boot_app, exc
                    ),
                    "warn",
                )
            except Exception as exc:
                app_store.log_buf.append("[AUTOSTART] skipped {}: {}".format(target_boot_app, exc), "warn")

        if not boot_held and not self.safe_mode:
            try:
                await services.start_boot_services()
            except Exception:
                pass

        last_wifi_sig = last_batt_sig = None

        try:
            while self.running:
                ota_active = ota_mgr.busy or ota_mgr.stage == "rebooting"
                modal_active = self._modal is not None
                suppress_ui = ota_active or (self.app_running and not modal_active)

                if (self.cv.present or modal_active) and (modal_active or not self.app_running) and hasattr(hal, "input_poll"):
                    while True:
                        evt = hal.input_poll()
                        if evt is None:
                            break
                        woke = self.note_activity()
                        if ota_active or (woke and self._modal is None):
                            continue
                        if self._modal is not None:
                            if not self.cv.present and theme is not None and evt[0] == theme.EVT_KEY_DOWN:
                                evt = (theme.EVT_KEY_DOWN, theme.KEY_ENTER, "y", 0, 0, 0)
                            if self._modal.handle_event(evt) is not None:
                                self._modal = None
                                if self.app_running:
                                    self.cv.invalidate()
                                    break
                        elif theme is not None and evt[0] == theme.EVT_KEY_DOWN and evt[1] in (theme.KEY_HOME, theme.KEY_MENU):
                            events.publish(TOPIC_INPUT_HOTKEY, {"key": evt[1]})
                            if evt[1] == theme.KEY_HOME:
                                self.open_screen("launcher")
                        else:
                            self._screens[self.active_name].handle_event(evt, self.cv)
                        self._dirty = True
                        if self.app_running and self._modal is None:
                            break

                if captive_dns is not None and captive_dns.is_running:
                    captive_dns.poll_once(4)

                now = ticks_ms()
                if not self._boot_fail_cleared and hasattr(sys_ota, "boot_fail_clear") and ticks_diff(now, boot_start_ms) >= 10000:
                    self._boot_fail_cleared = True
                    _safe(sys_ota.boot_fail_clear)
                if self._identify_until_ms and ticks_diff(self._identify_until_ms, now) <= 0:
                    self._identify_until_ms = 0
                    if not suppress_ui:
                        self._dirty = True
                if self._modal is not None and self._modal.is_expired(now):
                    self._modal = None
                    if self.app_running:
                        self.cv.invalidate()
                    elif not ota_active:
                        self._dirty = True

                scr = self._screens[self.active_name]
                if getattr(scr, "needs_live_refresh", False):
                    if ticks_diff(now, last_live_ms) >= 200:
                        last_live_ms = now
                        if not suppress_ui and self._power_stage != "sleep":
                            self._dirty = True
                elif ticks_diff(now, last_status_ms) >= 1000:
                    last_status_ms = now
                    self.update_idle_power(now)
                    wifi.poll()
                    net_up, wf_st = wifi.has_network(), wifi.status()
                    wf_sig = (bool(wf_st.get("connected")), bool(wf_st.get("ap_active")), wf_st.get("ip", ""))
                    if wf_sig != last_wifi_sig:
                        last_wifi_sig = wf_sig
                        events.publish(TOPIC_WIFI_CHANGED, wf_st)
                    pwr = _safe_hal("power_status")
                    if pwr and pwr.get("present"):
                        b_sig = (pwr.get("battery_pct"), bool(pwr.get("charging")))
                        if b_sig != last_batt_sig:
                            last_batt_sig = b_sig
                            events.publish(TOPIC_POWER_BATTERY, pwr)
                    if wifi.is_ap_active():
                        if captive_dns is not None and not captive_dns.is_running:
                            captive_dns.start()
                        if (
                            improv_ble is not None
                            and not improv_ble.is_running
                            and cfg.get("improv_ble_auto", False)
                        ):
                            improv_ble.start()
                    else:
                        if captive_dns is not None and captive_dns.is_running:
                            captive_dns.stop()
                        if wifi.is_connected() and improv_ble is not None and improv_ble.is_running:
                            improv_ble.stop()
                    if mdns is not None:
                        _safe(mdns.sync)
                    want_lan = bool(cfg.get("lan_ota", True)) and net_up
                    if want_lan and not self.lan_ota.is_running:
                        try:
                            await self.lan_ota.start()
                        except Exception:
                            pass
                    elif not want_lan and self.lan_ota.is_running:
                        await self.lan_ota.stop()

                    want_telnet = bool(cfg.get("telnet_enabled", False)) and net_up
                    want_tport = int(cfg.get("telnet_port", 23) or 23)
                    if want_telnet and (not self.telnet.is_running or self.telnet.bound_port != want_tport):
                        try:
                            if self.telnet.is_running:
                                await self.telnet.stop()
                            await self.telnet.start(port=want_tport)
                        except Exception:
                            pass
                    elif not want_telnet and self.telnet.is_running:
                        await self.telnet.stop()

                    ws = self.web_svc
                    want_web = bool(cfg.get("web_ui", True)) and net_up
                    self._sync_net_svc("_web_retry_after_ms", want_web, ws.running, ws.start, ws.stop, now)
                    if want_web and ws.running and self.active_ui_app is None and not self.app_running:
                        _safe(ws.publish_system_snapshot)
                    self._sync_net_svc("_admin_retry_after_ms", bool(cfg.get("admin_enabled", True)) and net_up, ws.admin_running, ws.sync_admin, ws.stop_admin, now)
                    self._sync_net_svc("_ssh_retry_after_ms", bool(cfg.get("ssh_enabled", False)) and net_up, ws.ssh_running, ws.sync_ssh, ws.stop_ssh, now)

                    if (
                        not ota_active
                        and wifi.is_connected()
                        and git_sync is not None
                        and git_sync.should_poll(now, True)
                    ):
                        try:
                            await git_sync.sync_async(force=False, shell=self)
                        except Exception:
                            pass
                    if not suppress_ui and self._power_stage != "sleep":
                        self._dirty = True

                if self.web_svc.admin_running:
                    _safe(self.web_svc.pump_admin_requests, self.admin, self.lan_ota)
                if self.poll_ssh_once() == "reboot":
                    hard_reset()

                if self.cv.present and self._dirty and self._power_stage != "sleep" and not ota_active and (self._modal is not None or not self.app_running):
                    self._dirty = False
                    self.cv.render(self._draw_active)

                if not self._boot_confirmed and self._post_health_ok:
                    self._boot_confirmed = True
                    _safe(pylotos.safe_boot_check, True)

                tty_act = self.tty.poll_once()
                if tty_act in ("repl", "raw_repl"):
                    _safe_hal("display_stream", False)
                    self.exit_reason = tty_act
                    if tty_act == "repl":
                        self.exit_to_repl()
                    else:
                        self.running = False
                    break
                if tty_act == "reboot":
                    hard_reset()

                await asleep_ms(25)
        finally:
            if captive_dns is not None:
                captive_dns.stop()
            if improv_ble is not None:
                improv_ble.stop()
            if mdns is not None:
                mdns.stop()
            self.web_svc.stop_all()
            await self.telnet.stop()
            await self.lan_ota.stop()


def start(skip_post=False):
    """Boot PylotOS: run POST self-test, honor `boot_mode`, and start async shell."""
    import pylotos

    cfg.reload()
    shell = PylotOSShell()
    shell._post_health_ok = True if skip_post else bool(run_boot_post(shell.cv).get("health_ok", True))

    mode = cfg.get("boot_mode", "launcher")
    if mode == "repl":
        pylotos.safe_boot_check(health_ok=shell._post_health_ok)
        shell.exit_to_repl()
        return "repl"

    if mode == "app":
        shell.open_screen("apps")

    asyncio.run(shell.run_async())
    return shell.exit_reason
