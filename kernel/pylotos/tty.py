"""Non-blocking USB Serial `pylot>` CLI service (`pylotos.tty`).

Coexists peacefully with the on-device LCD UI AND automatically yields to
MicroPython's native REPL whenever the user types `repl` / `Ctrl+C` OR when host
tools like `mpremote` send `Ctrl+A` (`0x01`, Raw REPL entry).
"""

import gc
import sys

try:
    import select
except ImportError:
    select = None

import hal
import sys_ota

import pylotos
from pylotos import app_store
from pylotos._compat import create_task, json, mem_free
from pylotos.bus import grove_i2c
from pylotos.config import cfg
from pylotos.ota import ota_mgr
from pylotos.post import (
    format_crash_qr_payload,
    format_tty_report,
    resolve_i2c_chip_name,
    run_checks,
)
from pylotos.wifi import wifi

try:
    from pylotos.git_sync import git_sync
except ImportError:
    git_sync = None

try:
    from pylotos.mdns import mdns
except ImportError:
    mdns = None

try:
    from pylotos.ui import theme
except ImportError:
    theme = None

_REMOTE_KEYS = {
    "up": getattr(theme, "KEY_UP", 1),
    "down": getattr(theme, "KEY_DOWN", 2),
    "left": getattr(theme, "KEY_LEFT", 3),
    "right": getattr(theme, "KEY_RIGHT", 4),
    "enter": getattr(theme, "KEY_ENTER", 13),
    "ok": getattr(theme, "KEY_ENTER", 13),
    "esc": getattr(theme, "KEY_ESC", 27),
    "back": getattr(theme, "KEY_ESC", 27),
    "home": getattr(theme, "KEY_HOME", 10),
    "tab": getattr(theme, "KEY_TAB", 9),
}

_HELP_SPEC = (
    "help|Show this command reference\n"
    "status|Board, memory, battery, Wi-Fi, and OTA summary\n"
    "modules [json]|Show compiled firmware build profile and active modules\n"
    "mem [json]|Heap fragmentation, DMA, OOM, and UI band stats\n"
    "info|Machine-readable JSON `pylotos.describe()`\n"
    "selftest|Run full 7-stage hardware POST self-test\n"
    "coredump [status|json|erase]|Inspect or erase Flash ELF crash core dump\n"
    "splash|Replay the C boot logo & live POST on LCD\n"
    "i2c [0|1|grove|info|recover]|Scan/inspect/recover shared I2C buses\n"
    "imu [json]|Read onboard 6-axis IMU (BMI270 / MPU6886 / QMI8658)\n"
    "time [status|json|sync]|Show local/UTC clock & BM8563 RTC or sync via NTP\n"
    "sd [status|json|mount|umount|ls|recover]|Mount/browse microSD (`/sd`) & offline recovery\n"
    "pm [status|json|dfs <max> <min> [sleep]|display <on|off>|sleep <ms>]|Power & DFS control\n"
    "improv [status|ble on|ble off]|Improv Wi-Fi Serial/BLE provisioning status & control\n"
    "screenshot|Capture current LCD frame over USB (RLE-565)\n"
    "stream [on | off | status]|Toggle live real-time USB display mirroring\n"
    "key <up|down|left|right|enter|esc|home>|Send remote navigation key to UI\n"
    "wifi status|Show current Wi-Fi SSID, IPv4, and RSSI\n"
    "wifi scan|Scan nearby 2.4 GHz Wi-Fi networks\n"
    "wifi set <ssid> [password]|Save primary Wi-Fi credentials to NVS & connect\n"
    "mdns [status|json|sync]|Show or re-announce `.local` mDNS hostname & services\n"
    "config|Show persisted NVS settings (passwords masked)\n"
    "set <key> <value>|Update an NVS setting (e.g. `set brightness 90`)\n"
    "reset-config|Restore factory NVS defaults\n"
    "apps [list|run|stop|rollback|autostart|config|logs|rm]|Manage `/apps` & configs\n"
    "web [status|on|off|https|acme|selfsigned]|Manage C WebServer (:80/:443) & Let's Encrypt\n"
    "admin | setup | mc|Launch full-screen windowed Control Center TUI\n"
    "ip [status|dhcp|static <ip> <mask> <gw> [dns]]|Configure DHCP or Static IPv4\n"
    "wired [status|net|can|rs485|reset]|Inspect Ethernet/USB-NCM routing, CAN & RS-485\n"
    "icd [hw|state [since]|cmd <json>]|Remote ICD hardware inspector & cooperative debugger\n"
    "ssh [status|on|off|port <n>|user <u>|pubkey <key|clear>]|Manage Core 0 SSHv2 (:22)\n"
    "ota [status|channel [stable|beta|devel]|branch [<name>]|check|update|rollback]|Inspect or trigger OS Dual-OTA firmware updates\n"
    "beep [freq_hz]|Play a short diagnostic tone\n"
    "reboot|Soft-reboot the microcontroller\n"
    "repl|Exit `pylot>` shell to standard MicroPython `>>>` REPL"
)

_hl = ["PylotOS USB TTY Commands:"]
_USAGE = {}
for _ln in _HELP_SPEC.split("\n"):
    _c, _d = _ln.rsplit("|", 1)
    _hl.append(("  {:<26} {}".format(_c, _d)) if len(_c) < 26 else ("  {}  {}".format(_c, _d)))
    _ck = _c.split()[0]
    if _ck not in _USAGE:
        _USAGE[_ck] = "Usage: " + _c
HELP_TEXT = "\n".join(_hl)

for _ul in (
    "wifi|wifi [status|scan|set <ssid> [password]]\n"
    "apps_git|apps git [status|sync [force]|set <repo> [ref] [subpath]|token <pat|clear>|enable|disable]\n"
    "web_acme|web acme [status|set <domain> [email] [http-01|duckdns|cloudflare|webhook]|token <secret|clear>|zone <id>|staging <on|off>|enable|disable|renew]\n"
    "svc|svc [list|status|json|start <name>|stop <name>]\n"
    "store|store [quota|softboot <app>]\n"
    "overlay|overlay [list|apply <id> [save]|remove <id>]"
).split("\n"):
    _uk, _uv = _ul.split("|", 1)
    _USAGE[_uk] = "Usage: " + _uv

_ON = ("on", "enable", "1", "true", "yes", "start")
_OFF = ("off", "disable", "0", "false", "stop")
_CLR = ("clear", "off", "none", "-")


def _hcall(obj, name, default):
    fn = getattr(obj, name, None)
    return fn() if fn else default


def _refresh_apps_scr(shell):
    if shell is not None and hasattr(shell, "_screens"):
        scr = shell._screens.get("apps")
        if scr is not None:
            scr.refresh()


def _admin_for(shell):
    from pylotos.admin import AdminController

    return getattr(shell, "admin", None) or AdminController(shell)


def execute_command(line, shell=None):
    """Execute a single `pylot>` CLI command line and return text output.

    Returns:
        tuple[str, str | None]: `(output_text, control_action)` where
            `control_action` is `None`, `"repl"`, `"reboot"`, or `"tui"`.
    """
    cmdline = (line or "").strip()
    if not cmdline:
        return ("", None)
    parts = cmdline.split()
    res = _exec_cmd(parts[0].lower(), parts[1].lower() if len(parts) > 1 else "", parts, shell)
    if isinstance(res, tuple):
        return res
    return (json.dumps(res) if isinstance(res, dict) else res, None)


def _exec_cmd(cmd, sub, parts, shell):
    if cmd in ("help", "?"):
        return HELP_TEXT
    if cmd in ("admin", "setup", "menuconfig", "mc"):
        return ("", "tui")
    if cmd in ("repl", "exit", "quit", "python"):
        return ("Entering MicroPython >>> REPL (Ctrl+D or `pylotos.os.start()` to resume UI)...", "repl")
    if cmd == "reboot":
        return ("Rebooting...", "reboot")
    if cmd == "info":
        return pylotos.describe()

    if cmd == "status":
        desc = hal.describe()
        mg = desc.get("memory", {}).get
        pg = _hcall(hal, "power_status", {}).get
        wf = wifi.status()
        mem_line = "Memory:   {} KB free".format(mg("heap_free_bytes", 0) // 1024)
        if mg("heap_min_free_bytes") is not None:
            mem_line += " (min {} KB, maxblk {} KB)".format(mg("heap_min_free_bytes", 0) // 1024, mg("heap_largest_block_bytes", 0) // 1024)
        mem_line += "  |  {} KB PSRAM".format(mg("psram_bytes", 0) // 1024)
        bat_extra = ""
        if pg("current_ma"):
            bat_extra += " {:+d}mA".format(int(pg("current_ma")))
        if pg("vbus_mv"):
            bat_extra += " VBUS={}mV".format(int(pg("vbus_mv")))
        if pg("temp_c") is not None:
            bat_extra += " {:.1f}C".format(float(pg("temp_c")))
        return "\n".join((
            "Board:    {} ({} {})".format(desc["board_name"], desc["chip"], desc["hw_revision"]),
            "Kernel:   {}  |  OTA Slot: {}".format(desc["kernel_version"], desc["ota"]["running_slot"]),
            mem_line,
            "Battery:  {} mV ({}%) [{}]{}".format(pg("battery_mv", 0), pg("battery_pct", 0), pg("pmic", "USB"), bat_extra),
            "Wi-Fi:    {}  IP={}".format(wf["ssid"] if wf["connected"] else ("connecting..." if wf["connecting"] else "disconnected"), wf["ip"] or "-"),
            "mDNS:     {} ({})".format(
                mdns.fqdn if mdns is not None else "disabled",
                ("active" if mdns.active else "idle") if mdns is not None else "not compiled",
            ),
        ))

    if cmd == "mem":
        mem = hal.mem_info() if hasattr(hal, "mem_info") else hal.describe().get("memory", {})
        gc_free, gc_alloc = mem_free(), _hcall(gc, "mem_alloc", 0)
        cstats = getattr(shell.cv, "stats", {}) if shell is not None else {}
        if sub == "json":
            return {"heap": mem, "gc": {"free_bytes": gc_free, "alloc_bytes": gc_alloc}, "display": cstats}
        mg = mem.get
        lines = [
            "Internal: {} KB free | min {} KB | largest block {} KB".format(
                mg("heap_free_bytes", 0) // 1024, mg("heap_min_free_bytes", 0) // 1024, mg("heap_largest_block_bytes", 0) // 1024
            ),
            "DMA:      {} KB free | largest block {} KB".format(mg("dma_free_bytes", 0) // 1024, mg("dma_largest_block_bytes", 0) // 1024),
            "PSRAM:    {} KB  |  OOM: {} (last {} B)".format(mg("psram_bytes", 0) // 1024, mg("oom_count", 0), mg("oom_last_size", 0)),
            "MP GC:    {} KB free | {} KB alloc".format(gc_free // 1024, gc_alloc // 1024),
        ]
        if cstats:
            cg = cstats.get
            lines.append("Display:  {} frames | {} pushed / {} skipped | buf {} B ({}px band)".format(
                cg("frames", 0), cg("pushed", 0), cg("skipped", 0), cg("buf_bytes", 0), cg("band_h", 0)
            ))
        return "\n".join(lines)

    if cmd in ("selftest", "post"):
        return format_tty_report(run_checks(trigger_wifi=False))

    if cmd == "coredump":
        sub = sub or "status"
        if sub == "erase":
            if not hasattr(hal, "coredump_erase"):
                return "Core dump HAL binding unavailable."
            return "Flash ELF core dump erased." if hal.coredump_erase() else "Failed to erase core dump."
        cd = _hcall(hal, "coredump_info", {"enabled": False, "present": False, "size": 0})
        out = dict(cd)
        out["crash_code"] = format_crash_qr_payload(cd)
        if sub == "json":
            return out
        if not cd.get("present"):
            return "No Flash ELF core dump present (partition clean)." if cd.get("enabled", True) else "Flash ELF core dump is disabled in this firmware build."
        lines = [
            "CoreDump: {} bytes (ELF @ coredump partition)".format(cd.get("size", 0)),
            "Task:     {}  |  PC: {}  |  Cause: {}".format(cd.get("task") or "-", cd.get("pc") or "0x0", cd.get("cause", 0)),
        ]
        if cd.get("reason"):
            lines.append("Reason:   {}".format(cd["reason"]))
        bt = cd.get("backtrace") or ()
        if bt:
            bt_s = []
            for x in bt[:6]:
                bt_s.append(str(x))
            lines.append("Backtrace: " + " ".join(bt_s))
        if cd.get("sha256"):
            lines.append("App SHA:  {}".format(cd["sha256"]))
        if out["crash_code"]:
            lines.append("Code:     {}".format(out["crash_code"]))
        lines.append("Tip: Download raw ELF via GET :8266/api/diag/coredump?raw=1 or run `coredump erase`.")
        return "\n".join(lines)

    if cmd == "splash":
        if shell is None or not shell.cv.present:
            return "No display present on this board."
        shell.rerun_post()
        return "Replayed boot logo & live POST."

    if cmd == "i2c":
        sub = sub or "0"
        if sub == "json":
            return _hcall(hal, "bus_info", {})
        if sub == "info":
            binfo = _hcall(hal, "bus_info", {})
            out_lines = []
            for e in binfo.get("i2c", ()):
                eg = e.get
                out_lines.append("I2C{}: {}  SDA={} SCL={} {}kHz  tx={} err={} rec={} devs={}".format(
                    eg("port", 0), "READY" if eg("ready") else "IDLE", eg("sda", -1), eg("scl", -1),
                    int(eg("freq_hz", 0)) // 1000, eg("tx_count", 0), eg("err_count", 0), eg("recover_count", 0), eg("cached_devs", 0),
                ))
            for s in binfo.get("spi", ()):
                sg = s.get
                out_lines.append("SPI{}: READY  SCK={} MOSI={} MISO={}  locks={}".format(
                    sg("host", 0), sg("sck", -1), sg("mosi", -1), sg("miso", -1), sg("lock_count", 0)
                ))
            grv = binfo.get("grove", {})
            if grv.get("present"):
                out_lines.append("Grove Port.A: I2C{} (SDA={}, SCL={})".format(grv.get("port", 0), grv.get("sda", -1), grv.get("scl", -1)))
            sdc = binfo.get("sdcard", {})
            if sdc.get("present"):
                out_lines.append("microSD: SPI{} CS=GPIO{}".format(sdc.get("spi_host", 0), sdc.get("cs", -1)))
            return "\n".join(out_lines) if out_lines else "Bus telemetry unavailable."
        if sub == "recover":
            rport = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            return "I2C{} recovery: {}".format(rport, "OK" if (hasattr(hal, "i2c_recover") and hal.i2c_recover(rport)) else "FAILED")
        if sub == "grove":
            try:
                bus = grove_i2c()
                raw, port = bus.scan(), bus.port
            except Exception as exc:
                return "Grove I2C error: {}".format(exc)
        elif sub.isdigit():
            port = int(sub)
            raw = hal.i2c_scan(port) if hasattr(hal, "i2c_scan") else ()
        else:
            return _USAGE["i2c"]
        if not raw:
            return "No I2C devices detected on Port {}.".format(port)
        bid, pmic, lines = _hcall(hal, "board_info", {}).get("board_id", ""), _hcall(hal, "power_status", {}).get("pmic", ""), []
        for a in raw:
            lines.append("  0x{:02X}  {}".format(a, resolve_i2c_chip_name(a, bid, pmic)))
        return "\n".join(lines)

    if cmd == "wifi":
        sub = sub or "status"
        if sub == "status":
            return wifi.status()
        if sub == "scan":
            nets = wifi.scan()
            if not nets:
                return "No 2.4 GHz networks found."
            lines = []
            for n in nets:
                lines.append("  {:>4} dBm  ch {:>2}  {:5}  {}".format(n["rssi"], n["channel"], "OPEN" if n["open"] else "WPA2", n["ssid"]))
            return "\n".join(lines)
        if sub == "set" and len(parts) >= 3:
            wifi.connect(parts[2], " ".join(parts[3:]) if len(parts) > 3 else "", persist_primary=True)
            if shell is not None:
                shell.mark_dirty()
            return "Saved Wi-Fi '{}' to NVS and started connecting.".format(parts[2])
        return _USAGE["wifi"]

    if cmd == "mdns":
        if mdns is None:
            return "mdns module not compiled in this firmware."
        sub = sub or "status"
        if sub == "sync":
            ok, st = mdns.sync(force=True), mdns.status()
            return "mDNS {}: {} ({} services)".format("ACTIVE" if ok else "IDLE", st["fqdn"], len(st["services"]))
        st = mdns.status()
        if sub == "json":
            return st
        if sub == "status":
            lines = ["mDNS:     {} ({})".format(st["fqdn"], "ACTIVE" if st["active"] else "IDLE")]
            for svc in st["services"]:
                lines.append("  {:<20} :{}".format(svc["type"], svc["port"]))
            return "\n".join(lines)
        return _USAGE["mdns"]

    if cmd == "config":
        return cfg.public_dict()
    if cmd == "set" and len(parts) >= 3:
        cfg.set(parts[1], " ".join(parts[2:]), save=True)
        if shell is not None:
            shell.mark_dirty()
        return "Updated {} = {}".format(parts[1], cfg.public_dict().get(parts[1]))
    if cmd == "reset-config":
        cfg.reset()
        if shell is not None:
            shell.mark_dirty()
        return "NVS settings reset to factory defaults."

    if cmd == "apps":
        sub = sub or "list"
        apps_scr = shell._screens.get("apps") if shell is not None else None
        active = getattr(apps_scr, "active_app", None)
        if sub in ("list", "ls"):
            from pylotos import storage

            inv = app_store.list_apps(active_app=active, boot_app=cfg.get("boot_app", ""), boot_mode=cfg.get("boot_mode", "launcher"))
            items, sd_items = inv["apps"], storage.list_sd_apps(active_app=active)
            if not items and not sd_items:
                return "/apps: (empty)"
            lines = []
            for it in items:
                tags = []
                for tk, tl in (("running", "RUN"), ("autostart", "BOOT"), ("has_config", "CFG"), ("has_backup", "BAK")):
                    if it[tk]:
                        tags.append(tl)
                lines.append("  {:<18} {:>5} B{}".format(it["entry"], it["size"], (" [{}]".format(",".join(tags))) if tags else ""))
            for sit in sd_items:
                lines.append("  {:<18} {:>5} B{}".format(sit["name"], sit["size"], " [RUN,SD]" if sit["running"] else " [SD]"))
            st = inv["storage"]
            if st.get("total_kb", 0) > 0:
                lines.append("  LittleFS: {} KB free / {} KB total".format(st["free_kb"], st["total_kb"]))
            return "/apps:\n" + "\n".join(lines)
        if sub == "run" and len(parts) >= 3:
            if shell is None:
                return "No active shell."
            try:
                return "Started /apps/{}".format(shell.start_app(parts[2]))
            except Exception as exc:
                return "App start failed: {}".format(exc)
        if sub == "stop":
            if shell is None or not getattr(shell, "app_running", False):
                return "No app currently running."
            shell.app_stop_requested = True
            if apps_scr is not None and apps_scr._app_task is not None and hasattr(apps_scr._app_task, "cancel"):
                try:
                    apps_scr._app_task.cancel()
                except Exception:
                    pass
            return "Stop requested for {}.".format(active or "active app")
        if sub == "rollback" and len(parts) >= 3:
            try:
                return "Rolled back {}.".format(app_store.rollback_app(parts[2])["restored"])
            except Exception as exc:
                return "Rollback failed: {}".format(exc)
        if sub == "autostart" and len(parts) >= 3:
            tgt = parts[2].strip()
            if tgt.lower() in _CLR:
                cfg.update({"boot_app": "", "boot_mode": "launcher"}, save=True)
                return "Boot auto-start cleared (boot_mode=launcher)."
            try:
                app_name = app_store.normalize_app_name(tgt)
                cfg.update({"boot_app": app_name, "boot_mode": "app"}, save=True)
                return "Boot auto-start set to '{}'.".format(app_name)
            except Exception as exc:
                return "Autostart failed: {}".format(exc)
        if sub == "config" and len(parts) >= 3:
            if len(parts) == 3:
                return app_store.read_app_config(parts[2])
            try:
                return app_store.update_app_config(parts[2], json.loads(" ".join(parts[3:])), mode="merge")
            except Exception as exc:
                return "Config update failed: {}".format(exc)
        if sub == "logs":
            data = app_store.log_buf.read_since(int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0)
            if not data["lines"]:
                return "(no app log lines)"
            lines = []
            for ln in data["lines"]:
                lines.append("[{}] {}".format(ln["level"], ln["text"]))
            return "\n".join(lines)
        if sub in ("rm", "del", "delete") and len(parts) >= 3:
            try:
                return "Removed." if app_store.delete_app(parts[2], include_config=True) else "App not found."
            except Exception as exc:
                return "Delete failed: {}".format(exc)
        if sub == "git":
            if git_sync is None:
                return ("git_sync module not compiled in this firmware.", None)
            gsub = parts[2].lower() if len(parts) > 2 else "status"
            if gsub == "status":
                return git_sync.status()
            if gsub == "sync":
                try:
                    return git_sync.sync_now(force=len(parts) > 3 and parts[3].lower() in ("force", "1", "true"), shell=shell)
                except Exception as exc:
                    return "Git sync failed: {}".format(exc)
            if gsub == "set" and len(parts) >= 4:
                try:
                    params = {"repo": parts[3]}
                    if len(parts) >= 5:
                        params["ref"] = parts[4]
                    if len(parts) >= 6:
                        params["subpath"] = parts[5]
                    return git_sync.configure(params, save=True)
                except Exception as exc:
                    return "Git set failed: {}".format(exc)
            if gsub == "token" and len(parts) >= 4:
                tok = parts[3].strip()
                clr = tok.lower() in _CLR
                git_sync.configure({"clear_token": True} if clr else {"gh_token": tok}, save=True)
                return "Cleared protected NVS gh_token." if clr else "Saved write-only gh_token to NVS."
            if gsub in ("enable", "on", "disable", "off"):
                en = gsub in _ON
                git_sync.configure({"enabled": en}, save=True)
                return "Device Git Auto-Pull {}.".format("ENABLED" if en else "DISABLED")
            return _USAGE["apps_git"]
        return _USAGE["apps"]

    if cmd == "web":
        wsvc = getattr(shell, "web_svc", None) if shell is not None else None
        sub = sub or "status"
        if sub == "status":
            return wsvc.status() if wsvc is not None else {"enabled": bool(cfg.get("web_ui", True))}
        if sub in ("on", "enable", "off", "disable"):
            en = sub in _ON
            cfg.set("web_ui", en, save=True)
            if wsvc is not None:
                wsvc.start() if en else wsvc.stop()
            return "Native C WebServer ENABLED on :{}.".format(cfg.get("web_http_port", 80)) if en else "Native C WebServer DISABLED."
        if sub == "https" and len(parts) >= 3:
            en = parts[2].lower() in _ON
            cfg.set("web_https", en, save=True)
            if wsvc is not None and cfg.get("web_ui", True):
                wsvc.start()
            return "HTTPS :{} {}.".format(cfg.get("web_https_port", 443), "ENABLED" if en else "DISABLED")
        if sub == "selfsigned":
            ok = wsvc.generate_self_signed(parts[2] if len(parts) >= 3 else None) if wsvc is not None else False
            return "Generated ECDSA P-256 self-signed cert." if ok else "Self-signed cert unavailable."
        if sub == "acme":
            asub = parts[2].lower() if len(parts) >= 3 else "status"
            if asub == "status":
                return wsvc.status()["acme"] if wsvc is not None else {}
            if asub == "renew":
                return "Triggered Let's Encrypt renewal on Core 0." if (wsvc is not None and wsvc.renew_now()) else "ACME not active."
            if asub in ("enable", "on"):
                cfg.update({"acme_enabled": True, "web_https": True}, save=True)
                if wsvc is not None:
                    wsvc.start()
                return "Let's Encrypt auto-renewal ENABLED on Core 0."
            acme_msg = None
            if asub == "set" and len(parts) >= 4:
                patch = {"acme_domain": parts[3].strip()}
                if len(parts) >= 5:
                    patch["acme_email"] = parts[4].strip()
                if len(parts) >= 6:
                    ch = parts[5].strip().lower()
                    if ch in ("http", "http-01"):
                        patch["acme_challenge"] = "http-01"
                    elif ch in ("dns", "dns-01"):
                        patch["acme_challenge"] = "dns-01"
                    elif ch in ("duckdns", "cloudflare", "webhook"):
                        patch["acme_challenge"], patch["acme_dns_provider"] = "dns-01", ch
                if len(parts) >= 7:
                    patch["acme_dns_provider"] = parts[6].strip().lower()
                cfg.update(patch, save=True)
                if wsvc is not None:
                    wsvc.sync_acme()
                return wsvc.status()["acme"] if wsvc is not None else patch
            if asub == "token" and len(parts) >= 4:
                tok = parts[3].strip()
                clr = tok.lower() in _CLR
                cfg.set("acme_dns_token", "" if clr else tok, save=True)
                acme_msg = "Cleared protected NVS acme_dns_token." if clr else "Saved write-only acme_dns_token to NVS."
            elif asub == "zone" and len(parts) >= 4:
                cfg.set("acme_dns_zone_id", parts[3].strip(), save=True)
                acme_msg = "Saved acme_dns_zone_id."
            elif asub == "staging" and len(parts) >= 4:
                st_on = parts[3].lower() in _ON
                cfg.set("acme_staging", st_on, save=True)
                acme_msg = "Let's Encrypt staging {}.".format("ON" if st_on else "OFF")
            elif asub in ("disable", "off"):
                cfg.set("acme_enabled", False, save=True)
                acme_msg = "Let's Encrypt auto-renewal DISABLED."
            if acme_msg is not None:
                if wsvc is not None:
                    wsvc.sync_acme()
                return acme_msg
            return _USAGE["web_acme"]
        return _USAGE["web"]

    if cmd == "ota":
        sub = sub or "status"
        if sub == "status":
            info = ota_mgr.info()
            info["lan_port"] = 8266 if info.get("lan_ota") else None
            info["ota_channel"] = ota_mgr.get_channel()
            info["ota_branch"] = ota_mgr.get_branch()
            return info
        if sub == "channel":
            if len(parts) >= 3:
                try:
                    ch = ota_mgr.set_channel(parts[2])
                    return "OTA channel set to {} (run 'ota check' or 'ota update').".format(ch)
                except ValueError as exc:
                    return str(exc)
            ver = hal.board_info().get("kernel_version", "0.0.0")
            ch = ota_mgr.get_channel()
            br = ota_mgr.get_branch()
            lkg_url = str(sys_ota.status().get("lkg_url", "") or "")
            lkg_lbl = "none"
            if lkg_url:
                segs = lkg_url.split("/")
                lkg_lbl = segs[-2] if len(segs) >= 2 else "set"
            if ch == "custom" and br:
                return "{} [custom: {}] | LKG: {}".format(ver, br, lkg_lbl)
            return "{} [{}] | LKG: {}".format(ver, ch, lkg_lbl)
        if sub == "branch":
            if len(parts) >= 3:
                try:
                    br = ota_mgr.set_branch(parts[2], verify_remote=True)
                    return "OTA custom branch set to {} (run 'ota update').".format(br)
                except Exception as exc:
                    return "OTA branch error: {}".format(exc)
            br = ota_mgr.get_branch()
            ch = ota_mgr.get_channel()
            return "custom: {}".format(br) if (ch == "custom" and br) else "none (channel: {})".format(ch)
        if sub == "check":
            try:
                return ota_mgr.check_github_update()
            except Exception as exc:
                return "OTA check failed: {}".format(exc)
        if sub == "update":
            cv = shell.cv if shell is not None else None
            try:
                if len(parts) >= 3:
                    return ("OTA complete (sha256={}). Rebooting...".format(ota_mgr.pull_url(parts[2], sha256=parts[3] if len(parts) >= 4 else None, cv=cv)), "reboot")
                res = ota_mgr.update_from_github(force=False, cv=cv)
                if not res["updated"]:
                    return "Already up to date ({}).".format(res["release"]["release_version"])
                return ("OTA updated to {} (sha256={}). Rebooting...".format(res["release"]["release_version"], res["sha256"]), "reboot")
            except Exception as exc:
                return "OTA update failed: {}".format(exc)
        if sub == "rollback":
            try:
                sys_ota.rollback()
                return ("Rolling back...", "reboot")
            except Exception as exc:
                return "OTA rollback failed: {}".format(exc)
        return _USAGE["ota"]

    if cmd in ("screenshot", "snap", "shot"):
        if shell is None or not shell.cv.present:
            return "No display present on this board."
        return "Screenshot captured ({}x{}).".format(shell.cv.width, shell.cv.height) if shell.capture_screenshot() else "Screenshot unavailable."

    if cmd == "stream":
        if shell is None or not shell.cv.present:
            return "No display present on this board."
        sub = sub or "status"
        if sub in _ON:
            return "USB display stream: {} ({}x{}).".format("ON" if shell.set_usb_stream(True) else "UNAVAILABLE", shell.cv.width, shell.cv.height)
        if sub in _OFF:
            shell.set_usb_stream(False)
            return "USB display stream: OFF."
        return "USB display stream: {}.".format("ON" if _hcall(hal, "display_stream", False) else "OFF")

    if cmd == "key" and len(parts) >= 2:
        kcode = _REMOTE_KEYS.get(sub)
        if kcode is None:
            return _USAGE["key"]
        return "" if (shell is not None and shell.inject_key(kcode)) else "No active display UI."

    if cmd == "ip":
        ctrl, sub = _admin_for(shell), sub or "status"
        if sub == "status":
            st = wifi.status()
            return {"ip_mode": cfg.get("ip_mode", "dhcp"), "ip": st.get("ip", ""), "mask": st.get("mask", ""),
                    "gw": st.get("gw", ""), "dns": st.get("dns", ""), "ap_active": st.get("ap_active", False), "ap_ssid": st.get("ap_ssid", "")}
        if sub == "dhcp":
            ctrl.apply_patch({"ip_mode": "dhcp"})
            return "Switched IPv4 mode to DHCP and reconnecting."
        if sub == "static" and len(parts) >= 5:
            patch = {"ip_mode": "static", "ip_addr": parts[2], "ip_mask": parts[3], "ip_gw": parts[4]}
            if len(parts) >= 6:
                patch["ip_dns1"] = parts[5]
            try:
                ctrl.apply_patch(patch)
                return "Saved Static IPv4 {} and reconnecting.".format(parts[2])
            except ValueError as exc:
                return "IP error: {}".format(exc)
        return _USAGE["ip"]

    if cmd == "ssh":
        ctrl, wsvc, sub = _admin_for(shell), getattr(shell, "web_svc", None) if shell is not None else None, sub or "status"
        if sub == "status":
            return wsvc.status().get("ssh", {}) if wsvc is not None else {"enabled": bool(cfg.get("ssh_enabled", False))}
        if sub in ("on", "enable", "off", "disable"):
            en = sub in _ON
            ctrl.apply_patch({"ssh_enabled": en})
            return "Native C SSHv2 ENABLED on :{}.".format(cfg.get("ssh_port", 22)) if en else "Native C SSHv2 DISABLED."
        if sub == "port" and len(parts) >= 3:
            try:
                ctrl.apply_patch({"ssh_port": int(parts[2])})
                return "Updated SSHv2 port to :{}.".format(cfg.get("ssh_port", 22))
            except Exception as exc:
                return "SSH port error: {}".format(exc)
        if sub == "user" and len(parts) >= 3:
            ctrl.apply_patch({"ssh_user": parts[2].strip()})
            return "Updated SSH username to '{}'.".format(cfg.get("ssh_user", "admin"))
        if sub == "pubkey" and len(parts) >= 3:
            raw_pk = " ".join(parts[2:]).strip()
            clr = raw_pk.lower() in _CLR
            ctrl.apply_patch({"ssh_pubkey": "" if clr else raw_pk})
            return "Cleared SSH authorized public key." if clr else "Saved SSH authorized public key."
        return _USAGE["ssh"]

    if cmd == "beep":
        hz = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 880
        if hasattr(hal, "beep"):
            hal.beep(hz, 60, 45)
        return "Beep {} Hz".format(hz)

    if cmd == "imu":
        try:
            from pylotos import sensors
        except ImportError:
            return ("sensors module not compiled in this firmware.", None)

        dev = sensors.imu(0)
        if dev is None:
            return "No onboard IMU detected on I2C0."
        try:
            sample = dev.read()
        except Exception as exc:
            return "IMU read error: {}".format(exc)
        if sub == "json":
            return sample
        ax, ay, az = sample["accel"]
        gx, gy, gz = sample["gyro"]
        return "\n".join((
            "IMU:    {} @ {}".format(sample["chip"], sample["addr"]),
            "Accel:  X={:+.3f}g  Y={:+.3f}g  Z={:+.3f}g".format(ax, ay, az),
            "Gyro:   X={:+.1f}dps  Y={:+.1f}dps  Z={:+.1f}dps".format(gx, gy, gz),
            "Temp:   {}".format("{:.1f} C".format(sample["temp_c"]) if sample.get("temp_c") is not None else "n/a"),
        ))

    if cmd in ("time", "rtc", "date"):
        try:
            from pylotos import rtc
        except ImportError:
            return ("sensors/rtc module not compiled in this firmware.", None)

        sub = sub or "status"
        if sub == "sync":
            ok, st = wifi.sync_ntp(force=True), rtc.status()
            if not ok:
                return "NTP sync failed (check Wi-Fi). Current: {}".format(st["local"])
            return "NTP synced{}: {}".format(" + saved to BM8563" if st["hw_rtc"].get("present") else "", st["local"])
        st = rtc.status()
        if sub == "json":
            return st
        hw = st["hw_rtc"]
        hw_str = "{} ({}{})".format(hw["chip"], hw.get("utc", "?"), " VL_LOW" if hw.get("vl_low") else "") if hw.get("present") else "none (system RTC only)"
        return "Local:   {}\nUTC:     {}  (TZ={})\nHW RTC:  {}".format(st["local"], st["utc"], st["tz"], hw_str)

    if cmd == "sd":
        try:
            from pylotos import storage
        except ImportError:
            return ("sdcard module not compiled in this firmware.", None)

        sub = sub or "status"
        if sub == "json":
            return storage.status()
        if sub == "status":
            st = storage.status()
            if not st["supported"]:
                return "microSD slot not present on this board."
            if not st["mounted"]:
                return "microSD: unmounted (SPI{} CS=GPIO{}). Run `sd mount`.".format(st["spi_host"], st["cs"])
            return "microSD: mounted at {} | {} ({} MB) | {} KB free / {} KB total".format(
                st["mount_point"], st["name"] or "SD", st["size_mb"], st["free_kb"], st["total_kb"]
            )
        if sub == "mount":
            try:
                st = storage.mount_sd()
                _refresh_apps_scr(shell)
                return "Mounted microSD at {} ({} MB, {} KB free).".format(st["mount_point"], st["size_mb"], st["free_kb"])
            except Exception as exc:
                return "microSD mount failed: {}".format(exc)
        if sub in ("umount", "unmount", "eject"):
            storage.umount_sd()
            _refresh_apps_scr(shell)
            return "Unmounted microSD."
        if sub == "ls":
            try:
                items = storage.list_dir(parts[2] if len(parts) > 2 else None)
            except Exception as exc:
                return "SD ls failed: {}".format(exc)
            if not items:
                return "(empty)"
            out_lines = []
            for it in items:
                out_lines.append("  {:<22} {}".format(it["name"] + ("/" if it["is_dir"] else ""), "<DIR>" if it["is_dir"] else "{} B".format(it["size"])))
            return "\n".join(out_lines)
        if sub == "recover":
            try:
                if not storage.is_sd_mounted():
                    storage.mount_sd()
                info = storage.inspect_sd_recovery()
                if not info.get("has_config") and not info.get("has_recovery_bin"):
                    return "No /sd/pylotos-config.json or /sd/pylotos-recovery.bin found on microSD."
                res, parts_out = storage.apply_sd_recovery(), []
                if res.get("config_restored"):
                    parts_out.append("Config restored ({})".format(", ".join(res["config_keys"])))
                if res.get("recovery_flashed"):
                    parts_out.append("Recovery ota_1 flashed ({} B, sha256={}...)".format(res["recovery_size"], res["recovery_sha256"][:16]))
                return "SD Recovery OK: " + "; ".join(parts_out)
            except Exception as exc:
                return "SD recovery failed: {}".format(exc)
        return _USAGE["sd"]

    if cmd == "pm":
        sub = sub or "status"
        if sub in ("status", "json"):
            locks = _hcall(hal, "pm_locks", {"enabled": False})
            locks["sleep_sec"] = int(cfg.get("sleep_sec", 120) or 0)
            if shell is not None:
                locks["power_stage"] = getattr(shell, "_power_stage", "active")
            if sub == "json":
                return locks
            lg = locks.get
            return "PM: {} | DFS {}-{} MHz | auto_light_sleep={} | display_sleeping={} | sleep_sec={}".format(
                "ON" if lg("enabled") else "OFF", lg("min_mhz", 0), lg("max_mhz", 0),
                "yes" if lg("light_sleep") else "no", "yes" if lg("display_sleeping") else "no", lg("sleep_sec", 0),
            )
        if sub == "dfs":
            if len(parts) < 4:
                return "Usage: pm dfs <max_mhz> <min_mhz> [sleep|nosleep]"
            if not hasattr(hal, "pm_configure"):
                return "hal.pm_configure() unavailable in this firmware."
            try:
                ls = len(parts) > 4 and (parts[4].lower() in _ON or parts[4].lower() == "sleep")
                res = hal.pm_configure(int(parts[2]), int(parts[3]), ls)
                return "DFS configured: {}-{} MHz, auto_light_sleep={}".format(res.get("min_mhz"), res.get("max_mhz"), res.get("light_sleep"))
            except Exception as exc:
                return "PM DFS error: {}".format(exc)
        if sub == "display":
            if len(parts) < 3 or parts[2].lower() not in ("on", "off", "wake", "sleep"):
                return "Usage: pm display <on|off>"
            do_sleep = parts[2].lower() in ("off", "sleep")
            if hasattr(hal, "display_sleep"):
                hal.display_sleep(do_sleep)
                return "Display {}.".format("sleeping" if do_sleep else "awake")
            return "hal.display_sleep() unavailable."
        if sub == "sleep":
            ms = int(parts[2]) if len(parts) > 2 else 1000
            return "Woke from {} ms light sleep (cause={}).".format(ms, hal.light_sleep(ms)) if hasattr(hal, "light_sleep") else "hal.light_sleep() unavailable."
        return _USAGE["pm"]

    if cmd == "improv":
        try:
            from pylotos.captive_dns import captive_dns
            from pylotos.improv import improv_ble, improv_handler
        except ImportError:
            return ("improv module not compiled in this firmware.", None)

        if sub == "ble" and len(parts) > 2:
            arg = parts[2].lower()
            if arg in _ON:
                return "Improv BLE started." if improv_ble.start() else "Improv BLE unavailable on this board."
            if arg in _OFF:
                improv_ble.stop()
                return "Improv BLE stopped."
        return "Improv: state={} | ble={} | captive_dns={}".format(
            improv_handler.current_state(), "running" if improv_ble.is_running else "idle", "running" if captive_dns.is_running else "idle"
        )

    if cmd == "theme":
        try:
            from pylotos.ui.theme import theme_manager
        except ImportError:
            return ("display_ui module not compiled in this firmware.", None)

        if not sub:
            return "Theme: {} (available: {})".format(theme_manager.name, ", ".join(theme_manager.list_themes()))
        try:
            chosen = theme_manager.set_theme(sub)
            cfg.set("theme", chosen, save=True)
            if shell is not None and hasattr(shell, "cv"):
                shell.cv.invalidate()
                shell.mark_dirty()
            return "Theme set to '{}'.".format(chosen)
        except ValueError as exc:
            return str(exc)

    if cmd == "events":
        from pylotos.events import events

        return ("Topics: " + (", ".join(events.topics()) or "(none)")) if sub == "topics" else events.stats()

    if cmd == "svc":
        from pylotos.services import services

        sub = sub or "list"
        if sub == "json":
            return services.status()
        if sub in ("list", "status"):
            items = services.list_services()
            if not items:
                return "No background services discovered under /apps/*/manifest.json."
            lines = ["Services ({}):".format(len(items))]
            for it in items:
                lines.append("  {} [{}] boot={} ver={}".format(it["name"], it["state"], "on" if it["on_boot"] else "off", it["version"]))
            return "\n".join(lines)
        if sub in ("start", "stop") and len(parts) >= 3:
            target = parts[2]
            try:
                coro = services.start(target) if sub == "start" else services.stop(target)
                try:
                    create_task(coro)
                except Exception:
                    if hasattr(coro, "close"):
                        coro.close()
                    raise
                return "Service {} scheduled for '{}'.".format(sub, target)
            except Exception as exc:
                return "Service {} failed: {}".format(sub, exc)
        return _USAGE["svc"]

    if cmd == "store":
        sub = sub or "quota"
        if sub == "quota":
            qkb = int(cfg.get("apps_quota_kb", 0) or 0)
            return "App Store: used={} B | quota={} | catalog={}".format(
                app_store.apps_usage_bytes(), "{} KiB".format(qkb) if qkb > 0 else "unlimited", cfg.get("store_catalog_url", "")
            )
        if sub == "softboot" and len(parts) >= 3:
            from pylotos.apps.app_runner import schedule_soft_reset_app

            try:
                return ("Scheduled clean-heap soft reset into '{}'.".format(schedule_soft_reset_app(parts[2])), "reboot")
            except Exception as exc:
                return "Softboot failed: {}".format(exc)
        return _USAGE["store"]

    if cmd == "wireless":
        sub = sub or "status"
        if sub == "region" and len(parts) >= 3:
            rf = getattr(hal, "rf", None)
            if rf is not None and hasattr(rf, "set_region"):
                try:
                    reg = parts[2].upper()
                    rf.set_region(reg)
                    cfg.set("rf_region", reg, save=True)
                    return "RF region set to {}.".format(reg)
                except Exception as exc:
                    return "RF region error: {}".format(exc)
            return "hal.rf unavailable."
        if sub == "reset":
            return "Released {} app-owned wireless handles (OS net preserved).".format(_hcall(hal, "wireless_reset_app_handles", 0))
        desc = hal.describe()
        out = {"wireless": desc.get("wireless", {}), "expansion_ports": desc.get("expansion_ports", []), "usb": desc.get("usb", {})}
        rf = getattr(hal, "rf", None)
        if rf is not None and hasattr(rf, "duty_info"):
            try:
                out["duty"] = rf.duty_info()
            except Exception:
                pass
        return out

    if cmd == "overlay":
        try:
            from pylotos import overlays
        except ImportError:
            return ("overlays module not compiled in this firmware.", None)

        sub = sub or "list"
        if sub == "list":
            cat = overlays.load_overlays()
            lines = ["Hardware Overlays ({}):".format(len(cat))]
            for oid in sorted(cat.keys()):
                ov = cat[oid]
                lines.append("  {} [{} / {} @ {}]".format(oid, ov.get("subsystem"), ov.get("driver"), ov.get("port")))
            return "\n".join(lines)
        if sub == "apply" and len(parts) >= 3:
            try:
                persist = len(parts) >= 4 and parts[3].lower() in ("save", "persist", "1")
                return "Overlay applied: {}".format(json.dumps(overlays.apply_overlay(parts[2], persist=persist)))
            except Exception as exc:
                return "Overlay error: {}".format(exc)
        if sub == "remove" and len(parts) >= 3:
            overlays.remove_overlay(parts[2])
            return "Removed overlay '{}'.".format(parts[2])
        return _USAGE["overlay"]

    if cmd == "audio":
        return _hcall(hal, "audio_info", {"open": False})

    if cmd == "wired":
        sub = sub or "status"
        if sub == "reset":
            return "Released {} app-owned wired handles (OS net preserved).".format(_hcall(hal, "wired_reset_app_handles", 0))
        net_mod, can_mod, rs_mod = getattr(hal, "net", None), getattr(hal, "can", None), getattr(hal, "rs485", None)
        route = _hcall(net_mod, "active_route", "none") if net_mod is not None else "none"
        can_st = _hcall(can_mod, "stats", {"active": False}) if can_mod is not None else {"active": False}
        rs_st = _hcall(rs_mod, "stats", {"active": False}) if rs_mod is not None else {"active": False}
        if sub == "net":
            return {"active_route": route, "interfaces": _hcall(net_mod, "interfaces", {}) if net_mod is not None else {}}
        if sub == "can":
            return can_st
        if sub == "rs485":
            return rs_st
        return {"wired": hal.describe().get("wired", {}), "active_route": route, "can": can_st, "rs485": rs_st}

    if cmd == "modules":
        prof = pylotos.build_profile()
        mods = pylotos.modules()
        caps = hal.board_info().get("caps", []) if hasattr(hal, "board_info") else []
        payload = {"build_profile": prof, "modules": mods, "caps": caps}
        if sub == "json":
            return payload
        mod_txt = ", ".join(mods) if mods is not None else "(unreported / legacy)"
        return "Build profile: {}\nCaps:          {}\nModules:       {}".format(
            prof, ", ".join(caps) or "(none)", mod_txt
        )

    if cmd == "icd":
        try:
            from pylotos.icd import handle_tty_icd
        except ImportError:
            return "icd module not compiled in this firmware."
        try:
            return handle_tty_icd(parts[1:])
        except Exception as exc:
            return "ICD error: " + str(exc)

    return "Unknown command '{}'. Type 'help' or 'repl'.".format(cmd)


class USBTTYService:
    """Non-blocking line editor, Improv Serial v1 handler, and ANSI AdminTUI over USB Serial."""

    def __init__(self, shell=None):
        self.shell = shell
        self._buf = ""
        self._improv_buf = bytearray()
        self._tui = None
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

    def _write_improv_bytes(self, data):
        buf_out = getattr(sys.stdout, "buffer", None)
        if buf_out is not None:
            buf_out.write(data)
            if hasattr(buf_out, "flush"):
                buf_out.flush()
        elif isinstance(data, (bytes, bytearray)):
            chars = []
            for b in data:
                chars.append(chr(b))
            sys.stdout.write("".join(chars))
        else:
            sys.stdout.write(str(data))

    def feed_improv_bytes(self, raw, write_fn=None):
        """Feed raw Improv Serial v1 bytes and emit replies via `write_fn`."""
        try:
            from pylotos.improv import improv_handler
        except ImportError:
            return 0

        self._improv_buf.extend(raw)
        rem = improv_handler.process_serial_bytes(bytes(self._improv_buf), write_fn or self._write_improv_bytes)
        self._improv_buf = bytearray(rem)
        return len(self._improv_buf)

    def open_tui(self, write_fn=None):
        """Enter full-screen windowed ANSI Control Center TUI on USB Serial."""
        try:
            from pylotos.tui import AdminTUI
        except ImportError:
            (write_fn or sys.stdout.write)("tui module not compiled in this firmware.\r\n")
            return None

        self._tui = AdminTUI(self.shell, write_fn=write_fn or sys.stdout.write, transport="usb")
        self._tui.open()
        return self._tui

    def feed_tui_bytes(self, data):
        """Feed bytes directly into the active USB AdminTUI (used by poll_once & tests)."""
        if self._tui is None or not self._tui.active:
            return None
        res = self._tui.feed(data)
        if res in ("raw_repl", "reboot"):
            self._tui = None
            return res
        if res in ("cli", "exit"):
            self._tui = None
            self.print_prompt()
        return None

    def poll_once(self):
        """Read available USB serial characters without blocking.

        Returns:
            str | None: `"repl"` (drop to REPL), `"raw_repl"` (`mpremote`),
                `"reboot"`, or `None`.
        """
        if self._poller is None:
            return None
        had_input = False
        while self._poller.poll(0):
            ch = sys.stdin.read(1)
            if not ch:
                break
            had_input = True
            if self._tui is not None and self._tui.active:
                act = self.feed_tui_bytes(ch)
                if act in ("raw_repl", "reboot"):
                    return act
                continue

            code = ord(ch)
            # Detect Improv Serial v1 binary packet (`IMPROV\x01...`) without colliding with Ctrl+A
            if self._improv_buf or (self._buf == "IMPROV" and code == 0x01):
                if not self._improv_buf:
                    self._improv_buf.extend(b"IMPROV")
                    self._buf = ""
                self.feed_improv_bytes(bytes((code & 0xFF,)))
                continue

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
                if action == "tui":
                    self.open_tui()
                    continue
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
        if not had_input and self._tui is not None and self._tui.active:
            if self._tui.flush_esc() in ("cli", "exit"):
                self._tui = None
                self.print_prompt()
        return None
