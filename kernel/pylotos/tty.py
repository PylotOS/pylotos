"""Non-blocking USB Serial `pylot>` CLI service (`pylotos.tty`).

Coexists peacefully with the on-device LCD UI AND automatically yields to
MicroPython's native REPL whenever the user types `repl` / `Ctrl+C` OR when host
tools like `mpremote` send `Ctrl+A` (`0x01`, Raw REPL entry).
"""

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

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
from pylotos.bus import grove_i2c
from pylotos.config import cfg
from pylotos.git_sync import git_sync
from pylotos.mdns import mdns
from pylotos.ota import ota_mgr
from pylotos.post import (
    format_crash_qr_payload,
    format_tty_report,
    resolve_i2c_chip_name,
    run_checks,
)
from pylotos.ui import theme
from pylotos.wifi import wifi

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
  mem [json]                 Heap fragmentation, DMA, OOM, and UI band stats
  info                       Machine-readable JSON `pylotos.describe()`
  selftest                   Run full 7-stage hardware POST self-test
  coredump [status|json|erase] Inspect or erase Flash ELF crash core dump
  splash                     Replay the C boot logo & live POST on LCD
  i2c [0|1|grove|info|recover]  Scan/inspect/recover shared I2C buses
  imu [json]                 Read onboard 6-axis IMU (BMI270 / MPU6886 / QMI8658)
  time [status|json|sync]    Show local/UTC clock & BM8563 RTC or sync via NTP
  sd [status|json|mount|umount|ls|recover]  Mount/browse microSD (`/sd`) & offline recovery
  pm [status|json|dfs <max> <min> [sleep]|display <on|off>|sleep <ms>]  Power & DFS control
  improv [status|ble on|ble off]  Improv Wi-Fi Serial/BLE provisioning status & control
  screenshot                 Capture current LCD frame over USB (RLE-565)
  stream [on | off | status] Toggle live real-time USB display mirroring
  key <up|down|left|right|enter|esc|home>  Send remote navigation key to UI
  wifi status                Show current Wi-Fi SSID, IPv4, and RSSI
  wifi scan                  Scan nearby 2.4 GHz Wi-Fi networks
  wifi set <ssid> [password] Save primary Wi-Fi credentials to NVS & connect
  mdns [status|json|sync]    Show or re-announce `.local` mDNS hostname & services
  config                     Show persisted NVS settings (passwords masked)
  set <key> <value>          Update an NVS setting (e.g. `set brightness 90`)
  reset-config               Restore factory NVS defaults
  apps [list|run|stop|rollback|autostart|config|logs|rm]  Manage `/apps` & configs
  web [status|on|off|https|acme|selfsigned]  Manage C WebServer (:80/:443) & Let's Encrypt
  admin | setup | mc         Launch full-screen windowed Control Center TUI
  ip [status|dhcp|static <ip> <mask> <gw> [dns]]  Configure DHCP or Static IPv4
  wired [status|net|can|rs485|reset]  Inspect Ethernet/USB-NCM routing, CAN & RS-485
  ssh [status|on|off|port <n>|user <u>|pubkey <key|clear>]  Manage Core 0 SSHv2 (:22)
  ota [status|check|update|rollback]  Inspect or trigger OS Dual-OTA firmware updates
  beep [freq_hz]             Play a short diagnostic tone
  reboot                     Soft-reboot the microcontroller
  repl                       Exit `pylot>` shell to standard MicroPython `>>>` REPL"""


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
    cmd = parts[0].lower()

    if cmd in ("help", "?"):
        return (HELP_TEXT, None)

    if cmd in ("admin", "setup", "menuconfig", "mc"):
        return ("", "tui")

    if cmd in ("repl", "exit", "quit", "python"):
        return ("Entering MicroPython >>> REPL (Ctrl+D or `pylotos.os.start()` to resume UI)...", "repl")

    if cmd == "reboot":
        return ("Rebooting...", "reboot")

    if cmd == "info":
        return (json.dumps(pylotos.describe()), None)

    if cmd == "status":
        desc = hal.describe()
        mem = desc.get("memory", {})
        pwr = hal.power_status() if hasattr(hal, "power_status") else {}
        wf = wifi.status()
        mem_line = "Memory:   {} KB free".format(mem.get("heap_free_bytes", 0) // 1024)
        if "heap_min_free_bytes" in mem:
            mem_line += " (min {} KB, maxblk {} KB)".format(
                mem.get("heap_min_free_bytes", 0) // 1024,
                mem.get("heap_largest_block_bytes", 0) // 1024,
            )
        mem_line += "  |  {} KB PSRAM".format(mem.get("psram_bytes", 0) // 1024)
        bat_extra = ""
        if pwr.get("current_ma"):
            bat_extra += " {:+d}mA".format(int(pwr["current_ma"]))
        if pwr.get("vbus_mv"):
            bat_extra += " VBUS={}mV".format(int(pwr["vbus_mv"]))
        if pwr.get("temp_c") is not None:
            bat_extra += " {:.1f}C".format(float(pwr["temp_c"]))
        lines = [
            "Board:    {} ({} {})".format(desc["board_name"], desc["chip"], desc["hw_revision"]),
            "Kernel:   {}  |  OTA Slot: {}".format(desc["kernel_version"], desc["ota"]["running_slot"]),
            mem_line,
            "Battery:  {} mV ({}%) [{}]{}".format(
                pwr.get("battery_mv", 0),
                pwr.get("battery_pct", 0),
                pwr.get("pmic", "USB"),
                bat_extra,
            ),
            "Wi-Fi:    {}  IP={}".format(
                wf["ssid"] if wf["connected"] else ("connecting..." if wf["connecting"] else "disconnected"),
                wf["ip"] or "-",
            ),
            "mDNS:     {} ({})".format(
                mdns.fqdn,
                "active" if mdns.active else "idle",
            ),
        ]
        return ("\n".join(lines), None)

    if cmd == "mem":
        mem = (
            hal.mem_info()
            if hasattr(hal, "mem_info")
            else hal.describe().get("memory", {})
        )
        gc_free = getattr(gc, "mem_free", lambda: 0)()
        gc_alloc = getattr(gc, "mem_alloc", lambda: 0)()
        cstats = getattr(shell.cv, "stats", {}) if shell is not None else {}
        payload = {
            "heap": mem,
            "gc": {"free_bytes": gc_free, "alloc_bytes": gc_alloc},
            "display": cstats,
        }
        if len(parts) > 1 and parts[1].lower() == "json":
            return (json.dumps(payload), None)
        lines = [
            "Internal: {} KB free | min {} KB | largest block {} KB".format(
                mem.get("heap_free_bytes", 0) // 1024,
                mem.get("heap_min_free_bytes", 0) // 1024,
                mem.get("heap_largest_block_bytes", 0) // 1024,
            ),
            "DMA:      {} KB free | largest block {} KB".format(
                mem.get("dma_free_bytes", 0) // 1024,
                mem.get("dma_largest_block_bytes", 0) // 1024,
            ),
            "PSRAM:    {} KB  |  OOM: {} (last {} B)".format(
                mem.get("psram_bytes", 0) // 1024,
                mem.get("oom_count", 0),
                mem.get("oom_last_size", 0),
            ),
            "MP GC:    {} KB free | {} KB alloc".format(gc_free // 1024, gc_alloc // 1024),
        ]
        if cstats:
            lines.append(
                "Display:  {} frames | {} pushed / {} skipped | buf {} B ({}px band)".format(
                    cstats.get("frames", 0),
                    cstats.get("pushed", 0),
                    cstats.get("skipped", 0),
                    cstats.get("buf_bytes", 0),
                    cstats.get("band_h", 0),
                )
            )
        return ("\n".join(lines), None)

    if cmd in ("selftest", "post"):
        rep = run_checks(trigger_wifi=False)
        return (format_tty_report(rep), None)

    if cmd == "coredump":
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "erase":
            if not hasattr(hal, "coredump_erase"):
                return ("Core dump HAL binding unavailable.", None)
            ok = bool(hal.coredump_erase())
            return (
                "Flash ELF core dump erased." if ok else "Failed to erase core dump.",
                None,
            )
        cd = (
            hal.coredump_info()
            if hasattr(hal, "coredump_info")
            else {"enabled": False, "present": False, "size": 0}
        )
        out = dict(cd)
        out["crash_code"] = format_crash_qr_payload(cd)
        if sub == "json":
            return (json.dumps(out), None)
        if not cd.get("present"):
            if not cd.get("enabled", True):
                return ("Flash ELF core dump is disabled in this firmware build.", None)
            return ("No Flash ELF core dump present (partition clean).", None)
        lines = [
            "CoreDump: {} bytes (ELF @ coredump partition)".format(cd.get("size", 0)),
            "Task:     {}  |  PC: {}  |  Cause: {}".format(
                cd.get("task") or "-",
                cd.get("pc") or "0x0",
                cd.get("cause", 0),
            ),
        ]
        if cd.get("reason"):
            lines.append("Reason:   {}".format(cd["reason"]))
        bt = cd.get("backtrace") or ()
        if bt:
            lines.append("Backtrace: {}".format(" ".join(str(x) for x in bt[:6])))
        if cd.get("sha256"):
            lines.append("App SHA:  {}".format(cd["sha256"]))
        if out["crash_code"]:
            lines.append("Code:     {}".format(out["crash_code"]))
        lines.append("Tip: Download raw ELF via GET :8266/api/diag/coredump?raw=1 or run `coredump erase`.")
        return ("\n".join(lines), None)

    if cmd == "splash":
        if shell is None or not shell.cv.present:
            return ("No display present on this board.", None)
        shell.rerun_post()
        return ("Replayed boot logo & live POST.", None)

    if cmd == "i2c":
        sub = parts[1].lower() if len(parts) > 1 else "0"
        if sub == "json":
            binfo = hal.bus_info() if hasattr(hal, "bus_info") else {}
            return (json.dumps(binfo), None)
        if sub == "info":
            binfo = hal.bus_info() if hasattr(hal, "bus_info") else {}
            out_lines = []
            for entry in binfo.get("i2c", ()):
                out_lines.append(
                    "I2C{}: {}  SDA={} SCL={} {}kHz  tx={} err={} rec={} devs={}".format(
                        entry.get("port", 0),
                        "READY" if entry.get("ready") else "IDLE",
                        entry.get("sda", -1),
                        entry.get("scl", -1),
                        int(entry.get("freq_hz", 0)) // 1000,
                        entry.get("tx_count", 0),
                        entry.get("err_count", 0),
                        entry.get("recover_count", 0),
                        entry.get("cached_devs", 0),
                    )
                )
            for s_ent in binfo.get("spi", ()):
                out_lines.append(
                    "SPI{}: READY  SCK={} MOSI={} MISO={}  locks={}".format(
                        s_ent.get("host", 0),
                        s_ent.get("sck", -1),
                        s_ent.get("mosi", -1),
                        s_ent.get("miso", -1),
                        s_ent.get("lock_count", 0),
                    )
                )
            grv = binfo.get("grove", {})
            if grv.get("present"):
                out_lines.append(
                    "Grove Port.A: I2C{} (SDA={}, SCL={})".format(
                        grv.get("port", 0), grv.get("sda", -1), grv.get("scl", -1)
                    )
                )
            sdc = binfo.get("sdcard", {})
            if sdc.get("present"):
                out_lines.append(
                    "microSD: SPI{} CS=GPIO{}".format(sdc.get("spi_host", 0), sdc.get("cs", -1))
                )
            return ("\n".join(out_lines) if out_lines else "Bus telemetry unavailable.", None)
        if sub == "recover":
            rport = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            ok = bool(hal.i2c_recover(rport)) if hasattr(hal, "i2c_recover") else False
            return ("I2C{} recovery: {}".format(rport, "OK" if ok else "FAILED"), None)
        if sub == "grove":
            try:
                bus = grove_i2c()
                raw = bus.scan()
                port = bus.port
            except Exception as exc:
                return ("Grove I2C error: {}".format(exc), None)
        elif sub.isdigit():
            port = int(sub)
            raw = hal.i2c_scan(port) if hasattr(hal, "i2c_scan") else []
        else:
            return ("Usage: i2c [0 | 1 | grove | info | json | recover [0|1]]", None)
        if not raw:
            return ("No I2C devices detected on Port {}.".format(port), None)
        board_id = hal.board_info().get("board_id", "") if hasattr(hal, "board_info") else ""
        pmic = hal.power_status().get("pmic", "") if hasattr(hal, "power_status") else ""
        return (
            "\n".join(
                "  0x{:02X}  {}".format(a, resolve_i2c_chip_name(a, board_id, pmic))
                for a in raw
            ),
            None,
        )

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

    if cmd == "mdns":
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "sync":
            ok = mdns.sync(force=True)
            st = mdns.status()
            return (
                "mDNS {}: {} ({} services)".format(
                    "ACTIVE" if ok else "IDLE",
                    st["fqdn"],
                    len(st["services"]),
                ),
                None,
            )
        st = mdns.status()
        if sub == "json":
            return (json.dumps(st), None)
        if sub == "status":
            lines = [
                "mDNS:     {} ({})".format(st["fqdn"], "ACTIVE" if st["active"] else "IDLE"),
            ]
            for svc in st["services"]:
                lines.append("  {:<20} :{}".format(svc["type"], svc["port"]))
            return ("\n".join(lines), None)
        return ("Usage: mdns [status | json | sync]", None)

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
        sub = parts[1].lower() if len(parts) > 1 else "list"
        apps_scr = shell._screens.get("apps") if shell is not None else None
        active = getattr(apps_scr, "active_app", None)
        if sub in ("list", "ls"):
            from pylotos import storage

            inv = app_store.list_apps(
                active_app=active,
                boot_app=cfg.get("boot_app", ""),
                boot_mode=cfg.get("boot_mode", "launcher"),
            )
            items = inv["apps"]
            sd_items = storage.list_sd_apps(active_app=active)
            if not items and not sd_items:
                return ("/apps: (empty)", None)
            lines = []
            for it in items:
                tags = []
                if it["running"]:
                    tags.append("RUN")
                if it["autostart"]:
                    tags.append("BOOT")
                if it["has_config"]:
                    tags.append("CFG")
                if it["has_backup"]:
                    tags.append("BAK")
                tag_str = " [{}]".format(",".join(tags)) if tags else ""
                lines.append("  {:<18} {:>5} B{}".format(it["entry"], it["size"], tag_str))
            for sit in sd_items:
                tag_str = " [RUN,SD]" if sit["running"] else " [SD]"
                lines.append("  {:<18} {:>5} B{}".format(sit["name"], sit["size"], tag_str))
            st = inv["storage"]
            if st.get("total_kb", 0) > 0:
                lines.append(
                    "  LittleFS: {} KB free / {} KB total".format(st["free_kb"], st["total_kb"])
                )
            return ("/apps:\n" + "\n".join(lines), None)
        if sub == "run" and len(parts) >= 3:
            if shell is None:
                return ("No active shell.", None)
            try:
                app_name = shell.start_app(parts[2])
                return ("Started /apps/{}".format(app_name), None)
            except Exception as exc:
                return ("App start failed: {}".format(exc), None)
        if sub == "stop":
            if shell is None or not getattr(shell, "app_running", False):
                return ("No app currently running.", None)
            shell.app_stop_requested = True
            if apps_scr is not None and apps_scr._app_task is not None:
                if hasattr(apps_scr._app_task, "cancel"):
                    try:
                        apps_scr._app_task.cancel()
                    except Exception:
                        pass
            return ("Stop requested for {}.".format(active or "active app"), None)
        if sub == "rollback" and len(parts) >= 3:
            try:
                res = app_store.rollback_app(parts[2])
                return ("Rolled back {}.".format(res["restored"]), None)
            except Exception as exc:
                return ("Rollback failed: {}".format(exc), None)
        if sub == "autostart" and len(parts) >= 3:
            tgt = parts[2].strip()
            if tgt.lower() in ("off", "none", "clear", "-"):
                cfg.update({"boot_app": "", "boot_mode": "launcher"}, save=True)
                return ("Boot auto-start cleared (boot_mode=launcher).", None)
            try:
                app_name = app_store.normalize_app_name(tgt)
                cfg.update({"boot_app": app_name, "boot_mode": "app"}, save=True)
                return ("Boot auto-start set to '{}'.".format(app_name), None)
            except Exception as exc:
                return ("Autostart failed: {}".format(exc), None)
        if sub == "config" and len(parts) >= 3:
            app_arg = parts[2]
            if len(parts) == 3:
                return (json.dumps(app_store.read_app_config(app_arg)), None)
            raw_json = " ".join(parts[3:])
            try:
                patch = json.loads(raw_json)
                merged = app_store.update_app_config(app_arg, patch, mode="merge")
                return (json.dumps(merged), None)
            except Exception as exc:
                return ("Config update failed: {}".format(exc), None)
        if sub == "logs":
            since = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            data = app_store.log_buf.read_since(since)
            if not data["lines"]:
                return ("(no app log lines)", None)
            return (
                "\n".join("[{}] {}".format(ln["level"], ln["text"]) for ln in data["lines"]),
                None,
            )
        if sub in ("rm", "del", "delete") and len(parts) >= 3:
            try:
                removed = app_store.delete_app(parts[2], include_config=True)
                return ("Removed." if removed else "App not found.", None)
            except Exception as exc:
                return ("Delete failed: {}".format(exc), None)
        if sub == "git":
            gsub = parts[2].lower() if len(parts) > 2 else "status"
            if gsub == "status":
                return (json.dumps(git_sync.status()), None)
            if gsub == "sync":
                force = len(parts) > 3 and parts[3].lower() in ("force", "1", "true")
                try:
                    res = git_sync.sync_now(force=force, shell=shell)
                    return (json.dumps(res), None)
                except Exception as exc:
                    return ("Git sync failed: {}".format(exc), None)
            if gsub == "set" and len(parts) >= 4:
                try:
                    params = {"repo": parts[3]}
                    if len(parts) >= 5:
                        params["ref"] = parts[4]
                    if len(parts) >= 6:
                        params["subpath"] = parts[5]
                    return (json.dumps(git_sync.configure(params, save=True)), None)
                except Exception as exc:
                    return ("Git set failed: {}".format(exc), None)
            if gsub == "token" and len(parts) >= 4:
                tok = parts[3].strip()
                if tok.lower() in ("clear", "off", "none", "-"):
                    git_sync.configure({"clear_token": True}, save=True)
                    return ("Cleared protected NVS gh_token.", None)
                git_sync.configure({"gh_token": tok}, save=True)
                return ("Saved write-only gh_token to NVS.", None)
            if gsub in ("enable", "on"):
                git_sync.configure({"enabled": True}, save=True)
                return ("Device Git Auto-Pull ENABLED.", None)
            if gsub in ("disable", "off"):
                git_sync.configure({"enabled": False}, save=True)
                return ("Device Git Auto-Pull DISABLED.", None)
            return (
                "Usage: apps git [status | sync [force] | set <repo> [ref] [subpath] | "
                "token <pat|clear> | enable | disable]",
                None,
            )
        return (
            "Usage: apps [list | run <name> | stop | rollback <name> | "
            "autostart <name|off> | config <name> [json] | logs | git ... | rm <name>]",
            None,
        )

    if cmd == "web":
        wsvc = getattr(shell, "web_svc", None) if shell is not None else None
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "status":
            if wsvc is not None:
                return (json.dumps(wsvc.status()), None)
            return (json.dumps({"enabled": bool(cfg.get("web_ui", True))}), None)
        if sub in ("on", "enable"):
            cfg.set("web_ui", True, save=True)
            if wsvc is not None:
                wsvc.start()
            return ("Native C WebServer ENABLED on :{}.".format(cfg.get("web_http_port", 80)), None)
        if sub in ("off", "disable"):
            cfg.set("web_ui", False, save=True)
            if wsvc is not None:
                wsvc.stop()
            return ("Native C WebServer DISABLED.", None)
        if sub == "https" and len(parts) >= 3:
            en = parts[2].lower() in ("on", "enable", "1", "true")
            cfg.set("web_https", en, save=True)
            if wsvc is not None and cfg.get("web_ui", True):
                wsvc.start()
            return ("HTTPS :{} {}.".format(cfg.get("web_https_port", 443), "ENABLED" if en else "DISABLED"), None)
        if sub == "selfsigned":
            cn = parts[2] if len(parts) >= 3 else None
            ok = wsvc.generate_self_signed(cn) if wsvc is not None else False
            return ("Generated ECDSA P-256 self-signed cert." if ok else "Self-signed cert unavailable.", None)
        if sub == "acme":
            asub = parts[2].lower() if len(parts) >= 3 else "status"
            if asub == "status":
                st = wsvc.status()["acme"] if wsvc is not None else {}
                return (json.dumps(st), None)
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
                        patch["acme_challenge"] = "dns-01"
                        patch["acme_dns_provider"] = ch
                if len(parts) >= 7:
                    patch["acme_dns_provider"] = parts[6].strip().lower()
                cfg.update(patch, save=True)
                if wsvc is not None:
                    wsvc.sync_acme()
                return (json.dumps(wsvc.status()["acme"] if wsvc is not None else patch), None)
            if asub == "token" and len(parts) >= 4:
                tok = parts[3].strip()
                if tok.lower() in ("clear", "off", "none", "-"):
                    cfg.set("acme_dns_token", "", save=True)
                    if wsvc is not None:
                        wsvc.sync_acme()
                    return ("Cleared protected NVS acme_dns_token.", None)
                cfg.set("acme_dns_token", tok, save=True)
                if wsvc is not None:
                    wsvc.sync_acme()
                return ("Saved write-only acme_dns_token to NVS.", None)
            if asub == "zone" and len(parts) >= 4:
                cfg.set("acme_dns_zone_id", parts[3].strip(), save=True)
                if wsvc is not None:
                    wsvc.sync_acme()
                return ("Saved acme_dns_zone_id.", None)
            if asub == "staging" and len(parts) >= 4:
                st_on = parts[3].lower() in ("on", "1", "true", "yes")
                cfg.set("acme_staging", st_on, save=True)
                if wsvc is not None:
                    wsvc.sync_acme()
                return ("Let's Encrypt staging {}.".format("ON" if st_on else "OFF"), None)
            if asub in ("enable", "on"):
                cfg.update({"acme_enabled": True, "web_https": True}, save=True)
                if wsvc is not None:
                    wsvc.start()
                return ("Let's Encrypt auto-renewal ENABLED on Core 0.", None)
            if asub in ("disable", "off"):
                cfg.set("acme_enabled", False, save=True)
                if wsvc is not None:
                    wsvc.sync_acme()
                return ("Let's Encrypt auto-renewal DISABLED.", None)
            if asub == "renew":
                ok = wsvc.renew_now() if wsvc is not None else False
                return ("Triggered Let's Encrypt renewal on Core 0." if ok else "ACME not active.", None)
            return (
                "Usage: web acme [status | set <domain> [email] [http-01|duckdns|cloudflare|webhook] | "
                "token <secret|clear> | zone <id> | staging <on|off> | enable | disable | renew]",
                None,
            )
        return (
            "Usage: web [status | on | off | https <on|off> | selfsigned [cn] | acme ...]",
            None,
        )

    if cmd == "ota":
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "status":
            info = ota_mgr.info()
            info["lan_port"] = 8266 if info.get("lan_ota") else None
            return (json.dumps(info), None)
        if sub == "check":
            try:
                rel = ota_mgr.check_github_update()
                return (json.dumps(rel), None)
            except Exception as exc:
                return ("OTA check failed: {}".format(exc), None)
        if sub == "update":
            cv = shell.cv if shell is not None else None
            try:
                if len(parts) >= 3:
                    url = parts[2]
                    sha = parts[3] if len(parts) >= 4 else None
                    out_sha = ota_mgr.pull_url(url, sha256=sha, cv=cv)
                    return ("OTA complete (sha256={}). Rebooting...".format(out_sha), "reboot")
                res = ota_mgr.update_from_github(force=False, cv=cv)
                if not res["updated"]:
                    return ("Already up to date ({}).".format(res["release"]["release_version"]), None)
                return ("OTA updated to {} (sha256={}). Rebooting...".format(
                    res["release"]["release_version"], res["sha256"]
                ), "reboot")
            except Exception as exc:
                return ("OTA update failed: {}".format(exc), None)
        if sub == "rollback":
            try:
                sys_ota.rollback()
                return ("Rolling back...", "reboot")
            except Exception as exc:
                return ("OTA rollback failed: {}".format(exc), None)
        return ("Usage: ota [status | check | update [url] [sha256] | rollback]", None)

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

    if cmd == "ip":
        from pylotos.admin import AdminController

        ctrl = getattr(shell, "admin", None) or AdminController(shell)
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "status":
            st = wifi.status()
            return (
                json.dumps(
                    {
                        "ip_mode": cfg.get("ip_mode", "dhcp"),
                        "ip": st.get("ip", ""),
                        "mask": st.get("mask", ""),
                        "gw": st.get("gw", ""),
                        "dns": st.get("dns", ""),
                        "ap_active": st.get("ap_active", False),
                        "ap_ssid": st.get("ap_ssid", ""),
                    }
                ),
                None,
            )
        if sub == "dhcp":
            ctrl.apply_patch({"ip_mode": "dhcp"})
            return ("Switched IPv4 mode to DHCP and reconnecting.", None)
        if sub == "static" and len(parts) >= 5:
            patch = {
                "ip_mode": "static",
                "ip_addr": parts[2],
                "ip_mask": parts[3],
                "ip_gw": parts[4],
            }
            if len(parts) >= 6:
                patch["ip_dns1"] = parts[5]
            try:
                ctrl.apply_patch(patch)
                return ("Saved Static IPv4 {} and reconnecting.".format(parts[2]), None)
            except ValueError as exc:
                return ("IP error: {}".format(exc), None)
        return ("Usage: ip [status | dhcp | static <ip> <mask> <gw> [dns]]", None)

    if cmd == "ssh":
        from pylotos.admin import AdminController

        ctrl = getattr(shell, "admin", None) or AdminController(shell)
        wsvc = getattr(shell, "web_svc", None) if shell is not None else None
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "status":
            st = wsvc.status().get("ssh", {}) if wsvc is not None else {"enabled": bool(cfg.get("ssh_enabled", False))}
            return (json.dumps(st), None)
        if sub in ("on", "enable"):
            ctrl.apply_patch({"ssh_enabled": True})
            return ("Native C SSHv2 ENABLED on :{}.".format(cfg.get("ssh_port", 22)), None)
        if sub in ("off", "disable"):
            ctrl.apply_patch({"ssh_enabled": False})
            return ("Native C SSHv2 DISABLED.", None)
        if sub == "port" and len(parts) >= 3:
            try:
                ctrl.apply_patch({"ssh_port": int(parts[2])})
                return ("Updated SSHv2 port to :{}.".format(cfg.get("ssh_port", 22)), None)
            except Exception as exc:
                return ("SSH port error: {}".format(exc), None)
        if sub == "user" and len(parts) >= 3:
            ctrl.apply_patch({"ssh_user": parts[2].strip()})
            return ("Updated SSH username to '{}'.".format(cfg.get("ssh_user", "admin")), None)
        if sub == "pubkey" and len(parts) >= 3:
            raw_pk = " ".join(parts[2:]).strip()
            if raw_pk.lower() in ("clear", "none", "off", "-"):
                ctrl.apply_patch({"ssh_pubkey": ""})
                return ("Cleared SSH authorized public key.", None)
            ctrl.apply_patch({"ssh_pubkey": raw_pk})
            return ("Saved SSH authorized public key.", None)
        return ("Usage: ssh [status | on | off | port <n> | user <u> | pubkey <key|clear>]", None)

    if cmd == "beep":
        hz = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 880
        if hasattr(hal, "beep"):
            hal.beep(hz, 60, 45)
        return ("Beep {} Hz".format(hz), None)

    if cmd == "imu":
        from pylotos import sensors

        dev = sensors.imu(0)
        if dev is None:
            return ("No onboard IMU detected on I2C0.", None)
        try:
            sample = dev.read()
        except Exception as exc:
            return ("IMU read error: {}".format(exc), None)
        if len(parts) > 1 and parts[1].lower() == "json":
            return (json.dumps(sample), None)
        ax, ay, az = sample["accel"]
        gx, gy, gz = sample["gyro"]
        t_str = "{:.1f} C".format(sample["temp_c"]) if sample.get("temp_c") is not None else "n/a"
        lines = [
            "IMU:    {} @ {}".format(sample["chip"], sample["addr"]),
            "Accel:  X={:+.3f}g  Y={:+.3f}g  Z={:+.3f}g".format(ax, ay, az),
            "Gyro:   X={:+.1f}dps  Y={:+.1f}dps  Z={:+.1f}dps".format(gx, gy, gz),
            "Temp:   {}".format(t_str),
        ]
        return ("\n".join(lines), None)

    if cmd in ("time", "rtc", "date"):
        from pylotos import rtc

        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "sync":
            ok = wifi.sync_ntp(force=True)
            st = rtc.status()
            if not ok:
                return ("NTP sync failed (check Wi-Fi). Current: {}".format(st["local"]), None)
            hw_note = " + saved to BM8563" if st["hw_rtc"].get("present") else ""
            return ("NTP synced{}: {}".format(hw_note, st["local"]), None)
        st = rtc.status()
        if sub == "json":
            return (json.dumps(st), None)
        hw = st["hw_rtc"]
        if hw.get("present"):
            hw_str = "{} ({}{})".format(
                hw["chip"],
                hw.get("utc", "?"),
                " VL_LOW" if hw.get("vl_low") else "",
            )
        else:
            hw_str = "none (system RTC only)"
        lines = [
            "Local:   {}".format(st["local"]),
            "UTC:     {}  (TZ={})".format(st["utc"], st["tz"]),
            "HW RTC:  {}".format(hw_str),
        ]
        return ("\n".join(lines), None)

    if cmd == "sd":
        from pylotos import storage

        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "json":
            return (json.dumps(storage.status()), None)
        if sub == "status":
            st = storage.status()
            if not st["supported"]:
                return ("microSD slot not present on this board.", None)
            if not st["mounted"]:
                return (
                    "microSD: unmounted (SPI{} CS=GPIO{}). Run `sd mount`.".format(
                        st["spi_host"], st["cs"]
                    ),
                    None,
                )
            return (
                "microSD: mounted at {} | {} ({} MB) | {} KB free / {} KB total".format(
                    st["mount_point"],
                    st["name"] or "SD",
                    st["size_mb"],
                    st["free_kb"],
                    st["total_kb"],
                ),
                None,
            )
        if sub == "mount":
            try:
                st = storage.mount_sd()
                apps_scr = shell._screens.get("apps") if shell is not None else None
                if apps_scr is not None:
                    apps_scr.refresh()
                return (
                    "Mounted microSD at {} ({} MB, {} KB free).".format(
                        st["mount_point"], st["size_mb"], st["free_kb"]
                    ),
                    None,
                )
            except Exception as exc:
                return ("microSD mount failed: {}".format(exc), None)
        if sub in ("umount", "unmount", "eject"):
            storage.umount_sd()
            apps_scr = shell._screens.get("apps") if shell is not None else None
            if apps_scr is not None:
                apps_scr.refresh()
            return ("Unmounted microSD.", None)
        if sub == "ls":
            target = parts[2] if len(parts) > 2 else None
            try:
                items = storage.list_dir(target)
            except Exception as exc:
                return ("SD ls failed: {}".format(exc), None)
            if not items:
                return ("(empty)", None)
            out_lines = [
                "  {:<22} {}".format(
                    it["name"] + ("/" if it["is_dir"] else ""),
                    "<DIR>" if it["is_dir"] else "{} B".format(it["size"]),
                )
                for it in items
            ]
            return ("\n".join(out_lines), None)
        if sub == "recover":
            try:
                if not storage.is_sd_mounted():
                    storage.mount_sd()
                info = storage.inspect_sd_recovery()
                if not info.get("has_config") and not info.get("has_recovery_bin"):
                    return (
                        "No /sd/pylotos-config.json or /sd/pylotos-recovery.bin found on microSD.",
                        None,
                    )
                res = storage.apply_sd_recovery()
                parts_out = []
                if res.get("config_restored"):
                    parts_out.append("Config restored ({})".format(", ".join(res["config_keys"])))
                if res.get("recovery_flashed"):
                    parts_out.append(
                        "Recovery ota_1 flashed ({} B, sha256={}...)".format(
                            res["recovery_size"], res["recovery_sha256"][:16]
                        )
                    )
                return ("SD Recovery OK: " + "; ".join(parts_out), None)
            except Exception as exc:
                return ("SD recovery failed: {}".format(exc), None)
        return ("Usage: sd [status | json | mount | umount | ls [path] | recover]", None)

    if cmd == "pm":
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub in ("status", "json"):
            locks = hal.pm_locks() if hasattr(hal, "pm_locks") else {"enabled": False}
            locks["sleep_sec"] = int(cfg.get("sleep_sec", 120) or 0)
            if shell is not None:
                locks["power_stage"] = getattr(shell, "_power_stage", "active")
            if sub == "json":
                return (json.dumps(locks), None)
            return (
                "PM: {} | DFS {}-{} MHz | auto_light_sleep={} | display_sleeping={} | sleep_sec={}".format(
                    "ON" if locks.get("enabled") else "OFF",
                    locks.get("min_mhz", 0),
                    locks.get("max_mhz", 0),
                    "yes" if locks.get("light_sleep") else "no",
                    "yes" if locks.get("display_sleeping") else "no",
                    locks.get("sleep_sec", 0),
                ),
                None,
            )
        if sub == "dfs":
            if len(parts) < 4:
                return ("Usage: pm dfs <max_mhz> <min_mhz> [sleep|nosleep]", None)
            if not hasattr(hal, "pm_configure"):
                return ("hal.pm_configure() unavailable in this firmware.", None)
            try:
                mx = int(parts[2])
                mn = int(parts[3])
                ls = len(parts) > 4 and parts[4].lower() in ("1", "true", "yes", "sleep", "on")
                res = hal.pm_configure(mx, mn, ls)
                return (
                    "DFS configured: {}-{} MHz, auto_light_sleep={}".format(
                        res.get("min_mhz"), res.get("max_mhz"), res.get("light_sleep")
                    ),
                    None,
                )
            except Exception as exc:
                return ("PM DFS error: {}".format(exc), None)
        if sub == "display":
            if len(parts) < 3 or parts[2].lower() not in ("on", "off", "wake", "sleep"):
                return ("Usage: pm display <on|off>", None)
            do_sleep = parts[2].lower() in ("off", "sleep")
            if hasattr(hal, "display_sleep"):
                hal.display_sleep(do_sleep)
                return ("Display {}.".format("sleeping" if do_sleep else "awake"), None)
            return ("hal.display_sleep() unavailable.", None)
        if sub == "sleep":
            ms = int(parts[2]) if len(parts) > 2 else 1000
            if not hasattr(hal, "light_sleep"):
                return ("hal.light_sleep() unavailable.", None)
            cause = hal.light_sleep(ms)
            return ("Woke from {} ms light sleep (cause={}).".format(ms, cause), None)
        return ("Usage: pm [status | json | dfs <max> <min> [sleep] | display <on|off> | sleep <ms>]", None)

    if cmd == "improv":
        from pylotos.captive_dns import captive_dns
        from pylotos.improv import improv_ble, improv_handler

        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "ble" and len(parts) > 2:
            arg = parts[2].lower()
            if arg in ("on", "start"):
                ok = improv_ble.start()
                return ("Improv BLE started." if ok else "Improv BLE unavailable on this board.", None)
            if arg in ("off", "stop"):
                improv_ble.stop()
                return ("Improv BLE stopped.", None)
        return (
            "Improv: state={} | ble={} | captive_dns={}".format(
                improv_handler.current_state(),
                "running" if improv_ble.is_running else "idle",
                "running" if captive_dns.is_running else "idle",
            ),
            None,
        )

    if cmd == "theme":
        from pylotos.ui.theme import theme_manager

        if len(parts) == 1:
            return ("Theme: {} (available: {})".format(theme_manager.name, ", ".join(theme_manager.list_themes())), None)
        target = parts[1].lower()
        try:
            chosen = theme_manager.set_theme(target)
            cfg.set("theme", chosen, save=True)
            if shell is not None and hasattr(shell, "cv"):
                shell.cv.invalidate()
                shell.mark_dirty()
            return ("Theme set to '{}'.".format(chosen), None)
        except ValueError as exc:
            return (str(exc), None)

    if cmd == "events":
        from pylotos.events import events

        sub = parts[1].lower() if len(parts) > 1 else "stats"
        if sub == "topics":
            return ("Topics: " + (", ".join(events.topics()) or "(none)"), None)
        return (json.dumps(events.stats()), None)

    if cmd == "svc":
        from pylotos.services import services

        sub = parts[1].lower() if len(parts) > 1 else "list"
        if sub == "json":
            return (json.dumps(services.status()), None)
        if sub in ("list", "status"):
            items = services.list_services()
            if not items:
                return ("No background services discovered under /apps/*/manifest.json.", None)
            lines = ["Services ({}):".format(len(items))]
            for it in items:
                lines.append(
                    "  {} [{}] boot={} ver={}".format(
                        it["name"], it["state"], "on" if it["on_boot"] else "off", it["version"]
                    )
                )
            return ("\n".join(lines), None)
        if sub in ("start", "stop") and len(parts) >= 3:
            target = parts[2]
            try:
                if hasattr(asyncio, "create_task"):
                    coro = services.start(target) if sub == "start" else services.stop(target)
                    asyncio.create_task(coro)
                return ("Service {} scheduled for '{}'.".format(sub, target), None)
            except Exception as exc:
                return ("Service {} failed: {}".format(sub, exc), None)
        return ("Usage: svc [list | status | json | start <name> | stop <name>]", None)

    if cmd == "store":
        sub = parts[1].lower() if len(parts) > 1 else "quota"
        if sub == "quota":
            used = app_store.apps_usage_bytes()
            qkb = int(cfg.get("apps_quota_kb", 0) or 0)
            return (
                "App Store: used={} B | quota={} | catalog={}".format(
                    used, "{} KiB".format(qkb) if qkb > 0 else "unlimited", cfg.get("store_catalog_url", "")
                ),
                None,
            )
        if sub == "softboot" and len(parts) >= 3:
            from pylotos.apps.app_runner import schedule_soft_reset_app

            try:
                app_name = schedule_soft_reset_app(parts[2])
                return ("Scheduled clean-heap soft reset into '{}'.".format(app_name), "reboot")
            except Exception as exc:
                return ("Softboot failed: {}".format(exc), None)
        return ("Usage: store [quota | softboot <app>]", None)

    if cmd == "wireless":
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "region" and len(parts) >= 3:
            if hasattr(hal, "rf") and hasattr(hal.rf, "set_region"):
                try:
                    hal.rf.set_region(parts[2].upper())
                    cfg.set("rf_region", parts[2].upper(), save=True)
                    return ("RF region set to {}.".format(parts[2].upper()), None)
                except Exception as exc:
                    return ("RF region error: {}".format(exc), None)
            return ("hal.rf unavailable.", None)
        if sub == "reset":
            n = hal.wireless_reset_app_handles() if hasattr(hal, "wireless_reset_app_handles") else 0
            return ("Released {} app-owned wireless handles (OS net preserved).".format(n), None)
        desc = hal.describe()
        out = {
            "wireless": desc.get("wireless", {}),
            "expansion_ports": desc.get("expansion_ports", []),
            "usb": desc.get("usb", {}),
        }
        if hasattr(hal, "rf") and hasattr(hal.rf, "duty_info"):
            try:
                out["duty"] = hal.rf.duty_info()
            except Exception:
                pass
        return (json.dumps(out), None)

    if cmd == "overlay":
        from pylotos import overlays

        sub = parts[1].lower() if len(parts) > 1 else "list"
        if sub == "list":
            cat = overlays.load_overlays()
            lines = ["Hardware Overlays ({}):".format(len(cat))]
            for oid in sorted(cat.keys()):
                ov = cat[oid]
                lines.append("  {} [{} / {} @ {}]".format(oid, ov.get("subsystem"), ov.get("driver"), ov.get("port")))
            return ("\n".join(lines), None)
        if sub == "apply" and len(parts) >= 3:
            try:
                persist = len(parts) >= 4 and parts[3].lower() in ("save", "persist", "1")
                res = overlays.apply_overlay(parts[2], persist=persist)
                return ("Overlay applied: {}".format(json.dumps(res)), None)
            except Exception as exc:
                return ("Overlay error: {}".format(exc), None)
        if sub == "remove" and len(parts) >= 3:
            overlays.remove_overlay(parts[2])
            return ("Removed overlay '{}'.".format(parts[2]), None)
        return ("Usage: overlay [list | apply <id> [save] | remove <id>]", None)

    if cmd == "audio":
        info = hal.audio_info() if hasattr(hal, "audio_info") else {"open": False}
        return (json.dumps(info), None)

    if cmd == "wired":
        sub = parts[1].lower() if len(parts) > 1 else "status"
        if sub == "reset":
            n = hal.wired_reset_app_handles() if hasattr(hal, "wired_reset_app_handles") else 0
            return ("Released {} app-owned wired handles (OS net preserved).".format(n), None)
        if sub == "net":
            ifaces = hal.net.interfaces() if (hasattr(hal, "net") and hasattr(hal.net, "interfaces")) else {}
            route = hal.net.active_route() if (hasattr(hal, "net") and hasattr(hal.net, "active_route")) else "none"
            return (json.dumps({"active_route": route, "interfaces": ifaces}), None)
        if sub == "can":
            st = hal.can.stats() if (hasattr(hal, "can") and hasattr(hal.can, "stats")) else {"active": False}
            return (json.dumps(st), None)
        if sub == "rs485":
            st = hal.rs485.stats() if (hasattr(hal, "rs485") and hasattr(hal.rs485, "stats")) else {"active": False}
            return (json.dumps(st), None)
        desc = hal.describe()
        out = {
            "wired": desc.get("wired", {}),
            "active_route": (
                hal.net.active_route() if (hasattr(hal, "net") and hasattr(hal.net, "active_route")) else "none"
            ),
            "can": hal.can.stats() if (hasattr(hal, "can") and hasattr(hal.can, "stats")) else {"active": False},
            "rs485": (
                hal.rs485.stats() if (hasattr(hal, "rs485") and hasattr(hal.rs485, "stats")) else {"active": False}
            ),
        }
        return (json.dumps(out), None)

    return ("Unknown command '{}'. Type 'help' or 'repl'.".format(cmd), None)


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
            sys.stdout.write("".join(chr(b) for b in data))
        else:
            sys.stdout.write(str(data))

    def feed_improv_bytes(self, raw, write_fn=None):
        """Feed raw Improv Serial v1 bytes and emit replies via `write_fn`."""
        from pylotos.improv import improv_handler

        self._improv_buf.extend(raw)
        rem = improv_handler.process_serial_bytes(
            bytes(self._improv_buf), write_fn or self._write_improv_bytes
        )
        self._improv_buf = bytearray(rem)
        return len(self._improv_buf)

    def open_tui(self, write_fn=None):
        """Enter full-screen windowed ANSI Control Center TUI on USB Serial."""
        from pylotos.tui import AdminTUI

        self._tui = AdminTUI(self.shell, write_fn=write_fn or sys.stdout.write, transport="usb")
        self._tui.open()
        return self._tui

    def feed_tui_bytes(self, data):
        """Feed bytes directly into the active USB AdminTUI (used by poll_once & tests)."""
        if self._tui is None or not self._tui.active:
            return None
        res = self._tui.feed(data)
        if res == "raw_repl":
            self._tui = None
            return "raw_repl"
        if res == "reboot":
            self._tui = None
            return "reboot"
        if res in ("cli", "exit"):
            self._tui = None
            self.print_prompt()
            return None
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
                self.feed_improv_bytes(bytes([code & 0xFF]))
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
            res = self._tui.flush_esc()
            if res in ("cli", "exit"):
                self._tui = None
                self.print_prompt()
        return None
