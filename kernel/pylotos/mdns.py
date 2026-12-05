"""On-device mDNS / Zeroconf hostname & service advertisement (`pylotos.mdns`).

Bridges PylotOS network services to ESP-IDF's native C `espressif__mdns`
responder (reused with zero UDP `:5353` socket conflict via `hal.mdns_start` /
`hal.mdns_stop`) so every board is discoverable on the LAN as:
- `<hostname>.local` (RFC 6762)
- `_pylotos._tcp` (`:8266` REST / LAN OTA API with board/chip/version TXT)
- `_http._tcp` / `_https._tcp` (Core 0 App Web UI & Control Center Admin)
- `_pylotos-admin._tcp` (`:8080`/`:8443` Control Center Web Admin)
- `_ssh._tcp` (`:22` Native C SSHv2 TUI)
"""

try:
    import network  # type: ignore
except ImportError:
    network = None

import hal

from pylotos.config import cfg
from pylotos.wifi import wifi


def _cfg_port(key, default):
    return int(cfg.get(key, default) or default)


def sanitize_hostname(raw):
    """Normalize a hostname into a valid RFC-1123 lowercase mDNS label (max 63 chars)."""
    text = str(raw or "").strip().lower()
    if text.endswith(".local"):
        text = text[:-6]
    out = []
    prev_dash = False
    for ch in text:
        code = ord(ch)
        if (48 <= code <= 57) or (97 <= code <= 122):
            out.append(ch)
            prev_dash = False
        elif ch in "-_ ." and out and not prev_dash:
            out.append("-")
            prev_dash = True
    return "".join(out)[:63].rstrip("-") or "pylotos"


def build_services():
    """Return active Zeroconf service tuples `(svc_type, proto, port, txt_pairs)`."""
    binfo = hal.board_info() if hasattr(hal, "board_info") else {}
    board_id = str(binfo.get("board_id", "esp32") or "esp32")
    chip = str(binfo.get("chip", "esp32") or "esp32")
    version = str(binfo.get("kernel_version", "0.1.0") or "0.1.0")

    svcs = []
    if cfg.get("lan_ota", True):
        svcs.append(
            ("_pylotos", "_tcp", 8266, (("board", board_id), ("chip", chip), ("ver", version), ("path", "/api/ota/info")))
        )

    web_ui = bool(cfg.get("web_ui", True))
    admin_en = bool(cfg.get("admin_enabled", True))
    adm_port = _cfg_port("admin_http_port", 8080)
    if web_ui:
        svcs.append(("_http", "_tcp", _cfg_port("web_http_port", 80), (("role", "app"), ("board", board_id))))
    elif admin_en:
        svcs.append(("_http", "_tcp", adm_port, (("role", "admin"), ("board", board_id))))

    if admin_en:
        svcs.append(("_pylotos-admin", "_tcp", adm_port, (("board", board_id), ("ver", version), ("path", "/"))))

    if cfg.get("web_https", False) or cfg.get("acme_enabled", False):
        svcs.append(("_https", "_tcp", _cfg_port("web_https_port", 443), (("role", "app"), ("board", board_id))))
    elif admin_en and cfg.get("admin_https", False):
        svcs.append(("_https", "_tcp", _cfg_port("admin_https_port", 8443), (("role", "admin"), ("board", board_id))))

    if cfg.get("ssh_enabled", False):
        svcs.append(
            ("_ssh", "_tcp", _cfg_port("ssh_port", 22), (("board", board_id), ("user", str(cfg.get("ssh_user", "admin") or "admin"))))
        )

    return tuple(svcs)


class MdnsService:
    """Idempotent controller syncing hostname and DNS-SD records with native C mDNS."""

    def __init__(self):
        self.active = False
        self.hostname = ""
        self.instance = ""
        self.services = ()
        self._sig = None

    def _cur_hostname(self):
        return self.hostname or sanitize_hostname(cfg.get("hostname", ""))

    @property
    def fqdn(self):
        return self._cur_hostname() + ".local"

    def sync(self, force=False):
        """Start or update mDNS records when Wi-Fi STA is connected; stop when offline."""
        if not wifi.is_connected():
            if self.active:
                self.stop()
            return False

        hn = sanitize_hostname(cfg.get("hostname", ""))
        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        instance = "PylotOS ({})".format(str(binfo.get("board_name", "") or hn))
        svcs = build_services()
        sig = (hn, instance, svcs)
        if not force and self.active and self._sig == sig:
            return True

        if network is not None and hasattr(network, "hostname"):
            try:
                network.hostname(hn)
            except Exception:
                pass

        ok = True
        if hasattr(hal, "mdns_start"):
            try:
                ok = bool(hal.mdns_start(hn, instance, svcs))
            except Exception:
                ok = False

        self.hostname = hn
        self.instance = instance
        self.services = svcs
        self.active = ok
        self._sig = sig if ok else None
        return ok

    def stop(self):
        """Remove advertised DNS-SD service records cleanly."""
        if hasattr(hal, "mdns_stop"):
            try:
                hal.mdns_stop()
            except Exception:
                pass
        self.active = False
        self._sig = None
        return True

    def status(self):
        """Return a JSON-serializable snapshot of mDNS responder state and records."""
        svc_list = []
        for s in self.services:
            txt = {}
            for k, v in s[3]:
                txt[k] = v
            svc_list.append({"type": s[0] + "." + s[1], "port": int(s[2]), "txt": txt})
        hn = self._cur_hostname()
        return {
            "active": bool(self.active),
            "hostname": hn,
            "fqdn": hn + ".local",
            "instance": self.instance,
            "services": svc_list,
        }


mdns = MdnsService()
