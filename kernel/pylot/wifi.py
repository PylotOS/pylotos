"""Non-blocking Wi-Fi station manager with primary + backup SSID fallback (`pylot.wifi`)."""

import time

try:
    import network  # type: ignore
except ImportError:
    network = None

from pylot.config import cfg

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
_ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)


class WifiManager:
    """Manages ESP32 STA connection, primary/secondary SSID failover, and scanning."""

    def __init__(self):
        self._wlan = None
        self._connecting = False
        self._attempt_idx = 0
        self._attempt_start_ms = 0
        self._candidates = []
        self._ntp_synced = False
        self.last_error = ""

    def _ensure_wlan(self):
        if network is None:
            return None
        if self._wlan is None:
            self._wlan = network.WLAN(network.STA_IF)
        if not self._wlan.active():
            self._wlan.active(True)
            hn = cfg.get("hostname", "")
            if hn:
                try:
                    self._wlan.config(hostname=hn)
                except Exception:
                    pass
        return self._wlan

    def is_connected(self):
        """Return True when STA interface has an active IPv4 lease."""
        if self._wlan is None:
            return False
        try:
            return bool(self._wlan.active() and self._wlan.isconnected())
        except Exception:
            return False

    def status(self):
        """Return a structured snapshot of Wi-Fi state, SSID, IP, and RSSI."""
        w = self._wlan
        if w is None or not w.active():
            return {
                "active": False,
                "connected": False,
                "connecting": False,
                "ssid": "",
                "ip": "",
                "rssi": 0,
            }
        conn = False
        ip = ""
        ssid = ""
        rssi = 0
        try:
            conn = bool(w.isconnected())
            if conn:
                ip = w.ifconfig()[0]
                ssid = str(w.config("ssid") or "")
                rssi = int(w.status("rssi") or 0)
        except Exception:
            pass
        return {
            "active": True,
            "connected": conn,
            "connecting": self._connecting and not conn,
            "ssid": ssid,
            "ip": ip,
            "rssi": rssi,
        }

    def start_auto_connect(self):
        """Begin non-blocking connection to configured primary or backup Wi-Fi."""
        if not cfg.get("wifi_auto", True):
            return False
        cands = []
        s1 = cfg.get("wifi_ssid", "").strip()
        if s1:
            cands.append((s1, cfg.get("wifi_pass", "")))
        s2 = cfg.get("wifi2_ssid", "").strip()
        if s2 and s2 != s1:
            cands.append((s2, cfg.get("wifi2_pass", "")))
        if not cands:
            return False

        w = self._ensure_wlan()
        if w is None:
            return False
        if w.isconnected():
            self._connecting = False
            return True

        self._candidates = cands
        self._attempt_idx = 0
        return self._kick_candidate()

    def connect(self, ssid, password="", persist_primary=False):
        """Start connecting to an explicit `(ssid, password)` pair."""
        ssid = (ssid or "").strip()
        if not ssid:
            return False
        if persist_primary:
            cfg.update({"wifi_ssid": ssid, "wifi_pass": password, "wifi_auto": True})
        w = self._ensure_wlan()
        if w is None:
            return False
        try:
            if w.isconnected():
                w.disconnect()
        except Exception:
            pass
        self._candidates = [(ssid, password)]
        self._attempt_idx = 0
        return self._kick_candidate()

    def disconnect(self):
        """Disconnect the STA interface and stop auto-retry."""
        self._connecting = False
        if self._wlan is not None:
            try:
                self._wlan.disconnect()
            except Exception:
                pass

    def _kick_candidate(self):
        w = self._ensure_wlan()
        if w is None or self._attempt_idx >= len(self._candidates):
            self._connecting = False
            return False
        ssid, pw = self._candidates[self._attempt_idx]
        try:
            w.disconnect()
        except Exception:
            pass
        try:
            w.connect(ssid, pw)
            self._connecting = True
            self._attempt_start_ms = _ticks_ms()
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc)
            self._connecting = False
            return False

    def poll(self):
        """Advance non-blocking connection state machine (call from asyncio loop)."""
        if not self._connecting or self._wlan is None:
            return
        if self.is_connected():
            self._connecting = False
            self._sync_ntp_once()
            return
        elapsed = _ticks_diff(_ticks_ms(), self._attempt_start_ms)
        if elapsed > 9000:
            self._attempt_idx += 1
            if self._attempt_idx < len(self._candidates):
                self._kick_candidate()
            else:
                self._connecting = False
                self.last_error = "timeout"

    def _sync_ntp_once(self):
        if self._ntp_synced:
            return
        self._ntp_synced = True
        try:
            import ntptime  # type: ignore

            ntptime.settime()
        except Exception:
            pass

    def scan(self):
        """Scan nearby 2.4 GHz Wi-Fi networks sorted strongest-first.

        Returns:
            list[dict]: Entries with `ssid`, `rssi`, `channel`, and `open`.
        """
        w = self._ensure_wlan()
        if w is None:
            return []
        try:
            raw = w.scan()
        except Exception:
            return []
        seen = {}
        for item in raw:
            try:
                ssid = item[0].decode("utf-8", "ignore").strip()
                if not ssid:
                    continue
                rssi = int(item[3])
                ch = int(item[2])
                auth = int(item[4])
                if ssid not in seen or rssi > seen[ssid]["rssi"]:
                    seen[ssid] = {
                        "ssid": ssid,
                        "rssi": rssi,
                        "channel": ch,
                        "open": auth == 0,
                    }
            except Exception:
                continue
        results = list(seen.values())
        results.sort(key=lambda x: x["rssi"], reverse=True)
        return results[:20]


wifi = WifiManager()
