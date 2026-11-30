"""Unified Control Center & Fleet Administration engine (`pylotos.admin`).

Single source of truth for configuration metadata, IPv4/port validation, masked
system snapshots, and administrative actions shared across:
1. On-device physical Display (`ControlCenterScreen` via `pylotos.ui` v2)
2. Core 0 native C Local Web Admin (`:8080` HTTP / `:8443` HTTPS + Rescue AP)
3. Windowed ANSI Admin TUI (`mc` / `menuconfig` style over USB Serial & `:22` SSHv2)
4. `:8266` REST API & Central Browser Bulk Fleet Manager (`pylotos.org/flash/`)
"""

import gc

import hal
import sys_ota

from pylotos import app_store
from pylotos.config import DEFAULTS, SECRET_KEYS, cfg
from pylotos.git_sync import git_sync
from pylotos.mdns import mdns
from pylotos.ota import constant_time_eq, ota_mgr
from pylotos.post import resolve_i2c_chip_name
from pylotos.wifi import wifi

_NET_KEYS = (
    "wifi_ssid",
    "wifi_pass",
    "wifi2_ssid",
    "wifi2_pass",
    "wifi_auto",
    "ip_mode",
    "ip_addr",
    "ip_mask",
    "ip_gw",
    "ip_dns1",
    "ip_dns2",
    "hostname",
    "ap_setup_enabled",
)

_WEB_KEYS = (
    "web_ui",
    "web_http_port",
    "web_https",
    "web_https_port",
    "web_redirect_https",
    "web_self_signed",
    "acme_enabled",
    "acme_staging",
    "acme_domain",
    "acme_email",
    "acme_challenge",
    "acme_dns_provider",
    "acme_dns_token",
    "acme_dns_zone_id",
    "acme_dns_webhook",
)

_ADMIN_WEB_KEYS = (
    "admin_enabled",
    "admin_http_port",
    "admin_https",
    "admin_https_port",
    "admin_redirect_https",
    "admin_pass",
    "ota_key",
)

_SSH_KEYS = (
    "ssh_enabled",
    "ssh_port",
    "ssh_user",
    "ssh_pubkey",
    "admin_pass",
    "ota_key",
)

CATEGORIES = (
    {
        "id": "network",
        "title": "Network & IP",
        "short": "Network",
        "fields": (
            {"key": "__wifi_scan__", "label": "Scan 2.4 GHz Wi-Fi...", "kind": "action", "action": "wifi_scan"},
            {"key": "__wifi_reconnect__", "label": "Reconnect Wi-Fi Now", "kind": "action", "action": "wifi_reconnect"},
            {"key": "wifi_ssid", "label": "Primary SSID", "kind": "text"},
            {"key": "wifi_pass", "label": "Primary Password", "kind": "password"},
            {"key": "wifi2_ssid", "label": "Backup SSID", "kind": "text"},
            {"key": "wifi2_pass", "label": "Backup Password", "kind": "password"},
            {"key": "wifi_auto", "label": "Auto-Connect Boot", "kind": "bool"},
            {"key": "ip_mode", "label": "IPv4 Mode", "kind": "select", "options": ("dhcp", "static")},
            {"key": "ip_addr", "label": "Static IPv4 Addr", "kind": "text"},
            {"key": "ip_mask", "label": "Subnet Mask", "kind": "text"},
            {"key": "ip_gw", "label": "Gateway IPv4", "kind": "text"},
            {"key": "ip_dns1", "label": "Primary DNS", "kind": "text"},
            {"key": "ip_dns2", "label": "Secondary DNS", "kind": "text"},
            {"key": "hostname", "label": "Hostname (.local)", "kind": "text"},
            {"key": "tz", "label": "Timezone (POSIX)", "kind": "text"},
            {"key": "ntp_server", "label": "NTP Server", "kind": "text"},
            {"key": "__ntp_sync__", "label": "Sync NTP Clock Now", "kind": "action", "action": "ntp_sync"},
            {"key": "ap_setup_enabled", "label": "1st-Boot Rescue AP", "kind": "bool"},
        ),
    },
    {
        "id": "services",
        "title": "Ports, SSL & SSH",
        "short": "Services",
        "fields": (
            {"key": "admin_enabled", "label": "Web Admin (:8080)", "kind": "bool"},
            {"key": "admin_http_port", "label": "Admin HTTP Port", "kind": "int", "min": 1, "max": 65535},
            {"key": "admin_https", "label": "Admin HTTPS (:8443)", "kind": "bool"},
            {"key": "admin_https_port", "label": "Admin HTTPS Port", "kind": "int", "min": 1, "max": 65535},
            {"key": "admin_redirect_https", "label": "Admin Force HTTPS", "kind": "bool"},
            {"key": "web_ui", "label": "App Web UI (:80)", "kind": "bool"},
            {"key": "web_http_port", "label": "App HTTP Port", "kind": "int", "min": 1, "max": 65535},
            {"key": "web_https", "label": "App HTTPS (:443)", "kind": "bool"},
            {"key": "web_https_port", "label": "App HTTPS Port", "kind": "int", "min": 1, "max": 65535},
            {"key": "web_redirect_https", "label": "App Force HTTPS", "kind": "bool"},
            {"key": "lan_ota", "label": "LAN REST API (:8266)", "kind": "bool"},
            {"key": "ssh_enabled", "label": "Native C SSHv2 (:22)", "kind": "bool"},
            {"key": "ssh_port", "label": "SSH Port", "kind": "int", "min": 1, "max": 65535},
            {"key": "ssh_user", "label": "SSH Username", "kind": "text"},
            {"key": "acme_enabled", "label": "Let's Encrypt ACME", "kind": "bool"},
            {"key": "acme_staging", "label": "ACME Staging CA", "kind": "bool"},
            {"key": "acme_domain", "label": "ACME Domain", "kind": "text"},
            {"key": "acme_email", "label": "ACME Email", "kind": "text"},
            {"key": "acme_challenge", "label": "ACME Challenge", "kind": "select", "options": ("dns-01", "http-01")},
            {
                "key": "acme_dns_provider",
                "label": "DNS-01 Provider",
                "kind": "select",
                "options": ("duckdns", "cloudflare", "webhook"),
            },
            {"key": "acme_dns_token", "label": "DNS API Token", "kind": "password"},
            {"key": "acme_dns_zone_id", "label": "DNS Zone ID", "kind": "text"},
            {"key": "acme_dns_webhook", "label": "DNS Webhook URL", "kind": "text"},
            {"key": "__acme_renew__", "label": "Renew SSL Now", "kind": "action", "action": "acme_renew"},
            {"key": "__self_signed__", "label": "Gen Self-Signed Cert", "kind": "action", "action": "self_signed"},
        ),
    },
    {
        "id": "security",
        "title": "Security & Auth",
        "short": "Security",
        "fields": (
            {"key": "admin_pass", "label": "Admin Password/PIN", "kind": "password"},
            {"key": "ui_pin_lock", "label": "Display PIN Lock", "kind": "bool"},
            {"key": "ssh_pubkey", "label": "SSH Public Key", "kind": "text"},
            {"key": "__revoke_sessions__", "label": "Revoke Active Sessions", "kind": "action", "action": "revoke_sessions"},
        ),
    },
    {
        "id": "firmware",
        "title": "Firmware & OTA",
        "short": "Firmware",
        "fields": (
            {"key": "ota_channel", "label": "OTA Channel", "kind": "select", "options": ("stable", "beta", "dev")},
            {"key": "ota_repo", "label": "OTA GitHub Repo", "kind": "text"},
            {"key": "boot_mode", "label": "Startup Mode", "kind": "select", "options": ("launcher", "app", "repl")},
            {"key": "boot_app", "label": "Autostart App", "kind": "text"},
            {"key": "post_mode", "label": "Boot Self-Test", "kind": "select", "options": ("quick", "full")},
            {"key": "__ota_check__", "label": "Check GitHub Release", "kind": "action", "action": "ota_check"},
            {"key": "__ota_update__", "label": "Update from GitHub", "kind": "action", "action": "ota_update"},
            {"key": "__ota_rollback__", "label": "Rollback OTA Slot", "kind": "action", "action": "ota_rollback", "confirm": True},
        ),
    },
    {
        "id": "hardware",
        "title": "Display & Power",
        "short": "Hardware",
        "fields": (
            {"key": "brightness", "label": "Backlight (%)", "kind": "int", "min": 5, "max": 100, "step": 10},
            {"key": "sleep_sec", "label": "Sleep Timeout (s)", "kind": "int", "min": 0, "max": 3600, "step": 30},
            {"key": "sound", "label": "System Audio", "kind": "bool"},
            {"key": "charge_ma", "label": "PMIC Charge (mA)", "kind": "int", "min": 0, "max": 1000, "step": 100},
            {"key": "__beep__", "label": "Test Audio Beep", "kind": "action", "action": "beep"},
            {"key": "__vibrate__", "label": "Test Haptic Motor", "kind": "action", "action": "vibrate"},
            {"key": "__locate__", "label": "Locate Device", "kind": "action", "action": "locate"},
        ),
    },
    {
        "id": "apps",
        "title": "Apps & Storage",
        "short": "Apps/Git",
        "fields": (
            {"key": "git_sync_enabled", "label": "Git Auto-Pull", "kind": "bool"},
            {"key": "git_sync_repo", "label": "Git Repo (o/r)", "kind": "text"},
            {"key": "git_sync_ref", "label": "Git Branch/Ref", "kind": "text"},
            {"key": "git_sync_subpath", "label": "Git Subpath", "kind": "text"},
            {"key": "git_sync_app", "label": "Target /apps Name", "kind": "text"},
            {"key": "gh_token", "label": "GitHub Token (PAT)", "kind": "password"},
            {"key": "git_sync_interval_s", "label": "Poll Interval (s)", "kind": "int", "min": 30, "max": 86400, "step": 30},
            {"key": "git_sync_on_boot", "label": "Git Sync On Boot", "kind": "bool"},
            {"key": "git_sync_auto_run", "label": "Auto-Run Synced App", "kind": "bool"},
            {"key": "__git_sync__", "label": "Sync Git Repo Now", "kind": "action", "action": "git_sync"},
            {"key": "__sd_mount__", "label": "Mount microSD (/sd)", "kind": "action", "action": "sd_mount"},
            {"key": "__sd_umount__", "label": "Unmount microSD (/sd)", "kind": "action", "action": "sd_umount"},
        ),
    },
    {
        "id": "system",
        "title": "System & Tools",
        "short": "System",
        "fields": (
            {"key": "__i2c_scan__", "label": "Scan I2C Bus 0", "kind": "action", "action": "i2c_scan"},
            {"key": "__i2c_recover__", "label": "Recover I2C Bus 0", "kind": "action", "action": "i2c_recover"},
            {"key": "__imu_read__", "label": "Read 6-Axis IMU", "kind": "action", "action": "imu_read"},
            {"key": "__locate__", "label": "Identify / Locate", "kind": "action", "action": "locate"},
            {"key": "__reboot__", "label": "Reboot Device", "kind": "action", "action": "reboot", "confirm": True},
            {"key": "__power_off__", "label": "Power Off Device", "kind": "action", "action": "power_off", "confirm": True},
            {"key": "__factory_reset__", "label": "Factory Reset NVS", "kind": "action", "action": "factory_reset", "confirm": True},
        ),
    },
)


def validate_ipv4(addr):
    """Return True if `addr` is a strict dotted-quad IPv4 address (`0..255` per octet)."""
    if not isinstance(addr, str):
        return False
    s = addr.strip()
    parts = s.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p or len(p) > 3:
            return False
        for ch in p:
            if ch < "0" or ch > "9":
                return False
        if len(p) > 1 and p[0] == "0":
            return False
        val = int(p)
        if val < 0 or val > 255:
            return False
    return True


def validate_port(port):
    """Return True if `port` is a valid TCP port in `1..65535`."""
    try:
        p = int(port)
    except Exception:
        return False
    return 1 <= p <= 65535


def _parse_bool(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


class AdminController:
    """Unified controller executing validated config patches & actions for all 4 surfaces."""

    def __init__(self, shell=None):
        self.shell = shell

    def verify_admin_pass(self, candidate):
        """Constant-time verification against unified `admin_pass` / `ota_key`."""
        secret = cfg.effective_admin_pass()
        if not secret:
            return True
        return constant_time_eq(str(candidate or ""), secret)

    def _web_svc(self):
        return getattr(self.shell, "web_svc", None) if self.shell is not None else None

    def _apps_screen(self):
        if self.shell is not None and hasattr(self.shell, "_screens"):
            return self.shell._screens.get("apps")
        return None

    def get_full_snapshot(self, include_logs=False):
        """Return complete masked device status + configuration snapshot."""
        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        dinfo = hal.display_info() if hasattr(hal, "display_info") else {}
        iinfo = hal.input_info() if hasattr(hal, "input_info") else {}
        mem = hal.mem_info() if hasattr(hal, "mem_info") else {}
        pwr = hal.power_status() if hasattr(hal, "power_status") else {}
        wf = wifi.status()
        ota_info = ota_mgr.info()
        wsvc = self._web_svc()
        web_st = wsvc.status() if wsvc is not None else {"enabled": bool(cfg.get("web_ui", True))}

        apps_scr = self._apps_screen()
        active_app = getattr(apps_scr, "active_app", None)
        apps_inv = app_store.list_apps(
            active_app=active_app,
            boot_app=cfg.get("boot_app", ""),
            boot_mode=cfg.get("boot_mode", "launcher"),
        )
        gc_free = getattr(gc, "mem_free", lambda: 0)()
        gc_alloc = getattr(gc, "mem_alloc", lambda: 0)()

        mac_str = ""
        try:
            w = getattr(wifi, "_wlan", None)
            if w is not None and hasattr(w, "config"):
                mb = w.config("mac")
                if mb and len(mb) >= 6:
                    mac_str = ":".join("{:02X}".format(b) for b in mb[:6])
        except Exception:
            pass

        snap = {
            "schema_ver": 1,
            "board": binfo,
            "mac": mac_str,
            "display": dinfo,
            "input": iinfo,
            "memory": {
                "heap_free_kb": int(mem.get("heap_free_bytes", 0)) // 1024,
                "heap_min_kb": int(mem.get("heap_min_free_bytes", 0)) // 1024,
                "dma_free_kb": int(mem.get("dma_free_bytes", 0)) // 1024,
                "psram_kb": int(mem.get("psram_bytes", 0)) // 1024,
                "oom_count": int(mem.get("oom_count", 0)),
                "gc_free_kb": int(gc_free) // 1024,
                "gc_alloc_kb": int(gc_alloc) // 1024,
            },
            "power": pwr,
            "wifi": wf,
            "mdns": mdns.status(),
            "ota": ota_info.get("ota", {}),
            "version": ota_info.get("version", binfo.get("kernel_version", "")),
            "web": web_st,
            "apps": apps_inv,
            "git_sync": git_sync.status(),
            "config": cfg.public_dict(),
            "secrets": {
                "has_admin_pass": bool(cfg.effective_admin_pass()),
                "has_wifi_pass": bool(cfg.get("wifi_pass", "")),
                "has_wifi2_pass": bool(cfg.get("wifi2_pass", "")),
                "has_gh_token": bool(cfg.get("gh_token", "")),
                "has_dns_token": bool(cfg.get("acme_dns_token", "")),
                "has_ssh_pubkey": bool(cfg.get("ssh_pubkey", "")),
            },
            "auth_mode": "key" if cfg.effective_admin_pass() else "confirm",
        }
        if include_logs:
            snap["logs"] = app_store.log_buf.read_since(0).get("lines", [])
        return snap

    def _validate_and_clean_patch(self, patch):
        if not isinstance(patch, dict):
            raise ValueError("Configuration patch must be a JSON object")

        clean = {}
        # Explicit clear flags for write-only secret fields
        clear_map = {
            "clear_admin_pass": "admin_pass",
            "clear_ota_key": "ota_key",
            "clear_wifi_pass": "wifi_pass",
            "clear_wifi2_pass": "wifi2_pass",
            "clear_dns_token": "acme_dns_token",
            "clear_gh_token": "gh_token",
        }
        for flag, target in clear_map.items():
            if patch.get(flag):
                clean[target] = ""

        for k, v in patch.items():
            if k in clear_map or k == "ver":
                continue
            if k not in DEFAULTS:
                continue
            if v is None:
                continue
            # Ignore echoed masked placeholder so untouched secrets remain intact
            if k in SECRET_KEYS and str(v) == "********":
                continue
            tmpl = DEFAULTS[k]
            if isinstance(tmpl, bool):
                clean[k] = _parse_bool(v)
            elif isinstance(tmpl, int):
                parsed_int = None
                try:
                    parsed_int = int(v)
                except Exception:
                    parsed_int = None
                if parsed_int is None:
                    raise ValueError("Invalid integer for '{}'".format(k))
                clean[k] = parsed_int
            else:
                clean[k] = str(v)

        # Build effective post-patch preview for cross-field validation
        eff = cfg.raw_dict()
        eff.update(clean)
        if "admin_pass" in clean:
            eff["ota_key"] = clean["admin_pass"]
        elif "ota_key" in clean:
            eff["admin_pass"] = clean["ota_key"]

        # Enum checks
        ip_mode = str(eff.get("ip_mode", "dhcp")).strip().lower()
        if ip_mode not in ("dhcp", "static"):
            raise ValueError("ip_mode must be 'dhcp' or 'static'")
        if "ip_mode" in clean:
            clean["ip_mode"] = ip_mode

        for ip_key in ("ip_addr", "ip_mask", "ip_gw", "ip_dns1", "ip_dns2"):
            val = str(eff.get(ip_key, "") or "").strip()
            if ip_key in clean:
                clean[ip_key] = val
            if val and not validate_ipv4(val):
                raise ValueError("Invalid IPv4 address for '{}': {}".format(ip_key, val))

        if ip_mode == "static":
            for req_key in ("ip_addr", "ip_mask", "ip_gw"):
                if not validate_ipv4(str(eff.get(req_key, "") or "").strip()):
                    raise ValueError("Static IPv4 mode requires valid '{}'".format(req_key))

        if "boot_mode" in clean and clean["boot_mode"] not in ("launcher", "app", "repl"):
            raise ValueError("boot_mode must be launcher, app, or repl")
        if "post_mode" in clean and clean["post_mode"] not in ("quick", "full"):
            raise ValueError("post_mode must be quick or full")
        if "ota_channel" in clean and clean["ota_channel"] not in ("stable", "beta", "dev"):
            raise ValueError("ota_channel must be stable, beta, or dev")
        if "acme_challenge" in clean:
            ch = clean["acme_challenge"].strip().lower()
            if ch not in ("dns-01", "http-01"):
                raise ValueError("acme_challenge must be dns-01 or http-01")
            clean["acme_challenge"] = ch
        if "acme_dns_provider" in clean:
            pr = clean["acme_dns_provider"].strip().lower()
            if pr not in ("", "duckdns", "cloudflare", "webhook"):
                raise ValueError("acme_dns_provider must be duckdns, cloudflare, or webhook")
            clean["acme_dns_provider"] = pr

        if "brightness" in clean:
            clean["brightness"] = max(5, min(100, int(clean["brightness"])))
        if "sleep_sec" in clean:
            clean["sleep_sec"] = max(0, min(86400, int(clean["sleep_sec"])))
        if "charge_ma" in clean:
            clean["charge_ma"] = max(0, min(2000, int(clean["charge_ma"])))
        if "git_sync_interval_s" in clean:
            clean["git_sync_interval_s"] = max(30, min(86400, int(clean["git_sync_interval_s"])))

        # Validate TCP ports and check active collisions
        port_keys = ("web_http_port", "web_https_port", "admin_http_port", "admin_https_port", "ssh_port")
        for pk in port_keys:
            if pk in clean and not validate_port(clean[pk]):
                raise ValueError("Port '{}' must be between 1 and 65535".format(pk))

        active_ports = {}
        checks = (
            ("web_ui", "web_http_port"),
            ("web_https", "web_https_port"),
            ("admin_enabled", "admin_http_port"),
            ("admin_https", "admin_https_port"),
            ("ssh_enabled", "ssh_port"),
        )
        for en_key, p_key in checks:
            if eff.get(en_key):
                p = int(eff.get(p_key, DEFAULTS[p_key]))
                if p in active_ports:
                    raise ValueError(
                        "TCP port {} conflict between '{}' and '{}'".format(p, active_ports[p], p_key)
                    )
                if p == 8266 and eff.get("lan_ota", True):
                    raise ValueError("TCP port 8266 is reserved for the REST/OTA API")
                active_ports[p] = p_key

        return clean

    def apply_patch(self, patch):
        """Validate, save to NVS, and live-apply a partial configuration dictionary."""
        clean = self._validate_and_clean_patch(patch)
        if not clean:
            return {"ok": True, "updated": [], "snapshot": self.get_full_snapshot()}

        cfg.update(clean, save=True)
        changed = set(clean.keys())

        if changed.intersection(_NET_KEYS):
            if wifi.has_saved_ssid():
                wifi.stop_rescue_ap()
                wifi.start_auto_connect()
            else:
                wifi.disconnect()
                wifi.start_rescue_ap_if_unconfigured()

        if "ntp_server" in changed and wifi.is_connected():
            wifi.sync_ntp(force=True)

        wsvc = self._web_svc()
        if wsvc is not None:
            if changed.intersection(_WEB_KEYS):
                if cfg.get("web_ui", True):
                    wsvc.start()
                else:
                    wsvc.stop()
            if changed.intersection(_ADMIN_WEB_KEYS):
                if hasattr(wsvc, "sync_admin"):
                    wsvc.sync_admin()
            if changed.intersection(_SSH_KEYS):
                if hasattr(wsvc, "sync_ssh"):
                    wsvc.sync_ssh()

        if (
            changed.intersection(_NET_KEYS)
            or changed.intersection(_WEB_KEYS)
            or changed.intersection(_ADMIN_WEB_KEYS)
            or changed.intersection(_SSH_KEYS)
            or "lan_ota" in changed
        ):
            try:
                mdns.sync(force=True)
            except Exception:
                pass

        if self.shell is not None:
            self.shell.mark_dirty()

        return {
            "ok": True,
            "updated": sorted(list(changed)),
            "snapshot": self.get_full_snapshot(),
        }

    def run_action(self, name, args=None):
        """Execute a named administrative action across all control surfaces."""
        act = str(name or "").strip().lower()
        params = args if isinstance(args, dict) else {}
        wsvc = self._web_svc()

        if act == "wifi_scan":
            return {"ok": True, "networks": wifi.scan()}

        if act == "wifi_reconnect":
            started = wifi.start_auto_connect()
            return {"ok": bool(started), "wifi": wifi.status()}

        if act == "ntp_sync":
            from pylotos import rtc

            ok = wifi.sync_ntp(force=True)
            st = rtc.status()
            return {
                "ok": bool(ok),
                "ntp_server": cfg.get("ntp_server", "pool.ntp.org"),
                "clock": st,
                "message": "Synced: " + st["local"] if ok else "NTP sync failed",
            }

        if act == "imu_read":
            from pylotos import sensors

            dev = sensors.imu(0)
            if dev is None:
                return {"ok": False, "error": "No onboard IMU detected on I2C0"}
            sample = dev.read()
            ax, ay, az = sample["accel"]
            return {
                "ok": True,
                "imu": sample,
                "message": "{} X={:+.2f}g Y={:+.2f}g Z={:+.2f}g".format(
                    sample["chip"], ax, ay, az
                ),
            }

        if act == "locate":
            if self.shell is not None and hasattr(self.shell, "show_identify"):
                self.shell.show_identify(3500)
            if hasattr(hal, "beep"):
                try:
                    hal.beep(1046, 160, 80)
                    hal.beep(1318, 160, 80)
                    hal.beep(1568, 240, 80)
                except Exception:
                    pass
            return {"ok": True, "message": "Locate signal triggered"}

        if act == "beep":
            hz = int(params.get("freq", 880) or 880)
            if hasattr(hal, "beep"):
                hal.beep(hz, 60, 50)
            return {"ok": True, "message": "Beep {} Hz".format(hz)}

        if act == "vibrate":
            if hasattr(hal, "vibrate"):
                hal.vibrate(int(params.get("ms", 120) or 120))
                return {"ok": True, "message": "Haptic pulse sent"}
            return {"ok": False, "error": "No haptic motor on this board"}

        if act == "i2c_scan":
            port = int(params.get("port", 0) or 0)
            addrs = hal.i2c_scan(port) if hasattr(hal, "i2c_scan") else []
            board_id = hal.board_info().get("board_id", "") if hasattr(hal, "board_info") else ""
            pmic = hal.power_status().get("pmic", "") if hasattr(hal, "power_status") else ""
            devs = [
                {
                    "addr": "0x{:02X}".format(a),
                    "dec": int(a),
                    "name": resolve_i2c_chip_name(a, board_id, pmic),
                }
                for a in addrs
            ]
            return {"ok": True, "port": port, "devices": devs}

        if act == "i2c_recover":
            port = int(params.get("port", 0) or 0)
            ok = bool(hal.i2c_recover(port)) if hasattr(hal, "i2c_recover") else False
            return {"ok": ok, "port": port, "message": "I2C{} recovery {}".format(port, "OK" if ok else "failed")}

        if act == "acme_renew":
            ok = wsvc.renew_now() if wsvc is not None else False
            return {"ok": bool(ok), "message": "ACME renewal triggered" if ok else "ACME inactive"}

        if act == "self_signed":
            cn = str(params.get("domain", "") or "").strip() or None
            ok = wsvc.generate_self_signed(cn) if wsvc is not None else False
            return {"ok": bool(ok), "message": "Generated ECDSA P-256 cert" if ok else "TLS unavailable"}

        if act == "install_cert":
            cert_pem = str(params.get("cert_pem", "") or "")
            key_pem = str(params.get("key_pem", "") or "")
            if not cert_pem or not key_pem:
                raise ValueError("Both cert_pem and key_pem are required")
            ok = wsvc.install_cert(cert_pem, key_pem) if (wsvc is not None and hasattr(wsvc, "install_cert")) else False
            return {"ok": bool(ok), "message": "Installed TLS PEM certificate" if ok else "Invalid PEM or TLS unavailable"}

        if act == "revoke_sessions":
            if self.shell is not None and hasattr(self.shell, "lan_ota"):
                self.shell.lan_ota._dev_sessions.clear()
                self.shell.lan_ota._nonces.clear()
            return {"ok": True, "message": "All remote sessions revoked"}

        if act == "ota_check":
            rel = ota_mgr.check_github_update()
            return {"ok": True, "release": rel}

        if act == "ota_update":
            cv = self.shell.cv if self.shell is not None else None
            url = str(params.get("url", "") or "").strip()
            if url:
                sha = ota_mgr.pull_url(url, sha256=params.get("sha256"), cv=cv)
                return {"ok": True, "updated": True, "sha256": sha, "action": "reboot", "rebooting": True}
            out = ota_mgr.update_from_github(force=bool(params.get("force", False)), cv=cv)
            return {
                "ok": True,
                "updated": bool(out.get("updated")),
                "sha256": out.get("sha256", ""),
                "release": out.get("release"),
                "action": "reboot" if out.get("updated") else None,
                "rebooting": bool(out.get("updated")),
            }

        if act == "ota_rollback":
            sys_ota.rollback()
            return {"ok": True, "action": "reboot", "rebooting": True, "message": "Rolling back OTA slot"}

        if act == "git_sync":
            res = git_sync.sync_now(force=bool(params.get("force", True)), shell=self.shell)
            return {"ok": True, "git_sync": res}

        if act == "sd_mount":
            from pylotos import storage

            try:
                st = storage.mount_sd()
                apps_scr = self.shell._screens.get("apps") if self.shell is not None else None
                if apps_scr is not None:
                    apps_scr.refresh()
                return {
                    "ok": True,
                    "sd": st,
                    "message": "Mounted /sd ({} MB, {} KB free)".format(st["size_mb"], st["free_kb"]),
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        if act == "sd_umount":
            from pylotos import storage

            storage.umount_sd()
            apps_scr = self.shell._screens.get("apps") if self.shell is not None else None
            if apps_scr is not None:
                apps_scr.refresh()
            return {"ok": True, "sd": storage.status(), "message": "Unmounted /sd"}

        if act == "export_config":
            return {"ok": True, "config": cfg.public_dict()}

        if act == "import_config":
            data = params.get("config", params)
            return self.apply_patch(data)

        if act == "factory_reset":
            cfg.reset()
            wifi.disconnect()
            wifi.start_rescue_ap_if_unconfigured()
            if wsvc is not None:
                if hasattr(wsvc, "sync_admin"):
                    wsvc.sync_admin()
                if hasattr(wsvc, "sync_ssh"):
                    wsvc.sync_ssh()
            if self.shell is not None:
                self.shell.mark_dirty()
            return {"ok": True, "message": "Factory defaults restored"}

        if act == "reboot":
            return {"ok": True, "action": "reboot", "rebooting": True, "message": "Rebooting..."}

        if act == "power_off":
            if hasattr(hal, "power_off"):
                hal.power_off()
                return {"ok": True, "message": "Powering off..."}
            return {"ok": False, "error": "Hardware power-off not supported on this board"}

        raise ValueError("Unknown admin action: " + act)
