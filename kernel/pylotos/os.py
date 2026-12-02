"""Cooperative PylotOS shell orchestrating POST, LCD UI, Wi-Fi, and USB TTY (`pylotos.os`)."""

try:
    import asyncio
except ImportError:
    import uasyncio as asyncio  # type: ignore

try:
    import binascii
except ImportError:
    import ubinascii as binascii  # type: ignore

import time

import hal

from pylotos.admin import AdminController
from pylotos.apps.app_runner import AppRunnerScreen, consume_boot_once_app
from pylotos.apps.diagnostics import DiagnosticsScreen
from pylotos.apps.launcher import LauncherScreen
from pylotos.apps.settings import ControlCenterScreen
from pylotos.captive_dns import captive_dns
from pylotos.config import cfg
from pylotos.events import (
    TOPIC_INPUT_HOTKEY,
    TOPIC_POWER_BATTERY,
    TOPIC_WIFI_CHANGED,
    events,
)
from pylotos.git_sync import git_sync
from pylotos.improv import improv_ble
from pylotos.lan_ota import LanOtaServer
from pylotos.mdns import mdns
from pylotos.ota import ota_mgr
from pylotos.post import run_boot_post
from pylotos.services import services
from pylotos.tty import USBTTYService, execute_command
from pylotos.tui import AdminTUI
from pylotos.ui import theme
from pylotos.ui.canvas import Canvas
from pylotos.ui.widgets import ConfirmDialog, draw_footer, draw_status_bar
from pylotos.web_service import WebService
from pylotos.wifi import wifi

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
_ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)
_ticks_add = getattr(time, "ticks_add", lambda a, b: a + b)


def _encode_rle_band_py(scr_w, scr_h, x, y, w, h, buf):
    """Pure-Python RLE-565 + Base64 fallback matching `panel_mipi_spi.c`."""
    mv = memoryview(buf)
    total = w * h
    out = bytearray()
    i = 0
    while i < total:
        lo0 = mv[i * 2]
        hi0 = mv[i * 2 + 1]
        run = 1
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
    hdr = "@@PYFB:R,{},{},{},{},{},{},".format(scr_w, scr_h, x, y, w, h).encode("utf-8")
    return hdr + b64 + b"\r\n"


class PylotOSShell:
    """Main event-loop controller unifying display UI, Admin services, SSH TUI, and USB TTY."""

    def __init__(self):
        self.cv = Canvas()
        self.running = False
        self.exit_reason = "repl"
        self._dirty = True
        self.admin = AdminController(self)
        self._screens = {
            "launcher": LauncherScreen(self),
            "settings": ControlCenterScreen(self),
            "diagnostics": DiagnosticsScreen(self),
            "apps": AppRunnerScreen(self),
        }
        self.active_name = "launcher"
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
        self.web_svc = WebService(self)
        self.safe_mode = False
        self._post_health_ok = True
        self._boot_confirmed = False
        self._boot_fail_cleared = False
        self._last_activity_ms = _ticks_ms()
        self._power_stage = "active"  # "active" | "dim" | "sleep"
        self._wifi_ps_active = False
        self._dfs_idle_active = False
        self._web_retry_after_ms = 0
        self._admin_retry_after_ms = 0
        self._ssh_retry_after_ms = 0

    def _has_active_net_servers(self):
        """Return True when any LAN/Web/Admin/SSH server is running and expects low latency."""
        if getattr(self.lan_ota, "is_running", False):
            return True
        ws = self.web_svc
        return bool(
            getattr(ws, "running", False)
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
            try:
                wifi.set_power_save(False)
            except Exception:
                pass
        if self._dfs_idle_active:
            self._dfs_idle_active = False
        if hasattr(hal, "pm_configure"):
            try:
                hal.pm_configure(0, 80, False)
            except Exception:
                pass
        return True

    def note_activity(self, now_ms=None):
        """Record user/remote interaction and immediately wake dimmed or sleeping display/radio."""
        self._last_activity_ms = _ticks_ms() if now_ms is None else int(now_ms)
        if self._power_stage == "active":
            return False
        prev = self._power_stage
        self._power_stage = "active"
        if prev == "sleep" and hasattr(hal, "display_sleep"):
            try:
                hal.display_sleep(False)
            except Exception:
                pass
        if hasattr(hal, "display_backlight"):
            try:
                hal.display_backlight(int(cfg.get("brightness", 80) or 80))
            except Exception:
                pass
        self.wake_radio()
        self._dirty = True
        return True

    def update_idle_power(self, now_ms=None):
        """Enforce `cfg.get('sleep_sec', 120)`: 50% dim, 100% display sleep + safe battery PM."""
        sleep_sec = int(cfg.get("sleep_sec", 120) or 0)
        if sleep_sec <= 0 or ota_mgr.busy or ota_mgr.stage == "rebooting":
            return self._power_stage
        now = _ticks_ms() if now_ms is None else int(now_ms)
        idle_ms = _ticks_diff(now, self._last_activity_ms)
        full_ms = sleep_sec * 1000
        dim_ms = full_ms // 2
        if idle_ms >= full_ms and self._power_stage != "sleep":
            self._power_stage = "sleep"
            if self.cv.present and hasattr(hal, "display_sleep"):
                try:
                    hal.display_sleep(True)
                except Exception:
                    pass
            elif self.cv.present and hasattr(hal, "display_backlight"):
                try:
                    hal.display_backlight(0)
                except Exception:
                    pass
            # On battery (not charging), apply safe DFS; only enable Wi-Fi modem-sleep
            # and tickless auto light sleep when no LAN servers are listening or when
            # explicitly opted in via `cfg['wifi_power_save']`, so OTA/Admin/SSH stay
            # reachable without ARP/beacon drops.
            pwr = hal.power_status() if hasattr(hal, "power_status") else {}
            on_battery = (
                bool(pwr.get("present"))
                and int(pwr.get("battery_mv", 0) or 0) > 2500
                and not bool(pwr.get("charging"))
            )
            if on_battery:
                allow_radio_sleep = bool(cfg.get("wifi_power_save", False)) or (
                    not self._has_active_net_servers()
                )
                if allow_radio_sleep:
                    if wifi.set_power_save(True):
                        self._wifi_ps_active = True
                    if hasattr(hal, "pm_configure"):
                        try:
                            hal.pm_configure(0, 80, True)
                            self._dfs_idle_active = True
                        except Exception:
                            pass
                elif hasattr(hal, "pm_configure"):
                    try:
                        hal.pm_configure(0, 80, False)
                        self._dfs_idle_active = True
                    except Exception:
                        pass
        elif idle_ms >= dim_ms and self._power_stage == "active":
            self._power_stage = "dim"
            if self.cv.present and hasattr(hal, "display_backlight"):
                br = int(cfg.get("brightness", 80) or 80)
                try:
                    hal.display_backlight(max(5, br // 5))
                except Exception:
                    pass
        return self._power_stage

    def start_app(self, name_or_path, rollback_guard_ms=0):
        """Start an installed `/apps` application on the active display."""
        return self._screens["apps"].start_app(
            name_or_path, cv=self.cv, rollback_guard_ms=rollback_guard_ms
        )

    async def start_app_async(self, name_or_path, rollback_guard_ms=0):
        """Stop any running app and start `name_or_path` asynchronously."""
        return await self._screens["apps"].start_app_async(
            name_or_path, cv=self.cv, rollback_guard_ms=rollback_guard_ms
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
        self._identify_until_ms = _ticks_add(_ticks_ms(), max(500, int(duration_ms)))
        self._dirty = True

    def _draw_identify(self, cv):
        wf = wifi.status()
        binfo = hal.board_info()
        cv.fill(theme.BG_MIDNIGHT)
        draw_status_bar(cv, "LOCATE DEVICE")
        draw_footer(cv, "LAN OTA Identify")
        cv.rect(8, 22, cv.width - 16, max(48, cv.height - 40), theme.GOLD)
        cv.text_center("PYLOTOS LOCATE!", 28, theme.GOLD_HI)
        cv.text_center(cfg.get("hostname", "") or binfo.get("board_id", ""), 46, theme.CYAN)
        cv.text_center(wf.get("ip", "") or binfo.get("board_name", ""), 62, theme.WHITE)

    def request_confirmation(
        self, action, target="", source="LAN", timeout_ms=30000, on_result=None
    ):
        """Show an on-device confirmation modal for a sensitive action."""
        self._modal = ConfirmDialog(
            action,
            target=target,
            source=source,
            timeout_ms=timeout_ms,
            on_result=on_result,
        )
        self._dirty = True
        return self._modal

    def _draw_active(self, cv):
        if ota_mgr.busy or ota_mgr.stage == "rebooting":
            ota_mgr.render_overlay(cv)
        elif self._modal is not None:
            self._modal.draw(cv)
        elif self._identify_until_ms and _ticks_diff(self._identify_until_ms, _ticks_ms()) > 0:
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
        if (
            not self._dirty
            and self.cv.buf is not None
            and self.cv._band_h == self.cv.height
            and hasattr(hal, "display_emit_frame")
        ):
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
        if (
            self.cv.present
            and (self._modal is not None or not self.app_running)
            and not (ota_mgr.busy or ota_mgr.stage == "rebooting")
        ):
            self._dirty = False
            self.cv.render(self._draw_active)

    def encode_rle_frame(self):
        """Render active UI (or running app) bands to an RLE-565 + Base64 payload for WLAN."""
        if not self.cv.present:
            return (0, 0, 0, b"")
        parts = []
        enc_fn = getattr(hal, "display_encode_rle", None)
        scr_w = self.cv.width
        scr_h = self.cv.height

        def _on_band(mv, x, y, w, h):
            if enc_fn is not None:
                parts.append(enc_fn(mv, x, y, w, h))
            else:
                parts.append(_encode_rle_band_py(scr_w, scr_h, x, y, w, h, mv))

        if ota_mgr.busy or ota_mgr.stage == "rebooting" or self._modal is not None:
            draw_fn = self._draw_active
        else:
            draw_fn = getattr(self.cv, "_last_draw_fn", None) or self._draw_active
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
        if not self.cv.present and self._modal is None:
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
        if hasattr(hal, "input_poll"):
            return hal.input_poll()
        return None

    def exit_to_repl(self):
        if hasattr(hal, "display_stream"):
            hal.display_stream(False)
        self.exit_reason = "repl"
        self.running = False
        if self.cv.present:
            def _draw_repl_banner(c):
                c.fill(theme.BG_MIDNIGHT)
                draw_status_bar(c, "USB REPL Mode")
                c.text_center("MicroPython >>> Active", c.height // 2 - 10, theme.CYAN)
                c.text_center("Ctrl+D to restart UI", c.height // 2 + 6, theme.MUTED)
            self.cv.render(_draw_repl_banner)

    def poll_ssh_once(self):
        """Pump active Core 0 SSHv2 session (`AdminTUI` by default, `F9` switches to `pylot>` CLI)."""
        if not self.web_svc.ssh_connected():
            if self._ssh_tui is not None:
                self._ssh_tui.active = False
                self._ssh_tui = None
            self._ssh_cli_mode = False
            self._ssh_cli_buf = ""
            return None

        # Launch windowed AdminTUI automatically when a new SSH PTY session connects
        if self._ssh_tui is None and not self._ssh_cli_mode:
            cols, rows = self.web_svc.ssh_win_size()
            self._ssh_tui = AdminTUI(
                self,
                write_fn=self.web_svc.ssh_write,
                cols=cols,
                rows=rows,
                transport="ssh",
            )
            self._ssh_tui.open()

        if self._ssh_tui is not None and self._ssh_tui.active:
            cols, rows = self.web_svc.ssh_win_size()
            self._ssh_tui.resize(cols, rows)

        data = self.web_svc.ssh_read(64)
        if not data:
            if self._ssh_tui is not None and self._ssh_tui.active:
                res = self._ssh_tui.flush_esc()
                if res == "exit":
                    self._ssh_tui = None
                    self.web_svc.ssh_disconnect_client()
            return None

        if self._ssh_tui is not None and self._ssh_tui.active:
            res = self._ssh_tui.feed(data)
            if res == "cli":
                self._ssh_tui = None
                self._ssh_cli_mode = True
                self._ssh_cli_buf = ""
                self.web_svc.ssh_write("\r\nPylotOS SSH CLI (type 'admin' for TUI, 'exit' to disconnect)\r\npylot> ")
            elif res in ("exit", "raw_repl"):
                self._ssh_tui = None
                self.web_svc.ssh_disconnect_client()
            elif res == "reboot":
                self._ssh_tui = None
                return "reboot"
            return None

        # SSH CLI mode (`F9` from TUI)
        text = data.decode("utf-8", "ignore") if isinstance(data, (bytes, bytearray)) else str(data)
        for ch in text:
            code = ord(ch)
            if code in (0x03, 0x04):
                self._ssh_cli_mode = False
                self.web_svc.ssh_disconnect_client()
                return None
            if ch in ("\r", "\n"):
                self.web_svc.ssh_write("\r\n")
                line = self._ssh_cli_buf.strip()
                self._ssh_cli_buf = ""
                if line.lower() in ("exit", "quit", "logout"):
                    self._ssh_cli_mode = False
                    self.web_svc.ssh_disconnect_client()
                    return None
                out, action = execute_command(line, self)
                if out:
                    self.web_svc.ssh_write(out.replace("\n", "\r\n") + "\r\n")
                if action == "tui":
                    self._ssh_cli_mode = False
                    cols, rows = self.web_svc.ssh_win_size()
                    self._ssh_tui = AdminTUI(
                        self, write_fn=self.web_svc.ssh_write, cols=cols, rows=rows, transport="ssh"
                    )
                    self._ssh_tui.open()
                    return None
                if action == "reboot":
                    return "reboot"
                self.web_svc.ssh_write("pylot> ")
            elif code in (0x08, 0x7F):
                if self._ssh_cli_buf:
                    self._ssh_cli_buf = self._ssh_cli_buf[:-1]
                    self.web_svc.ssh_write("\b \b")
            elif 0x20 <= code <= 0x7E:
                self._ssh_cli_buf += ch
                self.web_svc.ssh_write(ch)
        return None

    async def run_async(self):
        """Cooperative loop polling input, rendering LCD, serving Admin/SSH TUI, and USB TTY."""
        import sys_ota

        import pylotos

        self.running = True
        self._dirty = True
        boot_start_ms = _ticks_ms()
        last_status_ms = boot_start_ms
        last_live_ms = boot_start_ms
        self.tty.print_prompt()

        # Safe Mode boot-loop detector (`boot_fails >= 3` skips auto-starting user `boot_app`)
        if hasattr(sys_ota, "boot_fail_inc"):
            try:
                fails = int(sys_ota.boot_fail_inc() or 0)
                if fails >= 3:
                    self.safe_mode = True
                    from pylotos import app_store

                    app_store.log_buf.append(
                        "[SAFE MODE] {} consecutive resets; skipping boot_app".format(fails),
                        "warn",
                    )
            except Exception:
                pass

        # First-boot Rescue AP starts ONLY if both primary and backup SSIDs are empty
        wifi.start_rescue_ap_if_unconfigured()
        if wifi.is_ap_active():
            captive_dns.start()
            improv_ble.start()

        # Boot-button held + microSD card: check offline `/sd/pylotos-config.json` & `/sd/pylotos-recovery.bin`
        boot_held = bool(hal.boot_btn_pressed()) if hasattr(hal, "boot_btn_pressed") else False
        if boot_held and hasattr(hal, "has_cap") and hal.has_cap("sdcard"):
            try:
                from pylotos import storage

                storage.mount_sd()
                sd_rec = storage.inspect_sd_recovery()
                if sd_rec.get("has_config") or sd_rec.get("has_recovery_bin"):
                    res = storage.apply_sd_recovery()
                    from pylotos import app_store

                    app_store.log_buf.append(
                        "[SD-RECOVERY] cfg={} rec={}".format(
                            res.get("config_restored"), res.get("recovery_flashed")
                        ),
                        "info",
                    )
            except Exception:
                pass

        # Apply saved UI theme (`dark` | `light` | `high_contrast`)
        try:
            theme.theme_manager.set_theme(cfg.get("theme", "dark"))
        except Exception:
            pass

        # One-shot clean-heap soft-reset app launch takes priority over normal boot_app
        boot_once = consume_boot_once_app()
        target_boot_app = boot_once or (
            cfg.get("boot_app", "") if cfg.get("boot_mode", "launcher") == "app" else ""
        )
        if target_boot_app and not boot_held and not self.safe_mode:
            try:
                await self.start_app_async(target_boot_app, rollback_guard_ms=5000)
            except Exception as exc:
                from pylotos import app_store

                app_store.log_buf.append(
                    "[AUTOSTART] skipped {}: {}".format(target_boot_app, exc), "warn"
                )

        # Start declarative background services (`on_boot: true`) unless Safe Mode triggered
        if not boot_held and not self.safe_mode:
            try:
                await services.start_boot_services()
            except Exception:
                pass

        last_wifi_sig = None
        last_batt_sig = None

        try:
            while self.running:
                ota_active = ota_mgr.busy or ota_mgr.stage == "rebooting"
                modal_active = self._modal is not None
                suppress_ui = ota_active or (self.app_running and not modal_active)

                # 1. Poll physical input events (modals take priority even while an app is running)
                if (
                    (self.cv.present or modal_active)
                    and (modal_active or not self.app_running)
                    and hasattr(hal, "input_poll")
                ):
                    while True:
                        evt = hal.input_poll()
                        if evt is None:
                            break
                        woke = self.note_activity()
                        if ota_active:
                            continue
                        if woke and self._modal is None:
                            # First key/touch from deep display sleep only wakes the screen
                            continue
                        if self._modal is not None:
                            # On headless boards, any single-button press acts as explicit physical approval
                            if not self.cv.present and evt[0] == theme.EVT_KEY_DOWN:
                                evt = (theme.EVT_KEY_DOWN, theme.KEY_ENTER, "y", 0, 0, 0)
                            if self._modal.handle_event(evt) is not None:
                                self._modal = None
                                if self.app_running:
                                    self.cv.invalidate()
                                    break
                        elif evt[0] == theme.EVT_KEY_DOWN and evt[1] in (theme.KEY_HOME, theme.KEY_MENU):
                            events.publish(TOPIC_INPUT_HOTKEY, {"key": evt[1]})
                            if evt[1] == theme.KEY_HOME:
                                self.open_screen("launcher")
                        else:
                            self._screens[self.active_name].handle_event(evt, self.cv)
                        self._dirty = True
                        if self.app_running and self._modal is None:
                            break

                # 1b. Poll Captive Portal UDP :53 responder when Rescue AP is active
                if captive_dns.is_running:
                    captive_dns.poll_once(4)

                # 2. Periodic status bar, modal timeout, LAN/Admin/Web/SSH/mDNS lifecycle & live refresh
                now = _ticks_ms()
                if (
                    not self._boot_fail_cleared
                    and hasattr(sys_ota, "boot_fail_clear")
                    and _ticks_diff(now, boot_start_ms) >= 10000
                ):
                    self._boot_fail_cleared = True
                    try:
                        sys_ota.boot_fail_clear()
                    except Exception:
                        pass
                if self._identify_until_ms and _ticks_diff(self._identify_until_ms, now) <= 0:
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
                    if _ticks_diff(now, last_live_ms) >= 200:
                        last_live_ms = now
                        if not suppress_ui and self._power_stage != "sleep":
                            self._dirty = True
                elif _ticks_diff(now, last_status_ms) >= 1000:
                    last_status_ms = now
                    self.update_idle_power(now)
                    wifi.poll()
                    net_up = wifi.has_network()
                    wf_st = wifi.status()
                    wf_sig = (bool(wf_st.get("connected")), bool(wf_st.get("ap_active")), wf_st.get("ip", ""))
                    if wf_sig != last_wifi_sig:
                        last_wifi_sig = wf_sig
                        events.publish(TOPIC_WIFI_CHANGED, wf_st)
                    if hasattr(hal, "power_status"):
                        try:
                            pwr = hal.power_status()
                            if pwr.get("present"):
                                b_sig = (pwr.get("battery_pct"), bool(pwr.get("charging")))
                                if b_sig != last_batt_sig:
                                    last_batt_sig = b_sig
                                    events.publish(TOPIC_POWER_BATTERY, pwr)
                        except Exception:
                            pass
                    if wifi.is_ap_active():
                        if not captive_dns.is_running:
                            captive_dns.start()
                        if not improv_ble.is_running:
                            improv_ble.start()
                    else:
                        if captive_dns.is_running:
                            captive_dns.stop()
                        if wifi.is_connected() and improv_ble.is_running:
                            improv_ble.stop()
                    try:
                        mdns.sync()
                    except Exception:
                        pass
                    want_lan = bool(cfg.get("lan_ota", True)) and net_up
                    if want_lan and not self.lan_ota.is_running:
                        try:
                            await self.lan_ota.start()
                        except Exception:
                            pass
                    elif not want_lan and self.lan_ota.is_running:
                        await self.lan_ota.stop()

                    want_web = bool(cfg.get("web_ui", True)) and net_up
                    if want_web and not self.web_svc.running:
                        if self._web_retry_after_ms == 0 or _ticks_diff(now, self._web_retry_after_ms) >= 0:
                            try:
                                ok_web = self.web_svc.start()
                                self._web_retry_after_ms = 0 if ok_web else _ticks_add(now, 60000)
                            except Exception:
                                self._web_retry_after_ms = _ticks_add(now, 60000)
                    elif not want_web:
                        self._web_retry_after_ms = 0
                        if self.web_svc.running:
                            self.web_svc.stop()
                    elif want_web and self.active_ui_app is None and not self.app_running:
                        try:
                            self.web_svc.publish_system_snapshot()
                        except Exception:
                            pass

                    want_admin = bool(cfg.get("admin_enabled", True)) and net_up
                    if want_admin and not self.web_svc.admin_running:
                        if self._admin_retry_after_ms == 0 or _ticks_diff(now, self._admin_retry_after_ms) >= 0:
                            try:
                                ok_adm = self.web_svc.sync_admin()
                                self._admin_retry_after_ms = 0 if ok_adm else _ticks_add(now, 60000)
                            except Exception:
                                self._admin_retry_after_ms = _ticks_add(now, 60000)
                    elif not want_admin:
                        self._admin_retry_after_ms = 0
                        if self.web_svc.admin_running:
                            self.web_svc.stop_admin()

                    want_ssh = bool(cfg.get("ssh_enabled", False)) and net_up
                    if want_ssh and not self.web_svc.ssh_running:
                        if self._ssh_retry_after_ms == 0 or _ticks_diff(now, self._ssh_retry_after_ms) >= 0:
                            try:
                                ok_ssh = self.web_svc.sync_ssh()
                                self._ssh_retry_after_ms = 0 if ok_ssh else _ticks_add(now, 60000)
                            except Exception:
                                self._ssh_retry_after_ms = _ticks_add(now, 60000)
                    elif not want_ssh:
                        self._ssh_retry_after_ms = 0
                        if self.web_svc.ssh_running:
                            self.web_svc.stop_ssh()

                    if not ota_active and wifi.is_connected() and git_sync.should_poll(now, True):
                        try:
                            await git_sync.sync_async(force=False, shell=self)
                        except Exception:
                            pass
                    if not suppress_ui and self._power_stage != "sleep":
                        self._dirty = True

                # 3. Service Core 0 :8080/:8443 Admin RPC requests & :22 SSHv2 TUI session
                if self.web_svc.admin_running:
                    try:
                        self.web_svc.pump_admin_requests(self.admin, self.lan_ota)
                    except Exception:
                        pass
                ssh_act = self.poll_ssh_once()
                if ssh_act == "reboot":
                    import machine  # type: ignore

                    machine.reset()

                # 4. Render LCD frame via dirty-band compositor (modals preempt running apps)
                modal_active = self._modal is not None
                if (
                    self.cv.present
                    and self._dirty
                    and self._power_stage != "sleep"
                    and not ota_active
                    and (modal_active or not self.app_running)
                ):
                    self._dirty = False
                    self.cv.render(self._draw_active)

                # 4b. Health-Gated OTA Boot Confirmation (only after POST + first UI frame/tick!)
                if not self._boot_confirmed and self._post_health_ok:
                    self._boot_confirmed = True
                    try:
                        pylotos.safe_boot_check(health_ok=True)
                    except Exception:
                        pass

                # 5. Poll USB Serial `pylot>` CLI & windowed AdminTUI without blocking
                tty_act = self.tty.poll_once()
                if tty_act in ("repl", "raw_repl"):
                    if hasattr(hal, "display_stream"):
                        hal.display_stream(False)
                    self.exit_reason = tty_act
                    if tty_act == "repl":
                        self.exit_to_repl()
                    else:
                        self.running = False
                    break
                if tty_act == "reboot":
                    import machine  # type: ignore

                    machine.reset()

                if hasattr(asyncio, "sleep_ms"):
                    await asyncio.sleep_ms(25)
                else:
                    await asyncio.sleep(0.025)
        finally:
            captive_dns.stop()
            improv_ble.stop()
            mdns.stop()
            self.web_svc.stop_all()
            await self.lan_ota.stop()


def start(skip_post=False):
    """Boot PylotOS: run POST self-test, honor `boot_mode`, and start async shell."""
    import pylotos

    cfg.reload()
    shell = PylotOSShell()
    if not skip_post:
        report = run_boot_post(shell.cv)
        shell._post_health_ok = bool(report.get("health_ok", True))
    else:
        shell._post_health_ok = True

    mode = cfg.get("boot_mode", "launcher")
    if mode == "repl":
        pylotos.safe_boot_check(health_ok=shell._post_health_ok)
        shell.exit_to_repl()
        return "repl"

    if mode == "app":
        shell.open_screen("apps")

    asyncio.run(shell.run_async())
    return shell.exit_reason
