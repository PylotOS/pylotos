"""Dual-core native C WebServer (`:80`/`:443`), Admin Server (`:8080`/`:8443`), SSHv2 (`:22`) & ACME v2 bridge (`pylotos.web_service`).

Coordinates Core 1 (MicroPython UI / `AdminController` / `AdminTUI` / `:8266` JSON API)
with Core 0's native C `sys_web` services:
- App UI WebServer (`:80` HTTP / `:443` HTTPS) + Let's Encrypt ACME v2 auto-renewal.
- Device Control Center Web Admin (`:8080` HTTP / `:8443` HTTPS + First-Boot Rescue AP).
- Native C SSHv2 Server (`:22`) feeding an interactive windowed `AdminTUI` on Core 1.
Works cleanly on host CPython unit tests when `sys_web` is absent or mocked.
"""

import sys

import hal

from pylotos._compat import create_task, json
from pylotos.config import cfg
from pylotos.ota import constant_time_eq, ota_mgr, random_hex, sha256_hex
from pylotos.policy import DENY
from pylotos.policy import evaluate as policy_evaluate
from pylotos.wifi import wifi

try:
    import sys_web as _sys_web_static  # type: ignore
except ImportError:
    _sys_web_static = None

_CFG_PUB = (
    "web_ui|b|1 web_http_port|i|80 web_https|b|0 web_https_port|i|443"
    " web_redirect_https|b|0 web_self_signed|b|1 admin_enabled|b|1"
    " admin_http_port|i|8080 admin_https|b|0 admin_https_port|i|8443"
    " admin_redirect_https|b|0 ssh_enabled|b|0 ssh_port|i|22 ssh_user|s|admin"
    " acme_enabled|b|0 acme_staging|b|0 acme_domain|s| acme_email|s|"
    " acme_challenge|s|dns-01 acme_dns_provider|s|duckdns"
    " acme_dns_zone_id|s| acme_dns_webhook|s|"
)


def _hget(name):
    fn = getattr(hal, name, None)
    return fn() if fn else {}


class WebService:
    """Manages Core 0 native C App WebServer, Admin WebServer, SSHv2 daemon, and ACME v2."""

    def __init__(self, shell=None):
        self.shell = shell
        self.running = False
        self.admin_running = False
        self.ssh_running = False
        self._ui_rev = 0
        self._ui_json = b'{"rev":0,"title":"PylotOS","screens":[]}'
        self._pending_events = []

    def _c_mod(self):
        mod = sys.modules.get("sys_web")
        return mod if mod is not None else _sys_web_static

    def _c_fn(self, fn_name):
        mod = self._c_mod()
        return getattr(mod, fn_name, None) if mod is not None else None

    def _call_c(self, fn_name, default, *args):
        fn = self._c_fn(fn_name)
        if fn is None:
            return default
        try:
            return fn(*args)
        except Exception:
            return default

    def _has_dma_headroom(self, min_dma_bytes):
        """Return False when live DMA RAM is below `min_dma_bytes` on 0-PSRAM boards."""
        try:
            dma_free = (_hget("describe").get("memory") or {}).get("dma_free_bytes")
            if dma_free is not None and int(dma_free) > 0:
                return int(dma_free) >= int(min_dma_bytes)
        except Exception:
            pass
        return True

    def _http_server_cfg(self, prefix, http_def, https_def, extra_https=False):
        want_https = bool(cfg.get(prefix + "_https", False) or (extra_https and cfg.get("acme_enabled", False)))
        if want_https and not self._has_dma_headroom(36864):
            want_https = False
        out = {
            "http_enabled": True,
            "http_port": int(cfg.get(prefix + "_http_port", http_def) or http_def),
            "https_enabled": want_https,
            "https_port": int(cfg.get(prefix + "_https_port", https_def) or https_def),
            "redirect_https": bool(cfg.get(prefix + "_redirect_https", False)) and want_https,
            "allow_self_signed": bool(cfg.get("web_self_signed", True)),
        }
        if extra_https:
            out["auth_token"] = ""
        return out

    def _schedule_reboot(self, lan_ota_srv=None):
        ota = getattr(lan_ota_srv, "ota", None) or ota_mgr
        coro = ota.schedule_reboot(400, getattr(lan_ota_srv, "_reboot_fn", None))
        try:
            create_task(coro)
        except Exception:
            if hasattr(coro, "close"):
                coro.close()

    def start(self):
        """Start Core 0 native C App HTTP/HTTPS WebServer (`:80`/`:443`) and configure ACME v2."""
        if not cfg.get("web_ui", True):
            return False
        fn = self._c_fn("start")
        if fn is not None:
            self.running = bool(fn(self._http_server_cfg("web", 80, 443, extra_https=True)))
            self.sync_acme()
        else:
            self.running = True
        self.publish_system_snapshot()
        return self.running

    def stop(self):
        """Stop Core 0 native C App HTTP/HTTPS WebServer and ACME task."""
        self._call_c("stop", None)
        self.running = False

    def sync_admin(self):
        """Start, reconfigure, or stop the Core 0 `:8080`/`:8443` Admin WebServer."""
        if not cfg.get("admin_enabled", True):
            self.stop_admin()
            return False
        fn = self._c_fn("admin_start")
        self.admin_running = bool(fn(self._http_server_cfg("admin", 8080, 8443))) if fn is not None else True
        return self.admin_running

    def stop_admin(self):
        """Stop the Core 0 `:8080`/`:8443` Admin WebServer."""
        self._call_c("admin_stop", None)
        self.admin_running = False

    def sync_ssh(self):
        """Start, reconfigure, or stop the Core 0 native C `:22` SSHv2 server."""
        if not cfg.get("ssh_enabled", False):
            self.stop_ssh()
            return False
        if not self._has_dma_headroom(28672):
            self.ssh_running = False
            return False
        fn = self._c_fn("ssh_start")
        self.ssh_running = (
            bool(
                fn({
                    "enabled": True,
                    "port": int(cfg.get("ssh_port", 22) or 22),
                    "username": str(cfg.get("ssh_user", "admin") or "admin"),
                    "password": cfg.effective_admin_pass(),
                    "pubkey": str(cfg.get("ssh_pubkey", "") or "").strip(),
                })
            )
            if fn is not None
            else True
        )
        return self.ssh_running

    def stop_ssh(self):
        """Stop the Core 0 native C `:22` SSHv2 server."""
        self._call_c("ssh_stop", None)
        self.ssh_running = False

    def stop_all(self):
        """Stop all Core 0 C network services (App Web, Admin Web, SSH, ACME)."""
        self.stop_ssh()
        self.stop_admin()
        self.stop()

    def ssh_connected(self):
        """Return True if an authenticated SSHv2 PTY session is currently active."""
        return bool(self._call_c("ssh_connected", False))

    def ssh_read(self, max_bytes=64):
        """Read available decrypted bytes from the active Core 0 SSH channel."""
        return self._call_c("ssh_read", b"", int(max_bytes)) or b""

    def ssh_write(self, data):
        """Queue ANSI terminal output bytes to the active Core 0 SSH channel."""
        return int(self._call_c("ssh_write", 0, data.encode("utf-8") if isinstance(data, str) else bytes(data)) or 0)

    def ssh_win_size(self):
        """Return `(cols, rows)` reported by SSH `pty-req` / `window-change`."""
        sz = self._call_c("ssh_win_size", None)
        return (max(40, int(sz[0])), max(16, int(sz[1]))) if (isinstance(sz, (tuple, list)) and len(sz) >= 2) else (80, 24)

    def ssh_disconnect_client(self):
        """Gracefully close the active SSH client session (e.g. when admin presses F10)."""
        self._call_c("ssh_close_session", None)

    def sync_acme(self):
        """Push current NVS Let's Encrypt ACME v2 configuration into Core 0 C worker."""
        fn = self._c_fn("acme_configure")
        if fn is None:
            return False
        return bool(
            fn({
                "enabled": bool(cfg.get("acme_enabled", False)),
                "staging": bool(cfg.get("acme_staging", False)),
                "domain": str(cfg.get("acme_domain", "") or "").strip(),
                "email": str(cfg.get("acme_email", "") or "").strip(),
                "challenge": str(cfg.get("acme_challenge", "dns-01") or "dns-01").strip().lower(),
                "dns_provider": str(cfg.get("acme_dns_provider", "duckdns") or "duckdns").strip().lower(),
                "dns_token": str(cfg.get("acme_dns_token", "") or ""),
                "dns_zone_id": str(cfg.get("acme_dns_zone_id", "") or "").strip(),
                "dns_webhook": str(cfg.get("acme_dns_webhook", "") or "").strip(),
            })
        )

    def renew_now(self):
        """Trigger immediate Let's Encrypt renewal check on Core 0."""
        fn = self._c_fn("acme_renew_now")
        return bool(fn()) if fn is not None else False

    def generate_self_signed(self, cn=None):
        """Generate and hot-reload a local ECDSA P-256 self-signed TLS certificate."""
        fn = self._c_fn("generate_self_signed")
        host = cn or cfg.get("acme_domain", "") or (cfg.get("hostname", "pylotos") + ".local")
        return bool(fn(str(host))) if fn is not None else False

    def install_cert(self, cert_pem, key_pem):
        """Validate, persist to NVS, and hot-reload a custom PEM cert + private key."""
        fn = self._c_fn("install_cert")
        if fn is None:
            return False
        return bool(
            fn(
                cert_pem.encode("utf-8") if isinstance(cert_pem, str) else bytes(cert_pem),
                key_pem.encode("utf-8") if isinstance(key_pem, str) else bytes(key_pem),
            )
        )

    def publish_ui(self, rev, model_or_json):
        """Publish the active UI tree to both `:8266` JSON API cache and Core 0 C server."""
        raw = (
            bytes(model_or_json)
            if isinstance(model_or_json, (bytes, bytearray))
            else (model_or_json if isinstance(model_or_json, str) else json.dumps(model_or_json)).encode("utf-8")
        )
        self._ui_rev = int(rev)
        self._ui_json = raw
        self._call_c("publish_ui", None, self._ui_rev, raw)
        return self._ui_rev

    def get_ui_state(self):
        """Return `(rev, json_bytes)` for `:8266 /api/ui/state`."""
        return (self._ui_rev, self._ui_json)

    def push_event(self, evt_obj):
        """Queue a browser UI event received over `:8266 /api/ui/event`."""
        if isinstance(evt_obj, dict) and len(self._pending_events) < 16:
            self._pending_events.append(evt_obj)
            return True
        return False

    def poll_event(self):
        """Pop the next browser UI event from Core 0 C queue or `:8266` queue."""
        if self._pending_events:
            return self._pending_events.pop(0)
        raw = self._call_c("poll_event", None)
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return None

    def pump_admin_requests(self, admin_ctrl, lan_ota_srv=None):
        """Service pending Core 0 `:8080`/`:8443` Admin RPC requests on Core 1."""
        poll_fn = self._c_fn("admin_poll_req")
        reply_fn = self._c_fn("admin_reply")
        if poll_fn is None or reply_fn is None:
            return 0
        handled = 0
        for _ in range(4):
            req = poll_fn()
            if not req:
                break
            handled += 1
            req_id, method, path, token, raw_body = req
            status_code, resp_obj, need_reboot = 200, {}, False
            try:
                body = json.loads(raw_body) if raw_body else {}
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}

            try:
                if method == "GET" and path == "/api/admin/state":
                    resp_obj = admin_ctrl.get_full_snapshot(include_logs=True)
                    if lan_ota_srv is not None:
                        resp_obj["nonce"] = lan_ota_srv._issue_nonce()
                elif method == "POST" and path == "/api/admin/auth":
                    secret = cfg.effective_admin_pass()
                    if not secret:
                        if wifi.is_ap_active() or body.get("virgin_setup"):
                            resp_obj = {
                                "authorized": True,
                                "token": lan_ota_srv._issue_dev_session() if lan_ota_srv is not None else "rescue",
                                "virgin": True,
                            }
                        else:
                            status_code, resp_obj = 403, {"error": "Set admin_pass on device/USB or use :8266 confirm dialog"}
                    else:
                        nonce = str(body.get("nonce", "") or "")
                        ok_nonce = lan_ota_srv._consume_nonce(nonce) if lan_ota_srv is not None else bool(nonce)
                        exp = sha256_hex("{}:{}:admin-session".format(nonce, secret))
                        if ok_nonce and constant_time_eq(str(body.get("auth_digest", "") or "").lower(), exp):
                            resp_obj = {"authorized": True, "token": lan_ota_srv._issue_dev_session() if lan_ota_srv is not None else "ok"}
                        else:
                            status_code, resp_obj = 401, {"error": "Invalid admin password or expired nonce"}
                elif method == "POST" and path in (
                    "/api/admin/ota/verify", "/api/admin/ota/stage", "/api/admin/config", "/api/admin/action",
                ):
                    if lan_ota_srv and not lan_ota_srv._verify_dev_token({"x-pylot-token": token}):
                        status_code, resp_obj = 401, {"error": "Missing or expired admin session token"}
                    elif path == "/api/admin/ota/verify":
                        resp_obj = {"ok": True}
                    elif path == "/api/admin/ota/stage":
                        rec_tok = random_hex(16)
                        port = int(getattr(lan_ota_srv, "bound_port", 8266) or 8266)
                        staged = ota_mgr.stage_push(
                            int(body.get("size", 0) or 0),
                            str(body.get("sha256", "") or "").strip().lower(),
                            rec_tok,
                            port=port,
                            cv=self.shell.cv if self.shell is not None else None,
                        )
                        resp_obj = {
                            "ok": True,
                            "mode": staged.get("mode", "asym_push"),
                            "token": rec_tok,
                            "port": int(staged.get("port", port)),
                            "rebooting": True,
                        }
                        need_reboot = True
                    elif path == "/api/admin/config":
                        dec, rsn = policy_evaluate("admin.config", source="lan")
                        if dec == DENY:
                            status_code, resp_obj = 403, {"error": rsn}
                        else:
                            admin_ctrl._defer_admin_sync = True
                            try:
                                resp_obj = admin_ctrl.apply_patch(body)
                            finally:
                                admin_ctrl._defer_admin_sync = False
                    else:
                        act_name = str(body.get("action", "") or "")
                        dec, rsn = policy_evaluate("admin.action", target=act_name, source="lan")
                        if dec == DENY:
                            status_code, resp_obj = 403, {"error": rsn}
                        else:
                            admin_ctrl._defer_admin_sync = True
                            try:
                                resp_obj = admin_ctrl.run_action(act_name, body.get("args"))
                            finally:
                                admin_ctrl._defer_admin_sync = False
                            need_reboot = bool(isinstance(resp_obj, dict) and resp_obj.get("rebooting"))
                else:
                    status_code, resp_obj = 404, {"error": "Unknown admin endpoint: " + str(path)}
            except ValueError as exc:
                status_code, resp_obj = 400, {"error": str(exc)}
            except Exception as exc:
                status_code, resp_obj = 500, {"error": str(exc)}

            try:
                reply_fn(int(req_id), int(status_code), json.dumps(resp_obj).encode("utf-8"))
            except Exception:
                pass
            if getattr(admin_ctrl, "_pending_admin_sync", False):
                admin_ctrl._pending_admin_sync = False
                try:
                    self.sync_admin()
                except Exception:
                    pass
            if need_reboot:
                self._schedule_reboot(lan_ota_srv)
        return handled

    def publish_system_snapshot(self):
        """Publish a default PylotOS System Status dashboard when no user UI app is running."""
        if self.shell is not None and getattr(self.shell, "active_ui_app", None) is not None:
            return self._ui_rev
        binfo = _hget("board_info")
        dinfo = _hget("display_info")
        pwr = _hget("power_status")
        st = self.status()

        acme_st = st["acme"].get("state", "idle")
        metrics = []
        for mid, lbl, val, unit, acc in (
            ("m_heap", "Free RAM", int(_hget("mem_info").get("heap_free_bytes", 0)) // 1024, "KB", "cyan"),
            ("m_bat", "Power", "{}%{}".format(pwr.get("battery_pct", 0), "+" if pwr.get("charging") else "") if pwr.get("present") else "USB", "", "gold"),
            ("m_web", "Web Mode", "HTTPS" if st["web"].get("https_running") else "HTTP", "", "green"),
        ):
            metrics.append({"type": "metric", "id": mid, "label": lbl, "value": val, "unit": unit, "accent": acc})

        kvs = []
        for lbl, val in (
            ("Board", binfo.get("board_name", "")),
            ("Firmware", binfo.get("kernel_version", "")),
            ("Wi-Fi IP", wifi.status().get("ip", "") or "Offline"),
            ("Admin Panel", ":{}".format(cfg.get("admin_http_port", 8080))),
            ("REST API", ":8266"),
        ):
            kvs.append({"type": "kv", "label": lbl, "value": val})
        kvs.append({"type": "badge", "label": "Let's Encrypt", "text": acme_st, "tone": "ok" if acme_st == "valid" else "info"})

        self._ui_rev += 1
        return self.publish_ui(self._ui_rev, {
            "rev": self._ui_rev,
            "title": cfg.get("hostname", "") or "PylotOS",
            "active_screen": 0,
            "board": {
                "board_id": binfo.get("board_id", ""),
                "board_name": binfo.get("board_name", "PylotOS"),
                "chip": binfo.get("chip", ""),
                "hostname": cfg.get("hostname", ""),
                "display": "{}x{}".format(dinfo.get("width", 0), dinfo.get("height", 0)) if dinfo.get("present") else "Headless",
            },
            "screens": [{
                "id": "sys",
                "title": "System",
                "children": [
                    {"type": "grid", "cols": 3, "children": metrics},
                    {"type": "card", "title": "Device & Network", "children": kvs},
                ],
            }],
        })

    def status(self):
        """Return combined App WebServer, Admin Server, SSHv2, TLS & ACME status."""
        mod = self._c_mod()
        pub = {}
        for spec in _CFG_PUB.split():
            k, kind, d = spec.split("|")
            if kind == "b":
                pub[k] = bool(cfg.get(k, d == "1"))
            elif kind == "i":
                di = int(d)
                pub[k] = int(cfg.get(k, di) or di)
            else:
                pub[k] = cfg.get(k, d)
        pub["has_dns_token"] = bool(cfg.get("acme_dns_token", ""))

        fn = self._c_fn("status")
        web_st = fn() if fn is not None else {
            "dual_core": False, "net_core": 0, "http_running": self.running, "https_running": False,
            "http_port": pub["web_http_port"], "https_port": pub["web_https_port"],
            "admin_http_running": self.admin_running, "admin_https_running": False,
            "admin_http_port": pub["admin_http_port"], "admin_https_port": pub["admin_https_port"],
            "has_cert": False, "cert_self_signed": False, "cert_days_left": -1, "cert_subject": "",
            "ui_rev": self._ui_rev, "req_count": 0,
        }
        fn = self._c_fn("acme_status")
        acme_st = fn() if fn is not None else {
            "enabled": pub["acme_enabled"], "running": False, "staging": pub["acme_staging"],
            "state": "idle", "domain": pub["acme_domain"], "challenge": pub["acme_challenge"],
            "dns_provider": pub["acme_dns_provider"], "last_error": "", "days_left": -1,
        }
        fn = self._c_fn("ssh_status")
        ssh_st = fn() if fn is not None else {
            "enabled": pub["ssh_enabled"], "running": self.ssh_running, "port": pub["ssh_port"],
            "connected": False, "peer": "", "auth_failures": 0,
        }
        return {
            "enabled": pub["web_ui"],
            "native_c": mod is not None,
            "web": web_st,
            "acme": acme_st,
            "admin": {
                "enabled": pub["admin_enabled"],
                "http_running": bool(web_st.get("admin_http_running", self.admin_running)),
                "https_running": bool(web_st.get("admin_https_running", False)),
                "http_port": int(web_st.get("admin_http_port", pub["admin_http_port"])),
                "https_port": int(web_st.get("admin_https_port", pub["admin_https_port"])),
            },
            "ssh": ssh_st,
            "config": pub,
        }
