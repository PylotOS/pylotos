"""On-device Control Center built on `pylotos.ui` v2 (`pylotos.apps.settings`).

Replaces the legacy flat Settings and SysInfo screens with a categorized,
adaptive Control Center driven by `AdminController` that renders cleanly across
all 8 display archetypes (320x240 TFT, 240x240 Round, 128x64 & 72x40 OLED)
and all 6 input modes (1-button, 3-button, Rotary, QWERTY, Trackball, Touch).
Supports optional on-device PIN lock (`ui_pin_lock`) backed by `admin_pass`.
"""

import hal

from pylotos._compat import hard_reset
from pylotos.admin import CATEGORIES, AdminController
from pylotos.config import cfg
from pylotos.ota import ota_mgr
from pylotos.ui import (
    App,
    Button,
    Card,
    Grid,
    KeyValue,
    Metric,
    ProgressBar,
    Screen,
    Select,
    Slider,
    StatusBadge,
    Switch,
    TextField,
    theme,
)
from pylotos.ui.widgets import MenuList, TextInputModal, draw_footer, draw_status_bar
from pylotos.wifi import wifi

_CAT_BY_ID = {}
for _c in CATEGORIES:
    _CAT_BY_ID[_c["id"]] = _c

_CAT_HDR = {
    "overview": ("Overview", "Overview"),
    "network": ("Network & IP", "Network & IP"),
    "services": ("Ports & TLS", "Ports, SSL & SSH"),
    "security": ("Security", "Security & PIN"),
    "firmware": ("Firmware & OTA", "Firmware & Boot"),
    "hardware": ("Display & Power", "Display & Power"),
    "system": ("Apps & System", "Apps, Git & System"),
}


class _Cb:
    """Zero-closure bound callable replacing per-widget lambdas on MicroPython."""

    def __init__(self, fn, *args):
        self._fn = fn
        self._args = args

    def __call__(self, *more):
        return self._fn(*(self._args + more))


class ControlCenterScreen:
    """Unified 7-category on-device Control Center with optional PIN lock."""

    def __init__(self, shell):
        self.shell = shell
        self._admin = getattr(shell, "admin", None) or AdminController(shell)
        self._unlocked = False
        self._pin_modal = None
        self._scan_menu = None
        self._join_modal = None
        self._join_ssid = ""
        self._sub_app = None
        self._active_cat = None
        self._toast = ""
        self._toast_ticks = 0

        self.menu = MenuList(
            "Control Center",
            [
                ("<- Back", "", "back"),
                ("Overview & Quick", self._overview_badge, "overview"),
                ("Network & IP", self._net_badge, "network"),
                ("Ports, SSL & SSH", self._svc_badge, "services"),
                ("Security & PIN", self._sec_badge, "security"),
                ("Firmware & Boot", self._fw_badge, "firmware"),
                ("Display & Power", self._hw_badge, "hardware"),
                ("Apps, Git & System", self._sys_badge, "system"),
            ],
            footer_hint="Enter:Open  Esc:Home",
        )

    def _overview_badge(self):
        pwr = hal.power_status() if hasattr(hal, "power_status") else {}
        return "{}%".format(pwr.get("battery_pct", 0)) if pwr.get("present") else "Live"

    def _net_badge(self):
        st = wifi.status()
        if st.get("ap_active"):
            return "Setup AP"
        if st.get("connected"):
            return st.get("ip", "OK")[:15]
        if st.get("connecting"):
            return "Joining.."
        return cfg.get("ip_mode", "dhcp").upper()

    def _svc_badge(self):
        tags = []
        if cfg.get("admin_enabled", True):
            tags.append(":{}".format(cfg.get("admin_http_port", 8080)))
        if cfg.get("ssh_enabled", False):
            tags.append("SSH")
        if cfg.get("acme_enabled", False) or cfg.get("web_https", False):
            tags.append("TLS")
        return " ".join(tags)[:14] or "OFF"

    def _sec_badge(self):
        if cfg.get("ui_pin_lock", False) and cfg.effective_admin_pass():
            return "PIN ON"
        return "KEY" if cfg.effective_admin_pass() else "OPEN"

    def _fw_badge(self):
        try:
            return ota_mgr.info().get("ota", {}).get("running_slot", "ota_0")
        except Exception:
            return "OTA"

    def _hw_badge(self):
        return "{}%".format(cfg.get("brightness", 80))

    def _sys_badge(self):
        return "Git" if cfg.get("git_sync_enabled", False) else "Tools"

    def _close_sub_app(self):
        if self._sub_app is not None:
            if hasattr(self._sub_app, "close"):
                try:
                    self._sub_app.close()
                except Exception:
                    pass
            self._sub_app = None
        self._active_cat = None

    def refresh(self):
        """Reset transient sub-views and enforce optional Display PIN Lock."""
        self._scan_menu = None
        self._join_modal = None
        self._close_sub_app()
        if cfg.get("ui_pin_lock", False) and cfg.effective_admin_pass() and not self._unlocked:
            self._pin_modal = TextInputModal("Control PIN", "", password=True)
        else:
            self._pin_modal = None

    def lock(self):
        """Re-lock the Control Center PIN gate."""
        self._unlocked = False
        self._close_sub_app()

    def _show_toast(self, msg):
        self._toast = str(msg or "")[:28]
        self._toast_ticks = 22
        if self._sub_app is not None:
            self._sub_app.toast(self._toast)

    def _get_b(self, key, default):
        return bool(cfg.get(key, default))

    def _apply_kv(self, key, val):
        try:
            self._admin.apply_patch({key: val})
            self._show_toast("Saved " + key)
        except Exception as exc:
            self._show_toast(str(exc))

    def _apply_i(self, key, val):
        self._apply_kv(key, int(val))

    def _exec_action(self, act_name, args=None):
        try:
            res = self._admin.run_action(act_name, args)
            msg = res.get("message") or ("OK: " + act_name)
            if act_name == "ota_check" and res.get("release"):
                msg = "Latest " + str(res["release"].get("release_version", ""))
            elif act_name == "i2c_scan":
                msg = "I2C0: {} devs".format(len(res.get("devices", ())))
            self._show_toast(msg)
            if res.get("action") == "reboot":
                hard_reset()
            return res
        except Exception as exc:
            self._show_toast(str(exc))
            return None

    def _on_confirm_res(self, act_name, args, ok):
        if ok:
            self._exec_action(act_name, args)

    def _confirm_action(self, title, target, act_name, args=None):
        if self._sub_app is not None:
            self._sub_app.confirm(title, target=target, on_result=_Cb(self._on_confirm_res, act_name, args))

    def _append_cat_fields(self, cat_id, items, cv=None):
        cat = _CAT_BY_ID.get(cat_id)
        if not cat:
            return
        for f in cat["fields"]:
            ft, lbl = f["kind"], f["label"]
            if ft == "action":
                act = f["action"]
                if act == "wifi_scan":
                    items.append(Button(lbl, on_click=_Cb(self._start_wifi_scan, cv or self.shell.cv), variant="primary"))
                elif f.get("confirm"):
                    items.append(Button(lbl, on_click=_Cb(self._confirm_action, act, lbl, act), variant="danger" if act in ("factory_reset", "ota_rollback") else "secondary"))
                else:
                    args = {"force": True} if act == "git_sync" else ({"port": 0} if act == "i2c_scan" else None)
                    var = "danger" if act == "revoke_sessions" else ("primary" if act in ("locate", "acme_renew", "ota_check", "git_sync") else "secondary")
                    items.append(Button(lbl, on_click=_Cb(self._exec_action, act, args), variant=var))
                continue
            key = f["key"]
            if ft == "bool":
                items.append(Switch(lbl, value=_Cb(self._get_b, key, False), on_change=_Cb(self._apply_kv, key)))
            elif ft == "select":
                opts = f.get("options") or ()
                items.append(Select(lbl, value=_Cb(cfg.get, key, opts[0] if opts else ""), options=opts, on_change=_Cb(self._apply_kv, key)))
            elif ft == "int":
                mn, mx, step = int(f.get("min", 0)), int(f.get("max", 100)), int(f.get("step", 1))
                items.append(Slider(lbl, value=_Cb(cfg.get, key, mn), min=mn, max=mx, step=step, unit=f.get("unit", ""), on_change=_Cb(self._apply_i, key)))
            else:
                val_fn = cfg.effective_admin_pass if key == "admin_pass" else _Cb(cfg.get, key, "")
                pw = ft == "password"
                items.append(TextField(lbl, value=val_fn, password=pw, placeholder="(empty)" if pw else "(unset)", on_change=_Cb(self._apply_kv, key), id=key))

    def _start_wifi_scan(self, cv):
        if cv and cv.present:
            def _draw_scanning(c):
                c.fill(theme.BG_MIDNIGHT)
                draw_status_bar(c, "Wi-Fi Scanner")
                c.text_center("Scanning 2.4 GHz...", c.height // 2 - 4, theme.CYAN)

            cv.render(_draw_scanning)

        nets = wifi.scan()
        rows = [("<- Back", "", "__back__")]
        for ap in nets:
            rows.append((ap["ssid"], "{}dB{}".format(ap["rssi"], "" if ap["open"] else "*"), ap))
        if not nets:
            rows.append(("(No APs found)", "", "__back__"))
        self._scan_menu = MenuList("Select Wi-Fi", rows, "Enter:Join  Esc:Back")

    def open_category(self, cat_id, cv=None):
        """Build and open a `pylotos.ui.App` sub-screen for one of the 7 Control Center modules."""
        self._close_sub_app()
        self._active_cat = cat_id
        snap = self._admin.get_full_snapshot()
        b, m, p, w, ot = snap.get("board", {}), snap.get("memory", {}), snap.get("power", {}), snap.get("wifi", {}), snap.get("ota", {})
        st = (snap.get("apps") or {}).get("storage", {})
        ws, ac = (snap.get("web") or {}).get("web", {}), (snap.get("web") or {}).get("acme", {})
        items = []

        if cat_id == "overview":
            adm_on = cfg.get("admin_enabled", True)
            items = [
                Grid(cols=2, children=[
                    Metric("Free RAM", m.get("heap_free_kb", 0), unit="KB", accent="cyan"),
                    Metric("Power", "{}%".format(p.get("battery_pct", 0)) if p.get("present") else "USB", accent="gold"),
                ]),
                Card("Device Status", children=[
                    KeyValue("Board", b.get("board_name", "PylotOS")),
                    KeyValue("IP", w.get("ip", "") or "Offline", accent="cyan"),
                    KeyValue("OTA Slot", ot.get("running_slot", "ota_0"), accent="gold"),
                    StatusBadge("Admin Web", ":{}".format(cfg.get("admin_http_port", 8080)) if adm_on else "OFF", tone="ok" if adm_on else "warn"),
                ]),
                Slider("Brightness", value=_Cb(cfg.get, "brightness", 80), min=10, max=100, step=10, unit="%", on_change=_Cb(self._apply_i, "brightness")),
                Switch("System Sound", value=_Cb(self._get_b, "sound", True), on_change=_Cb(self._apply_kv, "sound")),
                Button("Locate Device", on_click=_Cb(self._exec_action, "locate", None), variant="primary"),
            ]
        elif cat_id == "network":
            items.append(StatusBadge(
                "Wi-Fi",
                "Rescue AP" if w.get("ap_active") else (w.get("ip", "") or "Offline"),
                tone="ok" if w.get("connected") else ("warn" if w.get("ap_active") else "err"),
            ))
            self._append_cat_fields("network", items, cv)
        elif cat_id == "services":
            has_c = ws.get("has_cert")
            items = [
                StatusBadge("TLS Cert", "Valid" if has_c else "None", tone="ok" if has_c else "warn"),
                KeyValue("ACME State", ac.get("state", "idle"), accent="cyan"),
            ]
            self._append_cat_fields("services", items)
        elif cat_id == "security":
            has_pw = bool(cfg.effective_admin_pass())
            items.append(StatusBadge("Auth Mode", "Unified Key" if has_pw else "Confirm Dialog", tone="ok" if has_pw else "warn"))
            self._append_cat_fields("security", items)
        elif cat_id == "firmware":
            rb = ot.get("rollback_pending")
            items.append(Card("Dual-OTA Partition", children=[
                KeyValue("Version", snap.get("version", "")),
                KeyValue("Active Slot", ot.get("running_slot", "ota_0"), accent="cyan"),
                KeyValue("Next Slot", ot.get("next_slot", "ota_1")),
                StatusBadge("Rollback", "Pending" if rb else "Verified", tone="warn" if rb else "ok"),
            ]))
            self._append_cat_fields("firmware", items)
        elif cat_id == "hardware":
            items.append(Card("Battery Telemetry", children=[
                KeyValue("PMIC", p.get("pmic", "USB")),
                KeyValue("Voltage", "{} mV".format(p.get("battery_mv", 0))),
                KeyValue("Level", "{}%".format(p.get("battery_pct", 0)), accent="gold"),
            ]))
            self._append_cat_fields("hardware", items)
        else:
            used_kb = max(0, int(st.get("total_kb", 0)) - int(st.get("free_kb", 0)))
            items.append(ProgressBar("LittleFS Used", used_kb, max=max(1, int(st.get("total_kb", 1))), accent="cyan"))
            self._append_cat_fields("apps", items)
            self._append_cat_fields("system", items)

        scr_t, title = _CAT_HDR.get(cat_id, ("Apps & System", "Apps, Git & System"))
        self._sub_app = App(title=title, screens=[Screen(scr_t, children=items)], shell=self.shell)
        self._sub_app._stop_req = False

    def handle_event(self, evt, cv):
        if self._toast_ticks > 0 and evt and evt[0] == theme.EVT_KEY_DOWN:
            self._toast_ticks = 0

        # 1. PIN Gate Modal
        if self._pin_modal is not None:
            res = self._pin_modal.handle_event(evt)
            if res is not None:
                kind, val = res
                if kind == "save" and self._admin.verify_admin_pass(val):
                    self._unlocked = True
                    self._pin_modal = None
                elif kind == "cancel":
                    self._pin_modal = None
                    self.shell.open_screen("launcher")
                else:
                    self._pin_modal = TextInputModal("Wrong PIN! Retry", "", password=True)
            return

        # 2. Wi-Fi Join Password Modal
        if self._join_modal is not None:
            res = self._join_modal.handle_event(evt)
            if res is not None:
                kind, val = res
                self._join_modal = None
                if kind == "save" and self._join_ssid:
                    wifi.connect(self._join_ssid, val, persist_primary=True)
                    self._show_toast("Joining " + self._join_ssid[:12])
                self._join_ssid = ""
            return

        # 3. Wi-Fi Scanner Menu
        if self._scan_menu is not None:
            sres = self._scan_menu.handle_event(evt, cv)
            if sres is not None:
                skind, sact = sres
                if skind == "back" or sact == "__back__":
                    self._scan_menu = None
                elif skind == "select" and isinstance(sact, dict):
                    self._scan_menu = None
                    if sact.get("open"):
                        wifi.connect(sact["ssid"], "", persist_primary=True)
                        self._show_toast("Joining " + sact["ssid"][:12])
                    else:
                        self._join_ssid = sact["ssid"]
                        self._join_modal = TextInputModal(
                            "Pass: " + sact["ssid"][:14], cfg.get("wifi_pass", ""), password=True
                        )
            return

        # 4. Active Category `pylotos.ui.App`
        if self._sub_app is not None:
            self._sub_app.handle_event(evt, cv)
            if self._sub_app._stop_req:
                self._close_sub_app()
            return

        # 5. Top-Level Category Hub
        res = self.menu.handle_event(evt, cv)
        if not res:
            return
        kind, act = res
        if kind == "back" or (kind == "select" and act == "back"):
            self._unlocked = False
            self.shell.open_screen("launcher")
        elif kind == "select":
            self.open_category(act, cv=cv)

    def draw(self, cv):
        for view in (self._pin_modal, self._join_modal, self._scan_menu, self._sub_app):
            if view is not None:
                view.draw(cv)
                return
        self.menu.draw(cv)
        if self._toast_ticks > 0:
            if getattr(cv, "is_first_band", True):
                self._toast_ticks -= 1
            tw = min(cv.width - 12, len(self._toast) * 8 + 14)
            tx = (cv.width - tw) // 2
            ty = cv.height - 30
            cv.fill_rect(tx, ty, tw, 15, theme.BG_DARK)
            cv.rect(tx, ty, tw, 15, theme.GOLD)
            cv.text(self._toast, tx + 7, ty + 4, theme.GOLD_HI)
        else:
            draw_footer(cv, self.menu.footer_hint)


# Backwards-compatible alias for code importing SettingsScreen
SettingsScreen = ControlCenterScreen
