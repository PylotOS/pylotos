"""On-device English Settings application (`pylotos.apps.settings`)."""

import hal

from pylotos.config import cfg
from pylotos.ui import theme
from pylotos.ui.widgets import MenuList, TextInputModal, draw_footer, draw_status_bar
from pylotos.wifi import wifi

_BRIGHTNESS_STEPS = (20, 40, 60, 80, 100)
_BOOT_MODES = ("launcher", "app", "repl")
_POST_MODES = ("quick", "full")
_OTA_CHANNELS = ("stable", "beta", "dev")


class SettingsScreen:
    """Configure Wi-Fi, brightness, audio, boot behavior, and OTA channel in NVS."""

    def __init__(self, shell):
        self.shell = shell
        self.modal = None
        self._modal_target = None
        self._scan_menu = None
        self._toast = ""
        self._toast_ticks = 0
        self.menu = MenuList(
            "Settings",
            [
                ("<- Back", "", "back"),
                ("Wi-Fi Scan & Join", self._wifi_state, "wifi_scan"),
                ("Wi-Fi Reconnect", self._wifi_action_lbl, "wifi_reconnect"),
                ("Primary SSID", lambda: cfg.get("wifi_ssid") or "(unset)", "edit_ssid1"),
                ("Primary Password", lambda: "****" if cfg.get("wifi_pass") else "(empty)", "edit_pass1"),
                ("Backup SSID", lambda: cfg.get("wifi2_ssid") or "(unset)", "edit_ssid2"),
                ("Backup Password", lambda: "****" if cfg.get("wifi2_pass") else "(empty)", "edit_pass2"),
                ("Brightness", lambda: "{}%".format(cfg.get("brightness", 80)), "brightness"),
                ("System Sound", lambda: "ON" if cfg.get("sound", True) else "OFF", "sound"),
                ("Startup Mode", lambda: cfg.get("boot_mode", "launcher"), "boot_mode"),
                ("Boot Self-Test", lambda: cfg.get("post_mode", "quick"), "post_mode"),
                ("Hostname", lambda: cfg.get("hostname", ""), "edit_hostname"),
                ("OTA Channel", lambda: cfg.get("ota_channel", "stable"), "ota_channel"),
                ("LAN OTA", lambda: "ON" if cfg.get("lan_ota", True) else "OFF", "lan_ota"),
                ("OTA Key", lambda: "****" if cfg.get("ota_key") else "(unset)", "edit_ota_key"),
                ("Git Auto-Pull", lambda: "ON" if cfg.get("git_sync_enabled", False) else "OFF", "git_sync_enabled"),
                ("Factory Reset", "NVS", "factory_reset"),
            ],
            footer_hint="Enter:Edit  L/R:Adjust  Esc:Back",
        )

    def _wifi_state(self):
        st = wifi.status()
        if st.get("connected"):
            return st.get("ip", "Connected")[:15]
        if st.get("connecting"):
            return "Joining.."
        if st.get("error"):
            return st["error"][:14]
        return "Scan"

    def _wifi_action_lbl(self):
        if wifi.is_connected():
            return "OK"
        return "Try Now" if cfg.get("wifi_ssid") else "No SSID"

    def _cycle(self, key, options, step=1):
        cur = cfg.get(key, options[0])
        try:
            idx = options.index(cur)
        except ValueError:
            idx = 0
        nxt = options[(idx + step) % len(options)]
        cfg.set(key, nxt, save=True)

    def _show_toast(self, msg):
        self._toast = msg
        self._toast_ticks = 20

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

    def handle_event(self, evt, cv):
        if self._toast_ticks > 0 and evt and evt[0] == theme.EVT_KEY_DOWN:
            self._toast_ticks = 0

        if self.modal is not None:
            res = self.modal.handle_event(evt)
            if res is not None:
                kind, val = res
                target = self._modal_target
                self.modal = None
                self._modal_target = None
                if kind == "save" and target:
                    if isinstance(target, tuple) and target[0] == "join_ap":
                        ssid = target[1]
                        wifi.connect(ssid, val, persist_primary=True)
                        self._show_toast("Joining " + ssid[:12])
                    else:
                        cfg.set(target, val, save=True)
                        if target in ("wifi_ssid", "wifi_pass") and cfg.get("wifi_ssid"):
                            wifi.start_auto_connect()
                        self._show_toast("Saved to NVS")
            return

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
                        self._modal_target = ("join_ap", sact["ssid"])
                        self.modal = TextInputModal(
                            "Pass: " + sact["ssid"][:14],
                            cfg.get("wifi_pass", ""),
                            password=True,
                        )
            return

        res = self.menu.handle_event(evt, cv)
        if not res:
            return
        kind, act = res
        if kind == "back" or (kind == "select" and act == "back"):
            self.shell.open_screen("launcher")
            return

        step = -1 if kind == "left" else 1
        if act == "brightness":
            self._cycle("brightness", _BRIGHTNESS_STEPS, step)
        elif act == "sound" and kind in ("select", "left", "right"):
            new_val = not bool(cfg.get("sound", True))
            cfg.set("sound", new_val, save=True)
            if new_val and hasattr(hal, "beep"):
                hal.beep(880, 35, 35)
        elif act == "boot_mode":
            self._cycle("boot_mode", _BOOT_MODES, step)
        elif act == "post_mode":
            self._cycle("post_mode", _POST_MODES, step)
        elif act == "ota_channel":
            self._cycle("ota_channel", _OTA_CHANNELS, step)
        elif act == "lan_ota" and kind in ("select", "left", "right"):
            new_val = not bool(cfg.get("lan_ota", True))
            cfg.set("lan_ota", new_val, save=True)
            self._show_toast("LAN OTA " + ("ON" if new_val else "OFF"))
        elif act == "git_sync_enabled" and kind in ("select", "left", "right"):
            new_val = not bool(cfg.get("git_sync_enabled", False))
            cfg.set("git_sync_enabled", new_val, save=True)
            self._show_toast("Git Pull " + ("ON" if new_val else "OFF"))
        elif kind == "select":
            if act == "wifi_scan":
                self._start_wifi_scan(cv)
            elif act == "wifi_reconnect":
                if wifi.start_auto_connect():
                    self._show_toast("Joining " + cfg.get("wifi_ssid", "")[:12])
                else:
                    self._show_toast("Set SSID first")
            elif act == "edit_ssid1":
                self._modal_target = "wifi_ssid"
                self.modal = TextInputModal("Primary SSID", cfg.get("wifi_ssid", ""))
            elif act == "edit_pass1":
                self._modal_target = "wifi_pass"
                self.modal = TextInputModal("Primary Pass", cfg.get("wifi_pass", ""), password=True)
            elif act == "edit_ssid2":
                self._modal_target = "wifi2_ssid"
                self.modal = TextInputModal("Backup SSID", cfg.get("wifi2_ssid", ""))
            elif act == "edit_pass2":
                self._modal_target = "wifi2_pass"
                self.modal = TextInputModal("Backup Pass", cfg.get("wifi2_pass", ""), password=True)
            elif act == "edit_hostname":
                self._modal_target = "hostname"
                self.modal = TextInputModal("Hostname", cfg.get("hostname", ""))
            elif act == "edit_ota_key":
                self._modal_target = "ota_key"
                self.modal = TextInputModal("OTA Key", cfg.get("ota_key", ""), password=True)
            elif act == "factory_reset":
                cfg.reset()
                wifi.disconnect()
                self._show_toast("Defaults Restored")

    def draw(self, cv):
        if self.modal is not None:
            self.modal.draw(cv)
            return
        if self._scan_menu is not None:
            self._scan_menu.draw(cv)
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
