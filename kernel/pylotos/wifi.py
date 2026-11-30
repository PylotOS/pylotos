"""Non-blocking Wi-Fi station manager with primary + backup SSID failover (`pylotos.wifi`).

Tuned for reliable 2.4 GHz association across all 12 M5Stack ESP32 / ESP32-S3 /
ESP32-C6 boards (including Cardputer ADV's compact M5Stamp-S3A antenna):
- Disables modem sleep (`PM_NONE`) and uses clean `15.0 dBm` TX headroom on S3
  to avoid RF rail dips during WPA2/WPA3 handshake and DHCP.
- Avoids racy `disconnect()` right before first `connect()` while cleanly pausing
  any in-flight connection before `scan()`.
- Decodes ESP-IDF disconnect reason codes into clear messages shown in both
  on-device Settings and the USB `pylot>` TTY log.
"""

import time

try:
    import network  # type: ignore
except ImportError:
    network = None

import hal

from pylotos.config import cfg

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
_ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)
_sleep_ms = getattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000.0))

# ESP-IDF `wifi_err_reason_t` / MicroPython `STAT_*` human-readable diagnostics
_STATUS_LABELS = {
    1000: "Idle",
    1001: "Connecting",
    1010: "Connected",
    2: "Auth Expired",
    15: "4-Way Timeout",
    23: "Auth Failed",
    200: "Beacon Timeout",
    201: "No AP (2.4GHz?)",
    202: "Wrong Pass",
    203: "Assoc Failed",
    204: "Handshake Err",
    205: "Conn Failed",
    210: "No AP (Sec)",
    211: "No AP (Auth)",
    212: "No AP (RSSI)",
}


def decode_status_code(code):
    """Map an ESP-IDF / MicroPython `WLAN.status()` integer to a concise label."""
    if code is None:
        return ""
    return _STATUS_LABELS.get(int(code), "Err {}".format(code))


class WifiManager:
    """Manages ESP32 STA connection, primary/secondary SSID failover, and scanning."""

    def __init__(self):
        self._wlan = None
        self._connecting = False
        self._attempt_idx = 0
        self._attempt_start_ms = 0
        self._candidates = []
        self._target_ssid = ""
        self._ntp_synced = False
        self.last_error = ""
        self.last_status_code = 1000

    def _ensure_wlan(self):
        if network is None:
            return None
        if self._wlan is None:
            self._wlan = network.WLAN(network.STA_IF)
        if not self._wlan.active():
            hn = cfg.get("hostname", "")
            if hn and hasattr(network, "hostname"):
                try:
                    network.hostname(hn)
                except Exception:
                    pass
            self._wlan.active(True)
            # Tune ESP32-S3 / Stamp-S3A RF & power save for reliable association
            try:
                if hasattr(self._wlan, "PM_NONE"):
                    self._wlan.config(pm=self._wlan.PM_NONE)
            except Exception:
                pass
            try:
                self._wlan.config(reconnects=5)
            except Exception:
                pass
            try:
                chip = hal.board_info().get("chip", "")
                if chip == "esp32s3":
                    self._wlan.config(txpower=15.0)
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
        """Return a structured snapshot of Wi-Fi state, SSID, IP, RSSI, and error."""
        w = self._wlan
        if w is None or not w.active():
            return {
                "active": False,
                "connected": False,
                "connecting": False,
                "ssid": self._target_ssid,
                "ip": "",
                "rssi": 0,
                "status_code": self.last_status_code,
                "error": self.last_error,
            }
        conn = False
        ip = ""
        ssid = self._target_ssid
        rssi = 0
        st_code = self.last_status_code
        try:
            st_code = int(w.status())
            self.last_status_code = st_code
        except Exception:
            pass
        try:
            conn = bool(w.isconnected())
            if conn:
                ip = w.ifconfig()[0]
                try:
                    s_live = w.config("ssid")
                    if s_live:
                        ssid = str(s_live)
                except Exception:
                    pass
                try:
                    rssi = int(w.status("rssi") or 0)
                except Exception:
                    pass
                self.last_error = ""
        except Exception:
            pass
        return {
            "active": True,
            "connected": conn,
            "connecting": self._connecting and not conn,
            "ssid": ssid,
            "ip": ip,
            "rssi": rssi,
            "status_code": st_code,
            "error": self.last_error,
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
        self._target_ssid = ssid
        self.last_error = ""

        # Only call disconnect if currently connected or mid-association; wait briefly
        # so the async WIFI_EVENT_STA_DISCONNECTED never races with the new connect().
        try:
            st = int(w.status())
            if w.isconnected() or st == 1001:
                w.disconnect()
                _sleep_ms(120)
        except Exception:
            pass

        try:
            print("[wifi] Connecting to '{}'...".format(ssid))
            if pw:
                w.connect(ssid, pw)
            else:
                w.connect(ssid)
            self._connecting = True
            self._attempt_start_ms = _ticks_ms()
            return True
        except Exception as exc:
            self.last_error = str(exc)
            print("[wifi] connect() error: {}".format(self.last_error))
            self._connecting = False
            return False

    def poll(self):
        """Advance non-blocking connection state machine (call from asyncio loop)."""
        if not self._connecting or self._wlan is None:
            return
        if self.is_connected():
            self._connecting = False
            self.last_error = ""
            st = self.status()
            print("[wifi] Connected to '{}' IP={} ({} dBm)".format(
                st["ssid"], st["ip"], st["rssi"]
            ))
            self._sync_ntp_once()
            return

        # Inspect real ESP-IDF status reason for immediate failure feedback
        st_code = 1001
        try:
            st_code = int(self._wlan.status())
            self.last_status_code = st_code
        except Exception:
            pass

        elapsed = _ticks_diff(_ticks_ms(), self._attempt_start_ms)
        terminal_fail = st_code not in (1000, 1001, 1010) and elapsed > 4000
        timed_out = elapsed > 20000

        if terminal_fail or timed_out:
            reason = decode_status_code(st_code) if terminal_fail else "Timeout"
            self.last_error = reason
            print("[wifi] '{}' failed: {} (code={})".format(self._target_ssid, reason, st_code))
            self._attempt_idx += 1
            if self._attempt_idx < len(self._candidates):
                self._kick_candidate()
            else:
                self._connecting = False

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
        # ESP-IDF rejects scan() while an STA association attempt is actively running
        was_connecting = self._connecting
        if was_connecting:
            try:
                w.disconnect()
                self._connecting = False
                _sleep_ms(120)
            except Exception:
                pass
        try:
            raw = w.scan()
        except Exception as exc:
            print("[wifi] scan error:", exc)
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
