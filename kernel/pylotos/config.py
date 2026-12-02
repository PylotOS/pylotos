"""Persistent NVS configuration store for PylotOS (`pylotos.config`).

Stores user and Web-Flasher pre-provisioned settings as a compact JSON string
in the ESP-IDF NVS `pylotos` namespace under key `"cfg"` (`NVS_TYPE_STR`).
Because both on-device `hal.nvs_get_str` / `hal.nvs_set_str` and the browser
Web Flasher (`website/nvs_gen.js` / `tools/provision.py`) use native ESP-IDF
NVS v2 `NVS_TYPE_STR` records at partition offset `0x9000`, settings configured
during browser flashing appear immediately on first boot.
"""

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import hal

NVS_NAMESPACE = "pylotos"
NVS_KEY = "cfg"

SCHEMA_VERSION = 1

DEFAULTS = {
    "ver": SCHEMA_VERSION,
    "hostname": "",
    "wifi_ssid": "",
    "wifi_pass": "",
    "wifi2_ssid": "",
    "wifi2_pass": "",
    "wifi_auto": True,
    "wifi_power_save": False,
    "tz": "UTC0",
    "brightness": 80,
    "sound": True,
    "sleep_sec": 120,
    "boot_mode": "launcher",  # "launcher" | "app" | "repl"
    "boot_app": "",
    "post_mode": "quick",     # "quick" | "full"
    "ota_repo": "PylotOS/pylotos",
    "ota_channel": "stable",  # "stable" | "beta" | "dev"
    "lan_ota": True,
    "ota_key": "",
    "gh_token": "",
    "git_sync_enabled": False,
    "git_sync_repo": "",
    "git_sync_ref": "main",
    "git_sync_subpath": "",
    "git_sync_app": "",
    "git_sync_interval_s": 300,
    "git_sync_on_boot": True,
    "git_sync_merge_cfg": True,
    "git_sync_auto_run": True,
    "web_ui": True,
    "web_http_port": 80,
    "web_https": False,
    "web_https_port": 443,
    "web_redirect_https": False,
    "web_self_signed": True,
    "acme_enabled": False,
    "acme_staging": False,
    "acme_domain": "",
    "acme_email": "",
    "acme_challenge": "dns-01",
    "acme_dns_provider": "duckdns",
    "acme_dns_token": "",
    "acme_dns_zone_id": "",
    "acme_dns_webhook": "",
    "ip_mode": "dhcp",         # "dhcp" | "static"
    "ip_addr": "",
    "ip_mask": "255.255.255.0",
    "ip_gw": "",
    "ip_dns1": "1.1.1.1",
    "ip_dns2": "8.8.8.8",
    "ntp_server": "pool.ntp.org",
    "ap_setup_enabled": True,
    "admin_enabled": True,
    "admin_http_port": 8080,
    "admin_https": False,
    "admin_https_port": 8443,
    "admin_redirect_https": False,
    "admin_pass": "",
    "ui_pin_lock": False,
    "ssh_enabled": False,
    "ssh_port": 22,
    "ssh_user": "admin",
    "ssh_pubkey": "",
    "charge_ma": 0,
    "theme": "dark",          # "dark" | "light" | "high_contrast"
    "apps_quota_kb": 0,       # 0 = unlimited (otherwise max KiB under /apps)
    "store_catalog_url": "https://pylotos.org/apps/apps-index.json",
    "rf_region": "EU868",     # "EU868" | "US915" | "AU915" | "AS923" | "EU433"
    "overlays": [],           # Persistent hardware overlay IDs
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_user": "",
    "mqtt_pass": "",
}

SECRET_KEYS = ("wifi_pass", "wifi2_pass", "ota_key", "admin_pass", "gh_token", "acme_dns_token", "mqtt_pass")


def _default_hostname():
    """Build a deterministic default hostname from the active board ID."""
    try:
        bid = hal.board_info().get("board_id", "esp32")
    except Exception:
        bid = "esp32"
    short = bid.replace("m5stack_", "").replace("_", "-")
    return "pylot-" + short


class ConfigStore:
    """In-memory + NVS-backed configuration dictionary with schema defaults."""

    def __init__(self):
        self._data = {}
        self.reload()

    def reload(self):
        """Reload configuration from ESP-IDF NVS, merging missing defaults."""
        merged = dict(DEFAULTS)
        merged["hostname"] = _default_hostname()
        raw = None
        if hasattr(hal, "nvs_get_str"):
            try:
                raw = hal.nvs_get_str(NVS_NAMESPACE, NVS_KEY)
            except Exception:
                raw = None
        if raw:
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    for k, v in loaded.items():
                        if k in merged and v is not None:
                            if k == "hostname" and not v:
                                continue
                            merged[k] = v
            except Exception:
                pass
        # Keep unified Admin Password / Fleet OTA Key synchronized
        if merged.get("admin_pass") and not merged.get("ota_key"):
            merged["ota_key"] = merged["admin_pass"]
        elif merged.get("ota_key") and not merged.get("admin_pass"):
            merged["admin_pass"] = merged["ota_key"]
        self._data = merged
        return self._data

    def get(self, key, default=None):
        """Return the active value for `key`."""
        return self._data.get(key, default)

    def effective_admin_pass(self):
        """Return the unified Admin Password / PIN (falling back to `ota_key`)."""
        return str(self._data.get("admin_pass") or self._data.get("ota_key") or "")

    def set(self, key, value, save=True):
        """Update `key` (coercing types to match schema defaults) and optionally commit."""
        if key in DEFAULTS:
            tmpl = DEFAULTS[key]
            if isinstance(tmpl, bool):
                if isinstance(value, str):
                    value = value.strip().lower() in ("1", "true", "yes", "on")
                else:
                    value = bool(value)
            elif isinstance(tmpl, int):
                value = int(value)
            elif isinstance(tmpl, str):
                value = str(value)
        self._data[key] = value
        if key == "admin_pass":
            self._data["ota_key"] = str(value)
        elif key == "ota_key":
            self._data["admin_pass"] = str(value)
        if key == "brightness" and hasattr(hal, "display_backlight"):
            try:
                b = max(5, min(100, int(value)))
                self._data[key] = b
                hal.display_backlight(b)
            except Exception:
                pass
        if key == "charge_ma" and hasattr(hal, "power_set_charge_ma") and int(value) > 0:
            try:
                hal.power_set_charge_ma(int(value))
            except Exception:
                pass
        if save:
            return self.save()
        return True

    def update(self, mapping, save=True):
        """Bulk-update multiple configuration keys and save once."""
        for k, v in mapping.items():
            self.set(k, v, save=False)
        return self.save() if save else True

    def save(self):
        """Serialize and commit the current configuration dictionary into NVS."""
        self._data["ver"] = SCHEMA_VERSION
        payload = json.dumps(self._data)
        if hasattr(hal, "nvs_set_str"):
            try:
                return bool(hal.nvs_set_str(NVS_NAMESPACE, NVS_KEY, payload))
            except Exception:
                return False
        return False

    def reset(self):
        """Erase persisted NVS settings and restore factory defaults."""
        if hasattr(hal, "nvs_erase"):
            try:
                hal.nvs_erase(NVS_NAMESPACE, NVS_KEY)
            except Exception:
                pass
        self.reload()
        if hasattr(hal, "display_backlight"):
            try:
                hal.display_backlight(self._data["brightness"])
            except Exception:
                pass
        return True

    def public_dict(self):
        """Return a copy of all settings with Wi-Fi passwords masked."""
        out = {}
        for k, v in self._data.items():
            if k in SECRET_KEYS:
                out[k] = "********" if v else ""
            else:
                out[k] = v
        return out

    def raw_dict(self):
        """Return a shallow copy of the full unmasked configuration dictionary."""
        return dict(self._data)


cfg = ConfigStore()
