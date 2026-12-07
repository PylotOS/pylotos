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
from pylotos._compat import binascii, mem_free, parse_bool
from pylotos.config import DEFAULTS, SECRET_KEYS, cfg
from pylotos.ota import constant_time_eq, ota_mgr
from pylotos.post import resolve_i2c_chip_name
from pylotos.wifi import wifi

try:
    from pylotos.git_sync import git_sync
except ImportError:
    git_sync = None

try:
    from pylotos.mdns import mdns
except ImportError:
    mdns = None

_NET_KEYS = tuple(
    "wifi_ssid wifi_pass wifi2_ssid wifi2_pass wifi_auto ip_mode ip_addr ip_mask"
    " ip_gw ip_dns1 ip_dns2 hostname ap_setup_enabled".split()
)
_WEB_KEYS = tuple(
    "web_ui web_http_port web_https web_https_port web_redirect_https web_self_signed"
    " acme_enabled acme_staging acme_domain acme_email acme_challenge acme_dns_provider"
    " acme_dns_token acme_dns_zone_id acme_dns_webhook".split()
)
_ADMIN_WEB_KEYS = tuple(
    "admin_enabled admin_http_port admin_https admin_https_port admin_redirect_https"
    " admin_pass ota_key".split()
)
_SSH_KEYS = tuple("ssh_enabled ssh_port ssh_user ssh_pubkey admin_pass ota_key".split())

_KIND_MAP = {"t": "text", "p": "password", "b": "bool", "a": "action", "s": "select", "i": "int"}

_CAT_SPEC = (
    ">network|Network & IP|Network\n"
    "|Scan 2.4 GHz Wi-Fi...|a|wifi_scan\n"
    "|Reconnect Wi-Fi Now|a|wifi_reconnect\n"
    "wifi_ssid|Primary SSID|t\n"
    "wifi_pass|Primary Password|p\n"
    "wifi2_ssid|Backup SSID|t\n"
    "wifi2_pass|Backup Password|p\n"
    "wifi_auto|Auto-Connect Boot|b\n"
    "ip_mode|IPv4 Mode|s|dhcp,static\n"
    "ip_addr|Static IPv4 Addr|t\n"
    "ip_mask|Subnet Mask|t\n"
    "ip_gw|Gateway IPv4|t\n"
    "ip_dns1|Primary DNS|t\n"
    "ip_dns2|Secondary DNS|t\n"
    "hostname|Hostname (.local)|t\n"
    "tz|Timezone (POSIX)|t\n"
    "ntp_server|NTP Server|t\n"
    "|Sync NTP Clock Now|a|ntp_sync\n"
    "ap_setup_enabled|1st-Boot Rescue AP|b\n"
    ">services|Ports, SSL & SSH|Services\n"
    "admin_enabled|Web Admin (:8080)|b\n"
    "admin_http_port|Admin HTTP Port|i\n"
    "admin_https|Admin HTTPS (:8443)|b\n"
    "admin_https_port|Admin HTTPS Port|i\n"
    "admin_redirect_https|Admin Force HTTPS|b\n"
    "web_ui|App Web UI (:80)|b\n"
    "web_http_port|App HTTP Port|i\n"
    "web_https|App HTTPS (:443)|b\n"
    "web_https_port|App HTTPS Port|i\n"
    "web_redirect_https|App Force HTTPS|b\n"
    "lan_ota|LAN REST API (:8266)|b\n"
    "ssh_enabled|Native C SSHv2 (:22)|b\n"
    "ssh_port|SSH Port|i\n"
    "ssh_user|SSH Username|t\n"
    "telnet_enabled|Telnet (:23, Unencrypted)|b\n"
    "telnet_port|Telnet Port|i\n"
    "acme_enabled|Let's Encrypt ACME|b\n"
    "acme_staging|ACME Staging CA|b\n"
    "acme_domain|ACME Domain|t\n"
    "acme_email|ACME Email|t\n"
    "acme_challenge|ACME Challenge|s|dns-01,http-01\n"
    "acme_dns_provider|DNS-01 Provider|s|duckdns,cloudflare,webhook\n"
    "acme_dns_token|DNS API Token|p\n"
    "acme_dns_zone_id|DNS Zone ID|t\n"
    "acme_dns_webhook|DNS Webhook URL|t\n"
    "|Renew SSL Now|a|acme_renew\n"
    "|Gen Self-Signed Cert|a|self_signed\n"
    ">security|Security & Auth|Security\n"
    "admin_pass|Admin Password/PIN|p\n"
    "ui_pin_lock|Display PIN Lock|b\n"
    "ssh_pubkey|SSH Public Key|t\n"
    "|Revoke Active Sessions|a|revoke_sessions\n"
    ">firmware|Firmware & OTA|Firmware\n"
    "ota_channel|OTA Channel|s|stable,beta,devel,custom\n"
    "ota_branch|OTA Custom Branch|t\n"
    "ota_repo|OTA GitHub Repo|t\n"
    "boot_mode|Startup Mode|s|launcher,app,repl\n"
    "boot_app|Autostart App|t\n"
    "post_mode|Boot Self-Test|s|quick,full\n"
    "|Check GitHub Release|a|ota_check\n"
    "|Update from GitHub|a|ota_update\n"
    "|Rollback OTA Slot|a|ota_rollback!\n"
    ">hardware|Display & Power|Hardware\n"
    "brightness|Backlight (%)|i|5,100,10\n"
    "sleep_sec|Sleep Timeout (s)|i|0,3600,30\n"
    "sound|System Audio|b\n"
    "charge_ma|PMIC Charge (mA)|i|0,1000,100\n"
    "|Test Audio Beep|a|beep\n"
    "|Test Haptic Motor|a|vibrate\n"
    "|Locate Device|a|locate\n"
    ">apps|Apps & Storage|Apps/Git\n"
    "git_sync_enabled|Git Auto-Pull|b\n"
    "git_sync_repo|Git Repo (o/r)|t\n"
    "git_sync_ref|Git Branch/Ref|t\n"
    "git_sync_subpath|Git Subpath|t\n"
    "git_sync_app|Target /apps Name|t\n"
    "gh_token|GitHub Token (PAT)|p\n"
    "git_sync_interval_s|Poll Interval (s)|i|30,86400,30\n"
    "git_sync_on_boot|Git Sync On Boot|b\n"
    "git_sync_auto_run|Auto-Run Synced App|b\n"
    "|Sync Git Repo Now|a|git_sync\n"
    "|Mount microSD (/sd)|a|sd_mount\n"
    "|Unmount microSD (/sd)|a|sd_umount\n"
    ">system|System & Tools|System\n"
    "|Scan I2C Bus 0|a|i2c_scan\n"
    "|Recover I2C Bus 0|a|i2c_recover\n"
    "|Read 6-Axis IMU|a|imu_read\n"
    "|Identify / Locate|a|locate\n"
    "|Reboot Device|a|reboot!\n"
    "|Power Off Device|a|power_off!\n"
    "|Factory Reset NVS|a|factory_reset!"
)


def _build_categories():
    cats = []
    cur = None
    fields = []
    for ln in _CAT_SPEC.split("\n"):
        if ln[0] == ">":
            if cur is not None:
                cur["fields"] = tuple(fields)
                cats.append(cur)
            cid, title, short = ln[1:].split("|")
            cur = {"id": cid, "title": title, "short": short}
            fields = []
        else:
            p = ln.split("|")
            k, lbl, kd = p[0], p[1], p[2]
            ex = p[3] if len(p) > 3 else ""
            f = {"key": k, "label": lbl, "kind": _KIND_MAP[kd]}
            if kd == "a":
                cfm = ex.endswith("!")
                act = ex[:-1] if cfm else ex
                f["key"] = k or ("__" + act + "__")
                f["action"] = act
                if cfm:
                    f["confirm"] = True
            elif kd == "s":
                f["options"] = tuple(ex.split(","))
            elif kd == "i":
                nums = ex.split(",") if ex else ("1", "65535")
                f["min"] = int(nums[0])
                f["max"] = int(nums[1])
                if len(nums) > 2:
                    f["step"] = int(nums[2])
            fields.append(f)
    if cur is not None:
        cur["fields"] = tuple(fields)
        cats.append(cur)
    return tuple(cats)


CATEGORIES = _build_categories()

_CLEAR_MAP = {
    "clear_admin_pass": "admin_pass",
    "clear_ota_key": "ota_key",
    "clear_wifi_pass": "wifi_pass",
    "clear_wifi2_pass": "wifi2_pass",
    "clear_dns_token": "acme_dns_token",
    "clear_gh_token": "gh_token",
}

_CLAMP_RANGES = (
    ("brightness", 5, 100),
    ("sleep_sec", 0, 86400),
    ("charge_ma", 0, 2000),
    ("git_sync_interval_s", 30, 86400),
)

_PORT_CHECKS = (
    ("web_ui", "web_http_port"),
    ("web_https", "web_https_port"),
    ("admin_enabled", "admin_http_port"),
    ("admin_https", "admin_https_port"),
    ("ssh_enabled", "ssh_port"),
    ("telnet_enabled", "telnet_port"),
)


def _hget(name):
    fn = getattr(hal, name, None)
    return fn() if fn else {}


def validate_ipv4(addr):
    """Return True if `addr` is a strict dotted-quad IPv4 address (`0..255` per octet)."""
    if not isinstance(addr, str):
        return False
    parts = addr.strip().split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p or len(p) > 3 or (len(p) > 1 and p[0] == "0"):
            return False
        for ch in p:
            if ch < "0" or ch > "9":
                return False
        if int(p) > 255:
            return False
    return True


def validate_port(port):
    """Return True if `port` is a valid TCP port in `1..65535`."""
    try:
        return 1 <= int(port) <= 65535
    except Exception:
        return False


class AdminController:
    """Unified controller executing validated config patches & actions for all 4 surfaces."""

    def __init__(self, shell=None):
        self.shell = shell

    def verify_admin_pass(self, candidate):
        """Constant-time verification against unified `admin_pass` / `ota_key`."""
        secret = cfg.effective_admin_pass()
        return True if not secret else constant_time_eq(str(candidate or ""), secret)

    def _web_svc(self):
        return getattr(self.shell, "web_svc", None) if self.shell is not None else None

    def _apps_screen(self):
        return self.shell._screens.get("apps") if (self.shell is not None and hasattr(self.shell, "_screens")) else None

    def get_full_snapshot(self, include_logs=False):
        """Return complete masked device status + configuration snapshot."""
        binfo = _hget("board_info")
        mem = _hget("mem_info")
        ota_info = ota_mgr.info()
        wsvc = self._web_svc()
        apps_scr = self._apps_screen()
        apps_inv = app_store.list_apps(
            active_app=getattr(apps_scr, "active_app", None),
            boot_app=cfg.get("boot_app", ""),
            boot_mode=cfg.get("boot_mode", "launcher"),
        )
        alloc_fn = getattr(gc, "mem_alloc", None)
        gc_alloc = int(alloc_fn()) if callable(alloc_fn) else 0

        mac_str = ""
        try:
            w = getattr(wifi, "_wlan", None)
            if w is not None and hasattr(w, "config"):
                mb = w.config("mac")
                if mb and len(mb) >= 6:
                    hx = binascii.hexlify(bytes(mb[:6])).decode("utf-8").upper()
                    mac_str = ":".join((hx[0:2], hx[2:4], hx[4:6], hx[6:8], hx[8:10], hx[10:12]))
        except Exception:
            pass

        has_pw = bool(cfg.effective_admin_pass())
        snap = {
            "schema_ver": 1,
            "board": binfo,
            "mac": mac_str,
            "display": _hget("display_info"),
            "input": _hget("input_info"),
            "memory": {
                "heap_free_kb": int(mem.get("heap_free_bytes", 0)) // 1024,
                "heap_min_kb": int(mem.get("heap_min_free_bytes", 0)) // 1024,
                "dma_free_kb": int(mem.get("dma_free_bytes", 0)) // 1024,
                "psram_kb": int(mem.get("psram_bytes", 0)) // 1024,
                "oom_count": int(mem.get("oom_count", 0)),
                "gc_free_kb": mem_free() // 1024,
                "gc_alloc_kb": gc_alloc // 1024,
            },
            "power": _hget("power_status"),
            "wifi": wifi.status(),
            "mdns": mdns.status(),
            "ota": ota_info.get("ota", {}),
            "version": ota_info.get("version", binfo.get("kernel_version", "")),
            "web": wsvc.status() if wsvc is not None else {"enabled": bool(cfg.get("web_ui", True))},
            "apps": apps_inv,
            "git_sync": git_sync.status(),
            "config": cfg.public_dict(),
            "secrets": {
                "has_admin_pass": has_pw,
                "has_wifi_pass": bool(cfg.get("wifi_pass", "")),
                "has_wifi2_pass": bool(cfg.get("wifi2_pass", "")),
                "has_gh_token": bool(cfg.get("gh_token", "")),
                "has_dns_token": bool(cfg.get("acme_dns_token", "")),
                "has_ssh_pubkey": bool(cfg.get("ssh_pubkey", "")),
            },
            "auth_mode": "key" if has_pw else "confirm",
        }
        if include_logs:
            snap["logs"] = app_store.log_buf.read_since(0).get("lines", [])
        return snap

    def _validate_and_clean_patch(self, patch):
        if not isinstance(patch, dict):
            raise ValueError("Configuration patch must be a JSON object")
        clean = {}
        for flag, target in _CLEAR_MAP.items():
            if patch.get(flag):
                clean[target] = ""
        for k, v in patch.items():
            if k in _CLEAR_MAP or k == "ver" or k not in DEFAULTS or v is None:
                continue
            if k in SECRET_KEYS and str(v) == "********":
                continue
            tmpl = DEFAULTS[k]
            if isinstance(tmpl, bool):
                clean[k] = parse_bool(v)
            elif isinstance(tmpl, int):
                try:
                    clean[k] = int(v)
                except Exception as exc:
                    raise ValueError("Invalid integer for '{}'".format(k)) from exc
            else:
                clean[k] = str(v)

        eff = cfg.raw_dict()
        eff.update(clean)
        if "admin_pass" in clean:
            eff["ota_key"] = clean["admin_pass"]
        elif "ota_key" in clean:
            eff["admin_pass"] = clean["ota_key"]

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

        for ek, allowed, norm in (
            ("boot_mode", ("launcher", "app", "repl"), False),
            ("post_mode", ("quick", "full"), False),
            ("ota_channel", ("stable", "beta", "devel", "dev", "custom"), False),
            ("acme_challenge", ("dns-01", "http-01"), True),
            ("acme_dns_provider", ("", "duckdns", "cloudflare", "webhook"), True),
        ):
            if ek in clean:
                val = clean[ek].strip().lower() if norm else clean[ek]
                if val not in allowed:
                    raise ValueError("{} must be {}".format(ek, ", ".join(allowed)))
                if norm:
                    clean[ek] = val

        for ck, lo, hi in _CLAMP_RANGES:
            if ck in clean:
                clean[ck] = max(lo, min(hi, int(clean[ck])))

        active_ports = {}
        for en_key, p_key in _PORT_CHECKS:
            if p_key in clean and not validate_port(clean[p_key]):
                raise ValueError("Port '{}' must be between 1 and 65535".format(p_key))
            if eff.get(en_key):
                p = int(eff.get(p_key, DEFAULTS[p_key]))
                if p in active_ports:
                    raise ValueError("TCP port {} conflict between '{}' and '{}'".format(p, active_ports[p], p_key))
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
        net_chg = bool(changed.intersection(_NET_KEYS))
        web_chg = bool(changed.intersection(_WEB_KEYS))
        adm_chg = bool(changed.intersection(_ADMIN_WEB_KEYS))
        ssh_chg = bool(changed.intersection(_SSH_KEYS))

        if net_chg:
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
            if web_chg:
                wsvc.start() if cfg.get("web_ui", True) else wsvc.stop()
            if adm_chg and hasattr(wsvc, "sync_admin"):
                if getattr(self, "_defer_admin_sync", False):
                    self._pending_admin_sync = True
                else:
                    wsvc.sync_admin()
            if ssh_chg and hasattr(wsvc, "sync_ssh"):
                wsvc.sync_ssh()

        if net_chg or web_chg or adm_chg or ssh_chg or "lan_ota" in changed:
            try:
                mdns.sync(force=True)
            except Exception:
                pass
        if self.shell is not None:
            self.shell.mark_dirty()
        return {"ok": True, "updated": sorted(changed), "snapshot": self.get_full_snapshot()}

    def run_action(self, name, args=None):
        """Execute a named administrative action across all control surfaces."""
        act, params, wsvc = str(name or "").strip().lower(), args if isinstance(args, dict) else {}, self._web_svc()

        if act == "wifi_scan":
            return {"ok": True, "networks": wifi.scan()}
        if act == "wifi_reconnect":
            return {"ok": bool(wifi.start_auto_connect()), "wifi": wifi.status()}
        if act == "ntp_sync":
            ok = wifi.sync_ntp(force=True)
            try:
                from pylotos import rtc

                st = rtc.status()
            except ImportError:
                st = {"local": "UTC", "utc": "UTC", "tz": "UTC0", "hw_rtc": {"present": False}}
            return {"ok": bool(ok), "ntp_server": cfg.get("ntp_server", "pool.ntp.org"), "clock": st,
                    "message": ("Synced: " + st["local"]) if ok else "NTP sync failed"}
        if act == "imu_read":
            try:
                from pylotos import sensors
            except ImportError:
                return {"ok": False, "error": "sensors module not compiled in firmware"}

            dev = sensors.imu(0)
            if dev is None:
                return {"ok": False, "error": "No onboard IMU detected on I2C0"}
            sample = dev.read()
            ax, ay, az = sample["accel"]
            return {"ok": True, "imu": sample, "message": "{} X={:+.2f}g Y={:+.2f}g Z={:+.2f}g".format(sample["chip"], ax, ay, az)}
        if act == "locate":
            if self.shell is not None and hasattr(self.shell, "show_identify"):
                self.shell.show_identify(3500)
            if hasattr(hal, "beep"):
                try:
                    for hz, dur in ((1046, 160), (1318, 160), (1568, 240)):
                        hal.beep(hz, dur, 80)
                except Exception:
                    pass
            return {"ok": True, "message": "Locate signal triggered"}
        if act == "beep":
            hz = int(params.get("freq", 880) or 880)
            if hasattr(hal, "beep"):
                hal.beep(hz, 60, 50)
            return {"ok": True, "message": "Beep {} Hz".format(hz)}
        if act == "vibrate":
            if not hasattr(hal, "vibrate"):
                return {"ok": False, "error": "No haptic motor on this board"}
            ms = int(params.get("ms", 120) or 120)
            pct = max(1, min(100, int(params.get("pct", params.get("intensity", 80)) or 80)))
            try:
                hal.vibrate(pct, ms)
            except TypeError:
                hal.vibrate(ms)
            return {"ok": True, "message": "Haptic pulse sent"}
        if act == "i2c_scan":
            port = int(params.get("port", 0) or 0)
            addrs = hal.i2c_scan(port) if hasattr(hal, "i2c_scan") else ()
            bid, pmic, devs = _hget("board_info").get("board_id", ""), _hget("power_status").get("pmic", ""), []
            for a in addrs:
                devs.append({"addr": "0x{:02X}".format(a), "dec": int(a), "name": resolve_i2c_chip_name(a, bid, pmic)})
            return {"ok": True, "port": port, "devices": devs}
        if act == "i2c_recover":
            port = int(params.get("port", 0) or 0)
            ok = bool(hal.i2c_recover(port)) if hasattr(hal, "i2c_recover") else False
            return {"ok": ok, "port": port, "message": "I2C{} recovery {}".format(port, "OK" if ok else "failed")}
        if act == "acme_renew":
            ok = bool(wsvc.renew_now()) if wsvc is not None else False
            return {"ok": ok, "message": "ACME renewal triggered" if ok else "ACME inactive"}
        if act == "self_signed":
            cn = str(params.get("domain", "") or "").strip() or None
            ok = bool(wsvc.generate_self_signed(cn)) if wsvc is not None else False
            return {"ok": ok, "message": "Generated ECDSA P-256 cert" if ok else "TLS unavailable"}
        if act == "install_cert":
            cert_pem, key_pem = str(params.get("cert_pem", "") or ""), str(params.get("key_pem", "") or "")
            if not cert_pem or not key_pem:
                raise ValueError("Both cert_pem and key_pem are required")
            ok = bool(wsvc.install_cert(cert_pem, key_pem)) if (wsvc is not None and hasattr(wsvc, "install_cert")) else False
            return {"ok": ok, "message": "Installed TLS PEM certificate" if ok else "Invalid PEM or TLS unavailable"}
        if act == "revoke_sessions":
            if self.shell is not None and hasattr(self.shell, "lan_ota"):
                self.shell.lan_ota._dev_sessions.clear()
                self.shell.lan_ota._nonces.clear()
            return {"ok": True, "message": "All remote sessions revoked"}
        if act == "ota_check":
            return {"ok": True, "release": ota_mgr.check_github_update()}
        if act == "ota_update":
            cv = self.shell.cv if self.shell is not None else None
            url = str(params.get("url", "") or "").strip()
            if url:
                return {"ok": True, "updated": True, "sha256": ota_mgr.pull_url(url, sha256=params.get("sha256"), cv=cv), "action": "reboot", "rebooting": True}
            out = ota_mgr.update_from_github(force=bool(params.get("force", False)), cv=cv)
            upd = bool(out.get("updated"))
            return {"ok": True, "updated": upd, "sha256": out.get("sha256", ""), "release": out.get("release"), "action": "reboot" if upd else None, "rebooting": upd}
        if act == "ota_rollback":
            sys_ota.rollback()
            return {"ok": True, "action": "reboot", "rebooting": True, "message": "Rolling back OTA slot"}
        if act == "git_sync":
            if git_sync is None:
                return {"ok": False, "error": "git_sync module not compiled in firmware"}
            return {"ok": True, "git_sync": git_sync.sync_now(force=bool(params.get("force", True)), shell=self.shell)}
        if act in ("sd_mount", "sd_umount"):
            try:
                from pylotos import storage
            except ImportError:
                return {"ok": False, "error": "sdcard module not compiled in firmware"}

            try:
                if act == "sd_mount":
                    st = storage.mount_sd()
                    msg = "Mounted /sd ({} MB, {} KB free)".format(st["size_mb"], st["free_kb"])
                else:
                    storage.umount_sd()
                    st, msg = storage.status(), "Unmounted /sd"
                apps_scr = self._apps_screen()
                if apps_scr is not None:
                    apps_scr.refresh()
                return {"ok": True, "sd": st, "message": msg}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        if act == "export_config":
            return {"ok": True, "config": cfg.public_dict()}
        if act == "import_config":
            return self.apply_patch(params.get("config", params))
        if act == "factory_reset":
            cfg.reset()
            wifi.disconnect()
            wifi.start_rescue_ap_if_unconfigured()
            if wsvc is not None:
                if hasattr(wsvc, "sync_admin"):
                    if getattr(self, "_defer_admin_sync", False):
                        self._pending_admin_sync = True
                    else:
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
