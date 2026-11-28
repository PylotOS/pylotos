"""Non-blocking USB Serial `pylot>` CLI service (`pylot.tty`).

Coexists peacefully with the on-device LCD UI AND automatically yields to
MicroPython's native REPL whenever the user types `repl` / `Ctrl+C` OR when host
tools like `mpremote` send `Ctrl+A` (`0x01`, Raw REPL entry).
"""

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import os
import sys

try:
    import select
except ImportError:
    select = None

import hal

import pylot
from pylot.config import cfg
from pylot.post import format_tty_report, run_checks
from pylot.ui import theme
from pylot.wifi import wifi

_REMOTE_KEYS = {
    "up": theme.KEY_UP,
    "down": theme.KEY_DOWN,
    "left": theme.KEY_LEFT,
    "right": theme.KEY_RIGHT,
    "enter": theme.KEY_ENTER,
    "ok": theme.KEY_ENTER,
    "esc": theme.KEY_ESC,
    "back": theme.KEY_ESC,
    "home": theme.KEY_HOME,
    "tab": theme.KEY_TAB,
}

HELP_TEXT = """\
PylotOS USB TTY Commands:
  help                       Show this command reference
  status                     Board, memory, battery, Wi-Fi, and OTA summary
  info                       Machine-readable JSON `pylot.describe()`
  selftest                   Run full 7-stage hardware POST self-test
  splash                     Replay the C boot logo & live POST on LCD
  i2c                        Scan internal I2C0 bus and identify chips
  screenshot                 Capture current LCD frame over USB (RLE-565)
  stream [on | off | status] Toggle live real-time USB display mirroring
  key <up|down|left|right|enter|esc|home>  Send remote navigation key to UI
  wifi status                Show current Wi-Fi SSID, IPv4, and RSSI
  wifi scan                  Scan nearby 2.4 GHz Wi-Fi networks
  wifi set <ssid> [password] Save primary Wi-Fi credentials to NVS & connect
  config                     Show persisted NVS settings (passwords masked)
  set <key> <value>          Update an NVS setting (e.g. `set brightness 90`)
  reset-config               Restore factory NVS defaults
  apps                       List installed `/apps/*.py` scripts
  beep [freq_hz]             Play a short diagnostic tone
  reboot                     Soft-reboot the microcontroller
  repl                       Exit `pylot>` shell to standard MicroPython `>>>` REPL"""


def execute_command(line, shell=None):
    """Execute a single `pylot>` CLI command line and return text output.

    Returns:
        tuple[str, str | None]: `(output_text, control_action)` where
            `control_action` is `None`, `"repl"`, or `"reboot"`.
    """
    cmdline = (line or "").strip()
    if not cmdline:
        return ("", None)

    parts = cmdline.split()
    cmd = parts[0].lower()

    if cmd in ("help", "?"):
        return (HELP_TEXT, None)

    if cmd in ("repl", "exit", "quit", "python"):
        return ("Entering MicroPython >>> REPL (Ctrl+D or `pylot.os.start()` to resume UI)...", "repl")

    if cmd == "reboot":
        return ("Rebooting...", "reboot")

    if cmd == "info":
        return (json.dumps(pylot.describe()), None)

    if cmd == "status":
        desc = hal.describe()
        pwr = hal.power_status() if hasattr(hal, "power_status") else {}
        wf = wifi.status()
        lines = [
            "Board:    {} ({} {})".format(desc["board_name"], desc["chip"], desc["hw_revision"]),
            "Kernel:   {}  |  OTA Slot: {}".format(desc["kernel_version"], desc["ota"]["running_slot"]),
            "Memory:   {} KB free heap  |  {} KB PSRAM".format(
                desc["memory"]["heap_free_bytes"] // 1024,
                desc["memory"]["psram_bytes"] // 1024,
            ),
            "Battery:  {} mV ({}%) [{}]".format(
                pwr.get("battery_mv", 0), pwr.get("battery_pct", 0), pwr.get("pmic", "USB")
            ),
            "Wi-Fi:    {}  IP={}".format(
                wf["ssid"] if wf["connected"] else ("connecting..." if wf["connecting"] else "disconnected"),
                wf["ip"] or "-",
            ),
        ]
        return ("\n".join(lines), None)

    if cmd in ("selftest", "post"):
        rep = run_checks(trigger_wifi=False)
        return (format_tty_report(rep), None)

    if cmd == "splash":
        if shell is None or not shell.cv.present:
            return ("No display present on this board.", None)
        shell.rerun_post()
        return ("Replayed boot logo & live POST.", None)

    if cmd == "i2c":
        rep = run_checks(trigger_wifi=False)
        devs = rep["i2c_devices"]
        if not devs:
            return ("No I2C devices detected on Port 0.", None)
        return ("\n".join("  {}  {}".format(d["addr"], d["name"]) for d in devs), None)

    if cmd == "wifi":
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "status":
            return (json.dumps(wifi.status()), None)
        if sub == "scan":
            nets = wifi.scan()
            if not nets:
                return ("No 2.4 GHz networks found.", None)
            return (
                "\n".join(
                    "  {:>4} dBm  ch {:>2}  {:5}  {}".format(
                        n["rssi"], n["channel"], "OPEN" if n["open"] else "WPA2", n["ssid"]
                    )
                    for n in nets
                ),
                None,
            )
        if sub == "set" and len(parts) >= 3:
            ssid = parts[2]
            pw = " ".join(parts[3:]) if len(parts) > 3 else ""
            wifi.connect(ssid, pw, persist_primary=True)
            if shell is not None:
                shell.mark_dirty()
            return ("Saved Wi-Fi '{}' to NVS and started connecting.".format(ssid), None)
        return ("Usage: wifi [status | scan | set <ssid> [password]]", None)

    if cmd == "config":
        return (json.dumps(cfg.public_dict()), None)

    if cmd == "set" and len(parts) >= 3:
        key = parts[1]
        val = " ".join(parts[2:])
        cfg.set(key, val, save=True)
        if shell is not None:
            shell.mark_dirty()
        return ("Updated {} = {}".format(key, cfg.public_dict().get(key)), None)

    if cmd == "reset-config":
        cfg.reset()
        if shell is not None:
            shell.mark_dirty()
        return ("NVS settings reset to factory defaults.", None)

    if cmd == "apps":
        try:
            files = sorted(os.listdir("/apps"))
        except Exception:
            files = []
        return ("/apps: " + (", ".join(files) if files else "(empty)"), None)

    if cmd in ("screenshot", "snap", "shot"):
        if shell is None or not shell.cv.present:
            return ("No display present on this board.", None)
        ok = shell.capture_screenshot()
        if not ok:
            return ("Screenshot unavailable.", None)
        return ("Screenshot captured ({}x{}).".format(shell.cv.width, shell.cv.height), None)

    if cmd == "stream":
        if shell is None or not shell.cv.present:
            return ("No display present on this board.", None)
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub in ("on", "1", "true", "start"):
            active = shell.set_usb_stream(True)
            return (
                "USB display stream: {} ({}x{}).".format(
                    "ON" if active else "UNAVAILABLE", shell.cv.width, shell.cv.height
                ),
                None,
            )
        if sub in ("off", "0", "false", "stop"):
            shell.set_usb_stream(False)
            return ("USB display stream: OFF.", None)
        cur = hal.display_stream() if hasattr(hal, "display_stream") else False
        return ("USB display stream: {}.".format("ON" if cur else "OFF"), None)

    if cmd == "key" and len(parts) >= 2:
        kname = parts[1].lower()
        kcode = _REMOTE_KEYS.get(kname)
        if kcode is None:
            return ("Usage: key <up|down|left|right|enter|esc|home>", None)
        if shell is None or not shell.inject_key(kcode):
            return ("No active display UI.", None)
        return ("", None)

    if cmd == "beep":
        hz = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 880
        if hasattr(hal, "beep"):
            hal.beep(hz, 60, 45)
        return ("Beep {} Hz".format(hz), None)

    return ("Unknown command '{}'. Type 'help' or 'repl'.".format(cmd), None)


class USBTTYService:
    """Non-blocking line editor over `sys.stdin` / `sys.stdout`."""

    def __init__(self, shell=None):
        self.shell = shell
        self._buf = ""
        self._poller = None
        if select is not None and hasattr(select, "poll"):
            try:
                p = select.poll()
                p.register(sys.stdin, select.POLLIN)
                self._poller = p
            except Exception:
                self._poller = None

    def print_prompt(self):
        sys.stdout.write("pylot> ")

    def poll_once(self):
        """Read available USB serial characters without blocking.

        Returns:
            str | None: `"repl"` (drop to REPL), `"raw_repl"` (`mpremote`),
                `"reboot"`, or `None`.
        """
        if self._poller is None:
            return None
        while self._poller.poll(0):
            ch = sys.stdin.read(1)
            if not ch:
                break
            code = ord(ch)
            # Ctrl+A (0x01): mpremote / Thonny entering Raw REPL! Yield immediately!
            if code == 0x01:
                return "raw_repl"
            # Ctrl+C (0x03): user wants standard interactive MicroPython >>> REPL
            if code == 0x03:
                sys.stdout.write("^C\r\n")
                return "repl"
            if ch in ("\r", "\n"):
                sys.stdout.write("\r\n")
                line = self._buf
                self._buf = ""
                out, action = execute_command(line, self.shell)
                if out:
                    print(out)
                if action in ("repl", "reboot"):
                    return action
                self.print_prompt()
            elif code in (0x08, 0x7F):
                if self._buf:
                    self._buf = self._buf[:-1]
                    sys.stdout.write("\b \b")
            elif 0x20 <= code <= 0x7E:
                self._buf += ch
                sys.stdout.write(ch)
        return None
