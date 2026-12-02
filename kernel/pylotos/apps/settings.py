"""On-device Control Center built on `pylotos.ui` v2 (`pylotos.apps.settings`).

Replaces the legacy flat Settings and SysInfo screens with a categorized,
adaptive Control Center driven by `AdminController` that renders cleanly across
all 8 display archetypes (320x240 TFT, 240x240 Round, 128x64 & 72x40 OLED)
and all 6 input modes (1-button, 3-button, Rotary, QWERTY, Trackball, Touch).
Supports optional on-device PIN lock (`ui_pin_lock`) backed by `admin_pass`.
"""

import hal

from pylotos.admin import AdminController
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
        if pwr.get("present"):
            return "{}%".format(pwr.get("battery_pct", 0))
        return "Live"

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

    def refresh(self):
        """Reset transient sub-views and enforce optional Display PIN Lock."""
        self._scan_menu = None
        self._join_modal = None
        self._sub_app = None
        self._active_cat = None
        if cfg.get("ui_pin_lock", False) and cfg.effective_admin_pass() and not self._unlocked:
            self._pin_modal = TextInputModal("Control PIN", "", password=True)
        else:
            self._pin_modal = None

    def lock(self):
        """Re-lock the Control Center PIN gate."""
        self._unlocked = False
        self._sub_app = None
        self._active_cat = None

    def _show_toast(self, msg):
        self._toast = str(msg or "")[:28]
        self._toast_ticks = 22
        if self._sub_app is not None:
            self._sub_app.toast(self._toast)

    def _apply_kv(self, key, val):
        try:
            self._admin.apply_patch({key: val})
            self._show_toast("Saved " + key)
        except Exception as exc:
            self._show_toast(str(exc))

    def _exec_action(self, act_name, args=None):
        try:
            res = self._admin.run_action(act_name, args)
            msg = res.get("message") or ("OK: " + act_name)
            if act_name == "ota_check" and res.get("release"):
                msg = "Latest " + str(res["release"].get("release_version", ""))
            elif act_name == "i2c_scan":
                msg = "I2C0: {} devs".format(len(res.get("devices", [])))
            self._show_toast(msg)
            if res.get("action") == "reboot":
                try:
                    import machine  # type: ignore

                    machine.reset()
                except Exception:
                    pass
            return res
        except Exception as exc:
            self._show_toast(str(exc))
            return None

    def _confirm_action(self, title, target, act_name, args=None):
        if self._sub_app is None:
            return

        def _on_res(ok):
            if ok:
                self._exec_action(act_name, args)

        self._sub_app.confirm(title, target=target, on_result=_on_res)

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
            tag = "{}dB{}".format(ap["rssi"], "" if ap["open"] else "*")
            rows.append((ap["ssid"], tag, ap))
        if not nets:
            rows.append(("(No APs found)", "", "__back__"))
        self._scan_menu = MenuList("Select Wi-Fi", rows, "Enter:Join  Esc:Back")

    def open_category(self, cat_id, cv=None):
        """Build and open a `pylotos.ui.App` sub-screen for one of the 7 Control Center modules."""
        self._active_cat = cat_id
        snap = self._admin.get_full_snapshot()
        b = snap.get("board", {})
        m = snap.get("memory", {})
        p = snap.get("power", {})
        w = snap.get("wifi", {})
        ot = snap.get("ota", {})
        st = (snap.get("apps") or {}).get("storage", {})
        ws = (snap.get("web") or {}).get("web", {})
        ac = (snap.get("web") or {}).get("acme", {})

        if cat_id == "overview":
            bat_val = "{}%".format(p.get("battery_pct", 0)) if p.get("present") else "USB"
            scr = Screen(
                "Overview",
                children=[
                    Grid(
                        cols=2,
                        children=[
                            Metric("Free RAM", m.get("heap_free_kb", 0), unit="KB", accent="cyan"),
                            Metric("Power", bat_val, accent="gold"),
                        ],
                    ),
                    Card(
                        "Device Status",
                        children=[
                            KeyValue("Board", b.get("board_name", "PylotOS")),
                            KeyValue("IP", w.get("ip", "") or "Offline", accent="cyan"),
                            KeyValue("OTA Slot", ot.get("running_slot", "ota_0"), accent="gold"),
                            StatusBadge(
                                "Admin Web",
                                ":{}".format(cfg.get("admin_http_port", 8080)) if cfg.get("admin_enabled", True) else "OFF",
                                tone="ok" if cfg.get("admin_enabled", True) else "warn",
                            ),
                        ],
                    ),
                    Slider(
                        "Brightness",
                        value=lambda: cfg.get("brightness", 80),
                        min=10,
                        max=100,
                        step=10,
                        unit="%",
                        on_change=lambda v: self._apply_kv("brightness", int(v)),
                    ),
                    Switch(
                        "System Sound",
                        value=lambda: bool(cfg.get("sound", True)),
                        on_change=lambda v: self._apply_kv("sound", v),
                    ),
                    Button("Locate Device", on_click=lambda: self._exec_action("locate"), variant="primary"),
                ],
            )
            title = "Overview"

        elif cat_id == "network":
            scr = Screen(
                "Network & IP",
                children=[
                    StatusBadge(
                        "Wi-Fi",
                        "Rescue AP" if w.get("ap_active") else (w.get("ip", "") or "Offline"),
                        tone="ok" if w.get("connected") else ("warn" if w.get("ap_active") else "err"),
                    ),
                    Button("Scan 2.4 GHz APs", on_click=lambda: self._start_wifi_scan(cv or self.shell.cv), variant="primary"),
                    Button("Reconnect Now", on_click=lambda: self._exec_action("wifi_reconnect"), variant="secondary"),
                    TextField(
                        "Primary SSID",
                        value=lambda: cfg.get("wifi_ssid", ""),
                        placeholder="(unset)",
                        on_change=lambda v: self._apply_kv("wifi_ssid", v),
                        id="wifi_ssid",
                    ),
                    TextField(
                        "Primary Pass",
                        value=lambda: cfg.get("wifi_pass", ""),
                        password=True,
                        placeholder="(empty)",
                        on_change=lambda v: self._apply_kv("wifi_pass", v),
                        id="wifi_pass",
                    ),
                    TextField(
                        "Backup SSID",
                        value=lambda: cfg.get("wifi2_ssid", ""),
                        placeholder="(unset)",
                        on_change=lambda v: self._apply_kv("wifi2_ssid", v),
                    ),
                    TextField(
                        "Backup Pass",
                        value=lambda: cfg.get("wifi2_pass", ""),
                        password=True,
                        placeholder="(empty)",
                        on_change=lambda v: self._apply_kv("wifi2_pass", v),
                    ),
                    Select(
                        "IPv4 Mode",
                        value=lambda: cfg.get("ip_mode", "dhcp"),
                        options=("dhcp", "static"),
                        on_change=lambda v: self._apply_kv("ip_mode", v),
                    ),
                    TextField("Static IP", value=lambda: cfg.get("ip_addr", ""), on_change=lambda v: self._apply_kv("ip_addr", v)),
                    TextField("Netmask", value=lambda: cfg.get("ip_mask", "255.255.255.0"), on_change=lambda v: self._apply_kv("ip_mask", v)),
                    TextField("Gateway", value=lambda: cfg.get("ip_gw", ""), on_change=lambda v: self._apply_kv("ip_gw", v)),
                    TextField("Primary DNS", value=lambda: cfg.get("ip_dns1", "1.1.1.1"), on_change=lambda v: self._apply_kv("ip_dns1", v)),
                    TextField("Hostname", value=lambda: cfg.get("hostname", ""), on_change=lambda v: self._apply_kv("hostname", v)),
                    TextField("NTP Server", value=lambda: cfg.get("ntp_server", "pool.ntp.org"), on_change=lambda v: self._apply_kv("ntp_server", v)),
                    Switch("1st-Boot Rescue AP", value=lambda: bool(cfg.get("ap_setup_enabled", True)), on_change=lambda v: self._apply_kv("ap_setup_enabled", v)),
                    Button("Sync NTP Clock", on_click=lambda: self._exec_action("ntp_sync"), variant="secondary"),
                ],
            )
            title = "Network & IP"

        elif cat_id == "services":
            scr = Screen(
                "Ports & TLS",
                children=[
                    StatusBadge("TLS Cert", "Valid" if ws.get("has_cert") else "None", tone="ok" if ws.get("has_cert") else "warn"),
                    KeyValue("ACME State", ac.get("state", "idle"), accent="cyan"),
                    Switch("Admin Web :8080", value=lambda: bool(cfg.get("admin_enabled", True)), on_change=lambda v: self._apply_kv("admin_enabled", v)),
                    Switch("Admin HTTPS :8443", value=lambda: bool(cfg.get("admin_https", False)), on_change=lambda v: self._apply_kv("admin_https", v)),
                    Switch("App Web UI :80", value=lambda: bool(cfg.get("web_ui", True)), on_change=lambda v: self._apply_kv("web_ui", v)),
                    Switch("App HTTPS :443", value=lambda: bool(cfg.get("web_https", False)), on_change=lambda v: self._apply_kv("web_https", v)),
                    Switch("REST API :8266", value=lambda: bool(cfg.get("lan_ota", True)), on_change=lambda v: self._apply_kv("lan_ota", v)),
                    Switch("SSHv2 Server :22", value=lambda: bool(cfg.get("ssh_enabled", False)), on_change=lambda v: self._apply_kv("ssh_enabled", v)),
                    Switch("Let's Encrypt", value=lambda: bool(cfg.get("acme_enabled", False)), on_change=lambda v: self._apply_kv("acme_enabled", v)),
                    TextField("ACME Domain", value=lambda: cfg.get("acme_domain", ""), on_change=lambda v: self._apply_kv("acme_domain", v)),
                    Select("Challenge", value=lambda: cfg.get("acme_challenge", "dns-01"), options=("dns-01", "http-01"), on_change=lambda v: self._apply_kv("acme_challenge", v)),
                    Select("DNS Provider", value=lambda: cfg.get("acme_dns_provider", "duckdns"), options=("duckdns", "cloudflare", "webhook"), on_change=lambda v: self._apply_kv("acme_dns_provider", v)),
                    Button("Renew SSL Now", on_click=lambda: self._exec_action("acme_renew"), variant="primary"),
                    Button("Gen Self-Signed", on_click=lambda: self._exec_action("self_signed"), variant="secondary"),
                ],
            )
            title = "Ports, SSL & SSH"

        elif cat_id == "security":
            scr = Screen(
                "Security",
                children=[
                    StatusBadge(
                        "Auth Mode",
                        "Unified Key" if cfg.effective_admin_pass() else "Confirm Dialog",
                        tone="ok" if cfg.effective_admin_pass() else "warn",
                    ),
                    TextField(
                        "Admin Pass/PIN",
                        value=lambda: cfg.effective_admin_pass(),
                        password=True,
                        placeholder="(unset)",
                        on_change=lambda v: self._apply_kv("admin_pass", v),
                    ),
                    Switch(
                        "Display PIN Lock",
                        value=lambda: bool(cfg.get("ui_pin_lock", False)),
                        on_change=lambda v: self._apply_kv("ui_pin_lock", v),
                    ),
                    Button("Revoke Sessions", on_click=lambda: self._exec_action("revoke_sessions"), variant="danger"),
                ],
            )
            title = "Security & PIN"

        elif cat_id == "firmware":
            scr = Screen(
                "Firmware & OTA",
                children=[
                    Card(
                        "Dual-OTA Partition",
                        children=[
                            KeyValue("Version", snap.get("version", "")),
                            KeyValue("Active Slot", ot.get("running_slot", "ota_0"), accent="cyan"),
                            KeyValue("Next Slot", ot.get("next_slot", "ota_1")),
                            StatusBadge(
                                "Rollback",
                                "Pending" if ot.get("rollback_pending") else "Verified",
                                tone="warn" if ot.get("rollback_pending") else "ok",
                            ),
                        ],
                    ),
                    Select("OTA Channel", value=lambda: cfg.get("ota_channel", "stable"), options=("stable", "beta", "dev"), on_change=lambda v: self._apply_kv("ota_channel", v)),
                    Select("Startup Mode", value=lambda: cfg.get("boot_mode", "launcher"), options=("launcher", "app", "repl"), on_change=lambda v: self._apply_kv("boot_mode", v)),
                    Select("Boot Self-Test", value=lambda: cfg.get("post_mode", "quick"), options=("quick", "full"), on_change=lambda v: self._apply_kv("post_mode", v)),
                    Button("Check GitHub OTA", on_click=lambda: self._exec_action("ota_check"), variant="primary"),
                    Button(
                        "Update Firmware",
                        on_click=lambda: self._confirm_action("ota.update", "GitHub OTA", "ota_update"),
                        variant="secondary",
                    ),
                    Button(
                        "Rollback Slot",
                        on_click=lambda: self._confirm_action("ota.rollback", "Previous Slot", "ota_rollback"),
                        variant="danger",
                    ),
                ],
            )
            title = "Firmware & Boot"

        elif cat_id == "hardware":
            scr = Screen(
                "Display & Power",
                children=[
                    Slider("Brightness", value=lambda: cfg.get("brightness", 80), min=10, max=100, step=10, unit="%", on_change=lambda v: self._apply_kv("brightness", int(v))),
                    Slider("Sleep (sec)", value=lambda: cfg.get("sleep_sec", 120), min=0, max=600, step=30, unit="s", on_change=lambda v: self._apply_kv("sleep_sec", int(v))),
                    Slider("Charge Limit", value=lambda: cfg.get("charge_ma", 0), min=0, max=1000, step=100, unit="mA", on_change=lambda v: self._apply_kv("charge_ma", int(v))),
                    Switch("System Sound", value=lambda: bool(cfg.get("sound", True)), on_change=lambda v: self._apply_kv("sound", v)),
                    Card(
                        "Battery Telemetry",
                        children=[
                            KeyValue("PMIC", p.get("pmic", "USB")),
                            KeyValue("Voltage", "{} mV".format(p.get("battery_mv", 0))),
                            KeyValue("Level", "{}%".format(p.get("battery_pct", 0)), accent="gold"),
                        ],
                    ),
                    Button("Test Beep", on_click=lambda: self._exec_action("beep"), variant="secondary"),
                    Button("Test Vibrate", on_click=lambda: self._exec_action("vibrate"), variant="secondary"),
                ],
            )
            title = "Display & Power"

        else:
            used_kb = max(0, int(st.get("total_kb", 0)) - int(st.get("free_kb", 0)))
            tot_kb = max(1, int(st.get("total_kb", 1)))
            scr = Screen(
                "Apps & System",
                children=[
                    ProgressBar("LittleFS Used", used_kb, max=tot_kb, accent="cyan"),
                    Switch("Git Auto-Pull", value=lambda: bool(cfg.get("git_sync_enabled", False)), on_change=lambda v: self._apply_kv("git_sync_enabled", v)),
                    TextField("Git Repo", value=lambda: cfg.get("git_sync_repo", ""), on_change=lambda v: self._apply_kv("git_sync_repo", v)),
                    Button("Sync Git Now", on_click=lambda: self._exec_action("git_sync", {"force": True}), variant="primary"),
                    Button("Scan I2C Bus 0", on_click=lambda: self._exec_action("i2c_scan", {"port": 0}), variant="secondary"),
                    Button("Reboot Device", on_click=lambda: self._confirm_action("sys.reboot", "Reboot", "reboot"), variant="secondary"),
                    Button("Power Off", on_click=lambda: self._confirm_action("sys.power_off", "Power Off", "power_off"), variant="secondary"),
                    Button("Factory Reset", on_click=lambda: self._confirm_action("sys.reset", "Erase NVS", "factory_reset"), variant="danger"),
                ],
            )
            title = "Apps, Git & System"

        self._sub_app = App(title=title, screens=[scr], shell=self.shell)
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
                            "Pass: " + sact["ssid"][:14],
                            cfg.get("wifi_pass", ""),
                            password=True,
                        )
            return

        # 4. Active Category `pylotos.ui.App`
        if self._sub_app is not None:
            self._sub_app.handle_event(evt, cv)
            if self._sub_app._stop_req:
                self._sub_app = None
                self._active_cat = None
            return

        # 5. Top-Level Category Hub
        res = self.menu.handle_event(evt, cv)
        if not res:
            return
        kind, act = res
        if kind == "back" or (kind == "select" and act == "back"):
            self._unlocked = False
            self.shell.open_screen("launcher")
            return
        if kind == "select":
            self.open_category(act, cv=cv)

    def draw(self, cv):
        if self._pin_modal is not None:
            self._pin_modal.draw(cv)
            return
        if self._join_modal is not None:
            self._join_modal.draw(cv)
            return
        if self._scan_menu is not None:
            self._scan_menu.draw(cv)
            return
        if self._sub_app is not None:
            self._sub_app.draw(cv)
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
