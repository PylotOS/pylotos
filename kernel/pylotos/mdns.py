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


def sanitize_hostname(raw):
    """Normalize a hostname into a valid RFC-1123 lowercase mDNS label (max 63 chars)."""
    text = str(raw or "").strip().lower()
    if text.endswith(".local"):
        text = text[:-6]
    out = []
    prev_dash = False
    for ch in text:
        code = ord(ch)
        is_alnum = (48 <= code <= 57) or (97 <= code <= 122)
        if is_alnum:
            out.append(ch)
            prev_dash = False
        elif ch in ("-", "_", " ", ".") and out and not prev_dash:
            out.append("-")
            prev_dash = True
    while out and out[-1] == "-":
        out.pop()
    label = "".join(out)[:63]
    while label.endswith("-"):
        label = label[:-1]
    return label or "pylotos"


def build_services():
    """Return active Zeroconf service tuples `(svc_type, proto, port, txt_pairs)`."""
    binfo = hal.board_info() if hasattr(hal, "board_info") else {}
    board_id = str(binfo.get("board_id", "esp32") or "esp32")
    chip = str(binfo.get("chip", "esp32") or "esp32")
    version = str(binfo.get("kernel_version", "0.1.0") or "0.1.0")

    svcs = []
    if cfg.get("lan_ota", True):
        svcs.append(
            (
                "_pylotos",
                "_tcp",
                8266,
                (
                    ("board", board_id),
                    ("chip", chip),
                    ("ver", version),
                    ("path", "/api/ota/info"),
                ),
            )
        )

    web_ui = bool(cfg.get("web_ui", True))
    admin_en = bool(cfg.get("admin_enabled", True))
    if web_ui:
        web_port = int(cfg.get("web_http_port", 80) or 80)
        svcs.append(("_http", "_tcp", web_port, (("role", "app"), ("board", board_id))))
    elif admin_en:
        adm_port = int(cfg.get("admin_http_port", 8080) or 8080)
        svcs.append(("_http", "_tcp", adm_port, (("role", "admin"), ("board", board_id))))

    if admin_en:
        adm_port = int(cfg.get("admin_http_port", 8080) or 8080)
        svcs.append(
            (
                "_pylotos-admin",
                "_tcp",
                adm_port,
                (("board", board_id), ("ver", version), ("path", "/")),
            )
        )

    if bool(cfg.get("web_https", False) or cfg.get("acme_enabled", False)):
        https_port = int(cfg.get("web_https_port", 443) or 443)
        svcs.append(("_https", "_tcp", https_port, (("role", "app"), ("board", board_id))))
    elif admin_en and bool(cfg.get("admin_https", False)):
        adm_https = int(cfg.get("admin_https_port", 8443) or 8443)
        svcs.append(("_https", "_tcp", adm_https, (("role", "admin"), ("board", board_id))))

    if cfg.get("ssh_enabled", False):
        ssh_port = int(cfg.get("ssh_port", 22) or 22)
        svcs.append(
            (
                "_ssh",
                "_tcp",
                ssh_port,
                (("board", board_id), ("user", str(cfg.get("ssh_user", "admin") or "admin"))),
            )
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

    @property
    def fqdn(self):
        hn = self.hostname or sanitize_hostname(cfg.get("hostname", ""))
        return hn + ".local"

    def sync(self, force=False):
        """Start or update mDNS records when Wi-Fi STA is connected; stop when offline."""
        if not wifi.is_connected():
            if self.active:
                self.stop()
            return False

        hn = sanitize_hostname(cfg.get("hostname", ""))
        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        board_name = str(binfo.get("board_name", "") or hn)
        instance = "PylotOS ({})".format(board_name)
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
        return {
            "active": bool(self.active),
            "hostname": self.hostname or sanitize_hostname(cfg.get("hostname", "")),
            "fqdn": self.fqdn,
            "instance": self.instance,
            "services": [
                {
                    "type": s[0] + "." + s[1],
                    "port": int(s[2]),
                    "txt": {k: v for k, v in s[3]},
                }
                for s in self.services
            ],
        }


mdns = MdnsService()
