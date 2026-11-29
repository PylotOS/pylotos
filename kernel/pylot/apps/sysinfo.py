"""System, Network & Dual-OTA Status screen (`pylot.apps.sysinfo`)."""

import hal
import sys_ota

from pylot.config import cfg
from pylot.ui.widgets import MenuList
from pylot.wifi import wifi


class SysInfoScreen:
    """Scrollable live inspector for board identity, Wi-Fi IP, and Dual-OTA slots."""

    def __init__(self, shell):
        self.shell = shell
        self.menu = MenuList("System & OTA", [], footer_hint="Up/Dn:Scroll  Esc:Back")

    def refresh(self):
        desc = hal.describe()
        ota = sys_ota.status()
        wf = wifi.status()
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
            ("OTA Repo", cfg.get("ota_repo", "PylotOS/pylotos"), "noop"),
        ]
        self.menu.set_items(rows)

    def handle_event(self, evt, cv):
        res = self.menu.handle_event(evt, cv)
        if res and (res[0] == "back" or res[1] == "back"):
            self.shell.open_screen("launcher")

    def draw(self, cv):
        if getattr(cv, "is_first_band", True):
            self.refresh()
        self.menu.draw(cv)
