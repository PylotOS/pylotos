"""Dual-core native C WebServer (`:80`/`:443`) & Let's Encrypt ACME v2 bridge (`pylotos.web_service`).

Coordinates Core 1 (MicroPython UI / `:8266` JSON API) with Core 0's native C `sys_web`
HTTP/HTTPS server and background ACME v2 auto-renewal daemon. Works cleanly even on
host CPython unit tests when `sys_web` is absent or mocked.
"""

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import hal

from pylotos.config import cfg
from pylotos.wifi import wifi

try:
    import sys_web  # type: ignore
except ImportError:
    sys_web = None


class WebService:
    """Manages native C `:80`/`:443` WebServer, ACME v2 auto-renewal, and UI state sync."""

    def __init__(self, shell=None):
        self.shell = shell
        self.running = False
        self._ui_rev = 0
        self._ui_json = b'{"rev":0,"title":"PylotOS","screens":[]}'
        self._pending_events = []

    def _c_mod(self):
        return sys_web

    def start(self):
        """Start Core 0 native C HTTP/HTTPS WebServer and configure ACME v2 from NVS."""
        if not cfg.get("web_ui", True):
            return False
        mod = self._c_mod()
        web_cfg = {
            "http_enabled": True,
            "http_port": int(cfg.get("web_http_port", 80) or 80),
            "https_enabled": bool(cfg.get("web_https", False) or cfg.get("acme_enabled", False)),
            "https_port": int(cfg.get("web_https_port", 443) or 443),
            "redirect_https": bool(cfg.get("web_redirect_https", False)),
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
        """Stop Core 0 native C HTTP/HTTPS WebServer and ACME task."""
        mod = self._c_mod()
        if mod is not None and hasattr(mod, "stop"):
            try:
                mod.stop()
            except Exception:
                pass
        self.running = False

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
        """Return combined WebServer + TLS + ACME status without exposing secret tokens."""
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
        return {
            "enabled": bool(cfg.get("web_ui", True)),
            "native_c": mod is not None,
            "web": web_st,
            "acme": acme_st,
            "config": {
                "web_ui": bool(cfg.get("web_ui", True)),
                "web_http_port": int(cfg.get("web_http_port", 80) or 80),
                "web_https": bool(cfg.get("web_https", False)),
                "web_https_port": int(cfg.get("web_https_port", 443) or 443),
                "web_redirect_https": bool(cfg.get("web_redirect_https", False)),
                "web_self_signed": bool(cfg.get("web_self_signed", True)),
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
