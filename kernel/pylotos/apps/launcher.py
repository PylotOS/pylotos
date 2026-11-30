"""PylotOS Home Launcher screen (`pylotos.apps.launcher`)."""

from pylotos.ui.widgets import MenuList
from pylotos.wifi import wifi


class LauncherScreen:
    """Primary on-device navigation hub."""

    def __init__(self, shell):
        self.shell = shell
        self.menu = MenuList(
            "PylotOS",
            [
                ("Apps", "/apps", "apps"),
                ("Settings", self._wifi_badge, "settings"),
                ("Diagnostics", "Test", "diagnostics"),
                ("System & OTA", "Info", "sysinfo"),
                ("Self-Test", "POST", "post"),
                ("USB REPL", ">>>", "repl"),
            ],
            footer_hint="Up/Dn:Move  Enter:Open",
        )

    def _wifi_badge(self):
        st = wifi.status()
        if st.get("connected"):
            return st.get("ip", "OK")
        if st.get("connecting"):
            return "Joining"
        return "Setup"

    def handle_event(self, evt, cv):
        res = self.menu.handle_event(evt, cv)
        if not res:
            return
        kind, act = res
        if kind != "select":
            return
        if act == "apps":
            self.shell.open_screen("apps")
        elif act == "settings":
            self.shell.open_screen("settings")
        elif act == "diagnostics":
            self.shell.open_screen("diagnostics")
        elif act == "sysinfo":
            self.shell.open_screen("sysinfo")
        elif act == "post":
            self.shell.rerun_post()
        elif act == "repl":
            self.shell.exit_to_repl()

    def draw(self, cv):
        self.menu.draw(cv)
