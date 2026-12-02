"""Dual-core native C WebServer (`:80`/`:443`), Admin Server (`:8080`/`:8443`), SSHv2 (`:22`) & ACME v2 bridge (`pylotos.web_service`).

Coordinates Core 1 (MicroPython UI / `AdminController` / `AdminTUI` / `:8266` JSON API)
with Core 0's native C `sys_web` services:
- App UI WebServer (`:80` HTTP / `:443` HTTPS) + Let's Encrypt ACME v2 auto-renewal.
- Device Control Center Web Admin (`:8080` HTTP / `:8443` HTTPS + First-Boot Rescue AP).
- Native C SSHv2 Server (`:22`) feeding an interactive windowed `AdminTUI` on Core 1.
Works cleanly on host CPython unit tests when `sys_web` is absent or mocked.
"""

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import sys

import hal

from pylotos.config import cfg
from pylotos.ota import constant_time_eq, sha256_hex
from pylotos.policy import DENY
from pylotos.policy import evaluate as policy_evaluate
from pylotos.wifi import wifi

try:
    import sys_web as _sys_web_static  # type: ignore
except ImportError:
    _sys_web_static = None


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
        if mod is not None:
            return mod
        return _sys_web_static

    def _has_dma_headroom(self, min_dma_bytes):
        """Return False when live DMA RAM is below `min_dma_bytes` on 0-PSRAM boards."""
        try:
            desc = hal.describe() if hasattr(hal, "describe") else {}
            mem = desc.get("memory") or {}
            dma_free = mem.get("dma_free_bytes")
            if dma_free is not None and int(dma_free) > 0:
                return int(dma_free) >= int(min_dma_bytes)
        except Exception:
            pass
        return True

    def start(self):
        """Start Core 0 native C App HTTP/HTTPS WebServer (`:80`/`:443`) and configure ACME v2."""
        if not cfg.get("web_ui", True):
            return False
        mod = self._c_mod()
        want_https = bool(cfg.get("web_https", False) or cfg.get("acme_enabled", False))
        if want_https and not self._has_dma_headroom(36864):
            want_https = False
        web_cfg = {
            "http_enabled": True,
            "http_port": int(cfg.get("web_http_port", 80) or 80),
            "https_enabled": want_https,
            "https_port": int(cfg.get("web_https_port", 443) or 443),
            "redirect_https": bool(cfg.get("web_redirect_https", False)) and want_https,
            "allow_self_signed": bool(cfg.get("web_self_signed", True)),
            "auth_token": "",
        }
        if mod is not None and hasattr(mod, "start"):
            ok = bool(mod.start(web_cfg))
            self.running = ok
            self.sync_acme()
        else:
            self.running = True
        self.publish_system_snapshot()
        return self.running

    def stop(self):
        """Stop Core 0 native C App HTTP/HTTPS WebServer and ACME task."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "stop"):
            try:
                mod.stop()
            except Exception:
                pass
        self.running = False

    def sync_admin(self):
        """Start, reconfigure, or stop the Core 0 `:8080`/`:8443` Admin WebServer."""
        enabled = bool(cfg.get("admin_enabled", True))
        mod = self._c_mod()
        if not enabled:
            self.stop_admin()
            return False
        want_https = bool(cfg.get("admin_https", False))
        if want_https and not self._has_dma_headroom(36864):
            want_https = False
        acfg = {
            "http_enabled": True,
            "http_port": int(cfg.get("admin_http_port", 8080) or 8080),
            "https_enabled": want_https,
            "https_port": int(cfg.get("admin_https_port", 8443) or 8443),
            "redirect_https": bool(cfg.get("admin_redirect_https", False)) and want_https,
            "allow_self_signed": bool(cfg.get("web_self_signed", True)),
        }
        if mod is not None and hasattr(mod, "admin_start"):
            self.admin_running = bool(mod.admin_start(acfg))
        else:
            self.admin_running = True
        return self.admin_running

    def stop_admin(self):
        """Stop the Core 0 `:8080`/`:8443` Admin WebServer."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "admin_stop"):
            try:
                mod.admin_stop()
            except Exception:
                pass
        self.admin_running = False

    def sync_ssh(self):
        """Start, reconfigure, or stop the Core 0 native C `:22` SSHv2 server."""
        enabled = bool(cfg.get("ssh_enabled", False))
        mod = self._c_mod()
        if not enabled:
            self.stop_ssh()
            return False
        if not self._has_dma_headroom(28672):
            self.ssh_running = False
            return False
        scfg = {
            "enabled": True,
            "port": int(cfg.get("ssh_port", 22) or 22),
            "username": str(cfg.get("ssh_user", "admin") or "admin"),
            "password": cfg.effective_admin_pass(),
            "pubkey": str(cfg.get("ssh_pubkey", "") or "").strip(),
        }
        if mod is not None and hasattr(mod, "ssh_start"):
            self.ssh_running = bool(mod.ssh_start(scfg))
        else:
            self.ssh_running = True
        return self.ssh_running

    def stop_ssh(self):
        """Stop the Core 0 native C `:22` SSHv2 server."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "ssh_stop"):
            try:
                mod.ssh_stop()
            except Exception:
                pass
        self.ssh_running = False

    def stop_all(self):
        """Stop all Core 0 C network services (App Web, Admin Web, SSH, ACME)."""
        self.stop_ssh()
        self.stop_admin()
        self.stop()

    def ssh_connected(self):
        """Return True if an authenticated SSHv2 PTY session is currently active."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "ssh_connected"):
            try:
                return bool(mod.ssh_connected())
            except Exception:
                return False
        return False

    def ssh_read(self, max_bytes=64):
        """Read available decrypted bytes from the active Core 0 SSH channel."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "ssh_read"):
            try:
                return mod.ssh_read(int(max_bytes)) or b""
            except Exception:
                return b""
        return b""

    def ssh_write(self, data):
        """Queue ANSI terminal output bytes to the active Core 0 SSH channel."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "ssh_write"):
            try:
                raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
                return int(mod.ssh_write(raw) or 0)
            except Exception:
                return 0
        return 0

    def ssh_win_size(self):
        """Return `(cols, rows)` reported by SSH `pty-req` / `window-change`."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "ssh_win_size"):
            try:
                sz = mod.ssh_win_size()
                if isinstance(sz, (tuple, list)) and len(sz) >= 2:
                    return (max(40, int(sz[0])), max(16, int(sz[1])))
            except Exception:
                pass
        return (80, 24)

    def ssh_disconnect_client(self):
        """Gracefully close the active SSH client session (e.g. when admin presses F10)."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "ssh_close_session"):
            try:
                mod.ssh_close_session()
            except Exception:
                pass

    def sync_acme(self):
        """Push current NVS Let's Encrypt ACME v2 configuration into Core 0 C worker."""
        mod = self._c_mod()
        if mod is None or not hasattr(mod, "acme_configure"):
            return False
        acfg = {
            "enabled": bool(cfg.get("acme_enabled", False)),
            "staging": bool(cfg.get("acme_staging", False)),
            "domain": str(cfg.get("acme_domain", "") or "").strip(),
            "email": str(cfg.get("acme_email", "") or "").strip(),
            "challenge": str(cfg.get("acme_challenge", "dns-01") or "dns-01").strip().lower(),
            "dns_provider": str(cfg.get("acme_dns_provider", "duckdns") or "duckdns").strip().lower(),
            "dns_token": str(cfg.get("acme_dns_token", "") or ""),
            "dns_zone_id": str(cfg.get("acme_dns_zone_id", "") or "").strip(),
            "dns_webhook": str(cfg.get("acme_dns_webhook", "") or "").strip(),
        }
        return bool(mod.acme_configure(acfg))

    def renew_now(self):
        """Trigger immediate Let's Encrypt renewal check on Core 0."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "acme_renew_now"):
            return bool(mod.acme_renew_now())
        return False

    def generate_self_signed(self, cn=None):
        """Generate and hot-reload a local ECDSA P-256 self-signed TLS certificate."""
        mod = self._c_mod()
        host = cn or cfg.get("acme_domain", "") or (cfg.get("hostname", "pylotos") + ".local")
        if mod is not None and hasattr(mod, "generate_self_signed"):
            return bool(mod.generate_self_signed(str(host)))
        return False

    def install_cert(self, cert_pem, key_pem):
        """Validate, persist to NVS, and hot-reload a custom PEM cert + private key."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "install_cert"):
            c_b = cert_pem.encode("utf-8") if isinstance(cert_pem, str) else bytes(cert_pem)
            k_b = key_pem.encode("utf-8") if isinstance(key_pem, str) else bytes(key_pem)
            return bool(mod.install_cert(c_b, k_b))
        return False

    def publish_ui(self, rev, model_or_json):
        """Publish the active UI tree to both `:8266` JSON API cache and Core 0 C server."""
        if isinstance(model_or_json, (bytes, bytearray)):
            raw = bytes(model_or_json)
        elif isinstance(model_or_json, str):
            raw = model_or_json.encode("utf-8")
        else:
            raw = json.dumps(model_or_json).encode("utf-8")
        self._ui_rev = int(rev)
        self._ui_json = raw
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "publish_ui"):
            try:
                mod.publish_ui(self._ui_rev, raw)
            except Exception:
                pass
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
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "poll_event"):
            raw = mod.poll_event()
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
        mod = self._c_mod()
        if mod is None or not hasattr(mod, "admin_poll_req") or not hasattr(mod, "admin_reply"):
            return 0
        handled = 0
        for _ in range(4):
            req = mod.admin_poll_req()
            if not req:
                break
            handled += 1
            req_id, method, path, token, raw_body = req
            status_code = 200
            resp_obj = {}
            try:
                body = json.loads(raw_body) if raw_body else {}
                if not isinstance(body, dict):
                    body = {}
            except Exception:
                body = {}

            try:
                if method == "GET" and path == "/api/admin/state":
                    snap = admin_ctrl.get_full_snapshot(include_logs=True)
                    if lan_ota_srv is not None:
                        snap["nonce"] = lan_ota_srv._issue_nonce()
                    resp_obj = snap
                elif method == "POST" and path == "/api/admin/auth":
                    secret = cfg.effective_admin_pass()
                    if not secret:
                        # Virgin device: allow session directly on First-Boot Rescue AP
                        if wifi.is_ap_active() or body.get("virgin_setup"):
                            tok = lan_ota_srv._issue_dev_session() if lan_ota_srv is not None else "rescue"
                            resp_obj = {"authorized": True, "token": tok, "virgin": True}
                        else:
                            status_code = 403
                            resp_obj = {"error": "Set admin_pass on device/USB or use :8266 confirm dialog"}
                    else:
                        nonce = str(body.get("nonce", "") or "")
                        digest = str(body.get("auth_digest", "") or "").lower()
                        ok_nonce = lan_ota_srv._consume_nonce(nonce) if lan_ota_srv is not None else bool(nonce)
                        exp = sha256_hex("{}:{}:admin-session".format(nonce, secret))
                        if ok_nonce and constant_time_eq(digest, exp):
                            tok = lan_ota_srv._issue_dev_session() if lan_ota_srv is not None else "ok"
                            resp_obj = {"authorized": True, "token": tok}
                        else:
                            status_code = 401
                            resp_obj = {"error": "Invalid admin password or expired nonce"}
                elif method == "POST" and path == "/api/admin/ota/verify":
                    authed = lan_ota_srv._verify_dev_token({"x-pylot-token": token}) if lan_ota_srv else True
                    if not authed:
                        status_code = 401
                        resp_obj = {"error": "Missing or expired admin session token"}
                    else:
                        resp_obj = {"ok": True}
                elif method == "POST" and path == "/api/admin/ota/stage":
                    authed = lan_ota_srv._verify_dev_token({"x-pylot-token": token}) if lan_ota_srv else True
                    if not authed:
                        status_code = 401
                        resp_obj = {"error": "Missing or expired admin session token"}
                    else:
                        from pylotos.ota import ota_mgr, random_hex

                        sha = str(body.get("sha256", "") or "").strip().lower()
                        sz = int(body.get("size", 0) or 0)
                        rec_tok = random_hex(16)
                        port = int(getattr(lan_ota_srv, "bound_port", 8266) or 8266)
                        cv = self.shell.cv if self.shell is not None else None
                        staged = ota_mgr.stage_push(
                            sz, sha, rec_tok, port=port, cv=cv
                        )
                        resp_obj = {
                            "ok": True,
                            "mode": staged.get("mode", "asym_push"),
                            "token": rec_tok,
                            "port": int(staged.get("port", port)),
                            "rebooting": True,
                        }
                        if lan_ota_srv is not None:
                            try:
                                import asyncio as _aio
                            except ImportError:
                                import uasyncio as _aio  # type: ignore

                            coro = ota_mgr.schedule_reboot(
                                400, getattr(lan_ota_srv, "_reboot_fn", None)
                            )
                            if hasattr(_aio, "create_task"):
                                _aio.create_task(coro)
                            else:
                                _aio.get_event_loop().create_task(coro)
                elif method == "POST" and path == "/api/admin/config":
                    authed = lan_ota_srv._verify_dev_token({"x-pylot-token": token}) if lan_ota_srv else True
                    if not authed:
                        status_code = 401
                        resp_obj = {"error": "Missing or expired admin session token"}
                    else:
                        dec, rsn = policy_evaluate("admin.config", source="lan")
                        if dec == DENY:
                            status_code = 403
                            resp_obj = {"error": rsn}
                        else:
                            resp_obj = admin_ctrl.apply_patch(body)
                elif method == "POST" and path == "/api/admin/action":
                    authed = lan_ota_srv._verify_dev_token({"x-pylot-token": token}) if lan_ota_srv else True
                    if not authed:
                        status_code = 401
                        resp_obj = {"error": "Missing or expired admin session token"}
                    else:
                        act_name = str(body.get("action", "") or "")
                        dec, rsn = policy_evaluate("admin.action", target=act_name, source="lan")
                        if dec == DENY:
                            status_code = 403
                            resp_obj = {"error": rsn}
                        else:
                            resp_obj = admin_ctrl.run_action(act_name, body.get("args"))
                else:
                    status_code = 404
                    resp_obj = {"error": "Unknown admin endpoint: " + str(path)}
            except ValueError as exc:
                status_code = 400
                resp_obj = {"error": str(exc)}
            except Exception as exc:
                status_code = 500
                resp_obj = {"error": str(exc)}

            try:
                mod.admin_reply(int(req_id), int(status_code), json.dumps(resp_obj).encode("utf-8"))
            except Exception:
                pass
        return handled

    def publish_system_snapshot(self):
        """Publish a default PylotOS System Status dashboard when no user UI app is running."""
        if self.shell is not None and getattr(self.shell, "active_ui_app", None) is not None:
            return self._ui_rev
        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        dinfo = hal.display_info() if hasattr(hal, "display_info") else {}
        mem = hal.mem_info() if hasattr(hal, "mem_info") else {}
        pwr = hal.power_status() if hasattr(hal, "power_status") else {}
        wf = wifi.status()
        st = self.status()

        disp_lbl = (
            "{}x{}".format(dinfo.get("width", 0), dinfo.get("height", 0))
            if dinfo.get("present")
            else "Headless"
        )
        heap_kb = int(mem.get("heap_free_bytes", 0)) // 1024
        bat_txt = (
            "{}%{}".format(pwr.get("battery_pct", 0), "+" if pwr.get("charging") else "")
            if pwr.get("present")
            else "USB"
        )
        tls_txt = "HTTPS" if st["web"].get("https_running") else "HTTP"
        acme_st = st["acme"].get("state", "idle")

        self._ui_rev += 1
        model = {
            "rev": self._ui_rev,
            "title": cfg.get("hostname", "") or "PylotOS",
            "active_screen": 0,
            "board": {
                "board_id": binfo.get("board_id", ""),
                "board_name": binfo.get("board_name", "PylotOS"),
                "chip": binfo.get("chip", ""),
                "hostname": cfg.get("hostname", ""),
                "display": disp_lbl,
            },
            "screens": [
                {
                    "id": "sys",
                    "title": "System",
                    "children": [
                        {
                            "type": "grid",
                            "cols": 3,
                            "children": [
                                {"type": "metric", "id": "m_heap", "label": "Free RAM", "value": heap_kb, "unit": "KB", "accent": "cyan"},
                                {"type": "metric", "id": "m_bat", "label": "Power", "value": bat_txt, "unit": "", "accent": "gold"},
                                {"type": "metric", "id": "m_web", "label": "Web Mode", "value": tls_txt, "unit": "", "accent": "green"},
                            ],
                        },
                        {
                            "type": "card",
                            "title": "Device & Network",
                            "children": [
                                {"type": "kv", "label": "Board", "value": binfo.get("board_name", "")},
                                {"type": "kv", "label": "Firmware", "value": binfo.get("kernel_version", "")},
                                {"type": "kv", "label": "Wi-Fi IP", "value": wf.get("ip", "") or "Offline"},
                                {"type": "kv", "label": "Admin Panel", "value": ":{}".format(cfg.get("admin_http_port", 8080))},
                                {"type": "kv", "label": "REST API", "value": ":8266"},
                                {"type": "badge", "label": "Let's Encrypt", "text": acme_st, "tone": "ok" if acme_st == "valid" else "info"},
                            ],
                        },
                    ],
                }
            ],
        }
        return self.publish_ui(self._ui_rev, model)

    def status(self):
        """Return combined App WebServer, Admin Server, SSHv2, TLS & ACME status."""
        mod = self._c_mod()
        web_st = (
            mod.status()
            if (mod is not None and hasattr(mod, "status"))
            else {
                "dual_core": False,
                "net_core": 0,
                "http_running": self.running,
                "https_running": False,
                "http_port": int(cfg.get("web_http_port", 80) or 80),
                "https_port": int(cfg.get("web_https_port", 443) or 443),
                "admin_http_running": self.admin_running,
                "admin_https_running": False,
                "admin_http_port": int(cfg.get("admin_http_port", 8080) or 8080),
                "admin_https_port": int(cfg.get("admin_https_port", 8443) or 8443),
                "has_cert": False,
                "cert_self_signed": False,
                "cert_days_left": -1,
                "cert_subject": "",
                "ui_rev": self._ui_rev,
                "req_count": 0,
            }
        )
        acme_st = (
            mod.acme_status()
            if (mod is not None and hasattr(mod, "acme_status"))
            else {
                "enabled": bool(cfg.get("acme_enabled", False)),
                "running": False,
                "staging": bool(cfg.get("acme_staging", False)),
                "state": "idle",
                "domain": cfg.get("acme_domain", ""),
                "challenge": cfg.get("acme_challenge", "dns-01"),
                "dns_provider": cfg.get("acme_dns_provider", "duckdns"),
                "last_error": "",
                "days_left": -1,
            }
        )
        ssh_st = (
            mod.ssh_status()
            if (mod is not None and hasattr(mod, "ssh_status"))
            else {
                "enabled": bool(cfg.get("ssh_enabled", False)),
                "running": self.ssh_running,
                "port": int(cfg.get("ssh_port", 22) or 22),
                "connected": False,
                "peer": "",
                "auth_failures": 0,
            }
        )
        return {
            "enabled": bool(cfg.get("web_ui", True)),
            "native_c": mod is not None,
            "web": web_st,
            "acme": acme_st,
            "admin": {
                "enabled": bool(cfg.get("admin_enabled", True)),
                "http_running": bool(web_st.get("admin_http_running", self.admin_running)),
                "https_running": bool(web_st.get("admin_https_running", False)),
                "http_port": int(web_st.get("admin_http_port", cfg.get("admin_http_port", 8080) or 8080)),
                "https_port": int(web_st.get("admin_https_port", cfg.get("admin_https_port", 8443) or 8443)),
            },
            "ssh": ssh_st,
            "config": {
                "web_ui": bool(cfg.get("web_ui", True)),
                "web_http_port": int(cfg.get("web_http_port", 80) or 80),
                "web_https": bool(cfg.get("web_https", False)),
                "web_https_port": int(cfg.get("web_https_port", 443) or 443),
                "web_redirect_https": bool(cfg.get("web_redirect_https", False)),
                "web_self_signed": bool(cfg.get("web_self_signed", True)),
                "admin_enabled": bool(cfg.get("admin_enabled", True)),
                "admin_http_port": int(cfg.get("admin_http_port", 8080) or 8080),
                "admin_https": bool(cfg.get("admin_https", False)),
                "admin_https_port": int(cfg.get("admin_https_port", 8443) or 8443),
                "admin_redirect_https": bool(cfg.get("admin_redirect_https", False)),
                "ssh_enabled": bool(cfg.get("ssh_enabled", False)),
                "ssh_port": int(cfg.get("ssh_port", 22) or 22),
                "ssh_user": cfg.get("ssh_user", "admin"),
                "acme_enabled": bool(cfg.get("acme_enabled", False)),
                "acme_staging": bool(cfg.get("acme_staging", False)),
                "acme_domain": cfg.get("acme_domain", ""),
                "acme_email": cfg.get("acme_email", ""),
                "acme_challenge": cfg.get("acme_challenge", "dns-01"),
                "acme_dns_provider": cfg.get("acme_dns_provider", "duckdns"),
                "acme_dns_zone_id": cfg.get("acme_dns_zone_id", ""),
                "acme_dns_webhook": cfg.get("acme_dns_webhook", ""),
                "has_dns_token": bool(cfg.get("acme_dns_token", "")),
            },
        }
