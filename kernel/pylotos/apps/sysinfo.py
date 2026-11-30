"""System, Network & Dual-OTA Status screen (`pylotos.apps.sysinfo`)."""

import hal
import sys_ota

from pylotos.config import cfg
from pylotos.ota import ota_mgr
from pylotos.ui import theme
from pylotos.ui.widgets import MenuList, draw_footer
from pylotos.wifi import wifi


class SysInfoScreen:
    """Scrollable live inspector for board identity, Wi-Fi IP, and Dual-OTA slots."""

    def __init__(self, shell):
        self.shell = shell
        self._toast = ""
        self._toast_ticks = 0
        self.menu = MenuList("System & OTA", [], footer_hint="Up/Dn:Scroll  Enter:Act  Esc:Back")

    def _show_toast(self, msg):
        self._toast = str(msg)
        self._toast_ticks = 25

    def refresh(self):
        desc = hal.describe()
        ota = sys_ota.status()
        wf = wifi.status()
        if not cfg.get("lan_ota", True):
            lan_lbl = "OFF"
        elif cfg.get("ota_key"):
            lan_lbl = ":8266 Key"
        else:
            lan_lbl = ":8266 Ask"
        rows = [
            ("<- Back", "", "back"),
            ("Board", desc.get("board_name", ""), "noop"),
            ("SoC / Rev", "{} {}".format(desc.get("chip", ""), desc.get("hw_revision", "")), "noop"),
            ("Kernel", desc.get("kernel_version", ""), "noop"),
            ("Hostname", cfg.get("hostname", ""), "noop"),
            ("Wi-Fi", wf.get("ssid") or "Offline", "noop"),
            ("IPv4", wf.get("ip") or "0.0.0.0", "noop"),
            ("Active Slot", ota.get("running_slot", "ota_0"), "noop"),
            ("Next OTA", ota.get("next_slot", "ota_1"), "noop"),
            ("Rollback", "Pending" if ota.get("rollback_pending") else "Confirmed", "noop"),
            ("LAN OTA", lan_lbl, "noop"),
            ("OTA Repo", cfg.get("ota_repo", "PylotOS/pylotos"), "noop"),
            ("Check GitHub OTA", cfg.get("ota_channel", "stable"), "ota_check"),
            ("Rollback Slot", "Reboot", "ota_rollback"),
        ]
        self.menu.set_items(rows)

    def handle_event(self, evt, cv):
        if self._toast_ticks > 0 and evt and evt[0] == theme.EVT_KEY_DOWN:
            self._toast_ticks = 0
        res = self.menu.handle_event(evt, cv)
        if not res:
            return
        kind, act = res
        if kind == "back" or act == "back":
            self.shell.open_screen("launcher")
            return
        if kind == "select":
            if act == "ota_check":
                if not wifi.is_connected():
                    self._show_toast("Connect Wi-Fi first")
                    return
                try:
                    rel = ota_mgr.check_github_update()
                    if rel["update_available"]:
                        ota_mgr.update_from_github(force=True, cv=cv)
                        self._show_toast("Updated! Rebooting..")
                        import machine  # type: ignore

                        machine.reset()
                    else:
                        self._show_toast("Up to date v" + rel["release_version"])
                except Exception as exc:
                    self._show_toast(str(exc)[:24])
            elif act == "ota_rollback":
                try:
                    sys_ota.rollback()
                except Exception as exc:
                    self._show_toast(str(exc)[:24])

    def draw(self, cv):
        if getattr(cv, "is_first_band", True):
            self.refresh()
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
