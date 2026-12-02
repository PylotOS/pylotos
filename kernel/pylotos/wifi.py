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
    """Manages ESP32 STA connection (DHCP/Static IPv4), first-boot Rescue AP, and scanning."""

    def __init__(self):
        self._wlan = None
        self._ap = None
        self._ap_active = False
        self._ap_ssid = ""
        self._connecting = False
        self._attempt_idx = 0
        self._attempt_start_ms = 0
        self._candidates = []
        self._target_ssid = ""
        self._ntp_synced = False
        self._power_save = False
        self._was_connected = False
        self._manual_disconnect = False
        self._last_reconnect_ms = 0
        self.last_error = ""
        self.last_status_code = 1000

    def _apply_ip_config(self, wlan):
        """Apply Static IPv4 or DHCP config from NVS before STA association."""
        if wlan is None or not hasattr(wlan, "ifconfig"):
            return
        mode = str(cfg.get("ip_mode", "dhcp") or "dhcp").strip().lower()
        if mode == "static":
            ip = str(cfg.get("ip_addr", "") or "").strip()
            mask = str(cfg.get("ip_mask", "255.255.255.0") or "255.255.255.0").strip()
            gw = str(cfg.get("ip_gw", "") or "").strip()
            dns = str(cfg.get("ip_dns1", "1.1.1.1") or "1.1.1.1").strip()
            if ip and mask and gw:
                try:
                    wlan.ifconfig((ip, mask, gw, dns or gw))
                except Exception as exc:
                    self.last_error = "Static IP err: {}".format(exc)
        else:
            try:
                wlan.ifconfig("dhcp")
            except Exception:
                pass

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

    def _build_ap_ssid(self):
        suffix = "0000"
        try:
            w = self._ensure_wlan()
            if w is not None and hasattr(w, "config"):
                mac = w.config("mac")
                if mac and len(mac) >= 6:
                    suffix = "{:02X}{:02X}".format(mac[4], mac[5])
        except Exception:
            pass
        return "PylotOS-Setup-" + suffix

    def has_saved_ssid(self):
        """Return True if either primary or backup Wi-Fi SSID is configured in NVS."""
        return bool(
            (cfg.get("wifi_ssid", "") or "").strip()
            or (cfg.get("wifi2_ssid", "") or "").strip()
        )

    def start_rescue_ap_if_unconfigured(self):
        """Start first-boot Rescue AP (`192.168.4.1`) ONLY when no Wi-Fi SSID is saved.

        Never triggers on transient router outages when credentials exist in NVS.
        """
        if self.has_saved_ssid() or not cfg.get("ap_setup_enabled", True):
            self.stop_rescue_ap()
            return False
        if self._ap_active:
            return True
        if network is None or not hasattr(network, "AP_IF"):
            return False
        try:
            if self._ap is None:
                self._ap = network.WLAN(network.AP_IF)
            self._ap.active(True)
            ssid = self._build_ap_ssid()
            try:
                self._ap.config(essid=ssid, authmode=0)
            except Exception:
                try:
                    self._ap.config(ssid=ssid)
                except Exception:
                    pass
            try:
                self._ap.ifconfig(("192.168.4.1", "255.255.255.0", "192.168.4.1", "192.168.4.1"))
            except Exception:
                pass
            self._ap_ssid = ssid
            self._ap_active = True
            print("[wifi] First-boot Rescue AP '{}' active at http://192.168.4.1:8080".format(ssid))
            return True
        except Exception as exc:
            self.last_error = "AP err: {}".format(exc)
            return False

    def stop_rescue_ap(self):
        """Disable the first-boot Rescue AP when Wi-Fi STA credentials are configured."""
        self._ap_active = False
        self._ap_ssid = ""
        if self._ap is not None:
            try:
                self._ap.active(False)
            except Exception:
                pass

    def is_ap_active(self):
        return bool(self._ap_active)

    def is_connected(self):
        """Return True when STA interface has an active IPv4 lease."""
        if self._wlan is None:
            return False
        try:
            return bool(self._wlan.active() and self._wlan.isconnected())
        except Exception:
            return False

    def has_network(self):
        """Return True if either STA Wi-Fi is connected OR first-boot Rescue AP is active."""
        return self.is_connected() or self.is_ap_active()

    def status(self):
        """Return a structured snapshot of Wi-Fi state, SSID, IP, RSSI, Rescue AP, and error."""
        w = self._wlan
        ap_ip = "192.168.4.1" if self._ap_active else ""
        if w is None or not w.active():
            return {
                "active": self._ap_active,
                "connected": False,
                "connecting": False,
                "ssid": self._ap_ssid if self._ap_active else self._target_ssid,
                "ip": ap_ip,
                "mask": "255.255.255.0" if self._ap_active else "",
                "gw": ap_ip,
                "dns": ap_ip,
                "ip_mode": cfg.get("ip_mode", "dhcp"),
                "ap_active": self._ap_active,
                "ap_ssid": self._ap_ssid,
                "ap_ip": ap_ip,
                "rssi": 0,
                "status_code": self.last_status_code,
                "error": self.last_error,
            }
        conn = False
        ip = ""
        mask = ""
        gw = ""
        dns = ""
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
                ifc = w.ifconfig()
                ip = ifc[0] if len(ifc) > 0 else ""
                mask = ifc[1] if len(ifc) > 1 else ""
                gw = ifc[2] if len(ifc) > 2 else ""
                dns = ifc[3] if len(ifc) > 3 else ""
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
            "ssid": ssid if (conn or not self._ap_active) else self._ap_ssid,
            "ip": ip or ap_ip,
            "mask": mask or ("255.255.255.0" if self._ap_active else ""),
            "gw": gw or ap_ip,
            "dns": dns or ap_ip,
            "ip_mode": cfg.get("ip_mode", "dhcp"),
            "ap_active": self._ap_active,
            "ap_ssid": self._ap_ssid,
            "ap_ip": ap_ip,
            "rssi": rssi,
            "status_code": st_code,
            "error": self.last_error,
        }

    def start_auto_connect(self):
        """Begin non-blocking connection to configured primary/backup Wi-Fi, or Rescue AP if unset."""
        if not self.has_saved_ssid():
            self.start_rescue_ap_if_unconfigured()
            return False
        self.stop_rescue_ap()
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

        self._manual_disconnect = False
        w = self._ensure_wlan()
        if w is None:
            return False
        self._apply_ip_config(w)
        if w.isconnected():
            self._connecting = False
            self._was_connected = True
            if not self._power_save:
                self.set_power_save(False)
            return True

        self._candidates = cands
        self._attempt_idx = 0
        return self._kick_candidate()

    def connect(self, ssid, password="", persist_primary=False):
        """Start connecting to an explicit `(ssid, password)` pair."""
        ssid = (ssid or "").strip()
        if not ssid:
            return False
        self.stop_rescue_ap()
        self._manual_disconnect = False
        if persist_primary:
            cfg.update({"wifi_ssid": ssid, "wifi_pass": password, "wifi_auto": True})
        w = self._ensure_wlan()
        if w is None:
            return False
        self._apply_ip_config(w)
        self._candidates = [(ssid, password)]
        self._attempt_idx = 0
        return self._kick_candidate()

    def disconnect(self):
        """Disconnect the STA interface and stop auto-retry."""
        self._connecting = False
        self._was_connected = False
        self._manual_disconnect = True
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

        self._apply_ip_config(w)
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
        """Advance non-blocking connection state machine and recover post-boot drops."""
        if self._wlan is None:
            return
        if not self._connecting:
            if self.is_connected():
                self._was_connected = True
                return
            if (
                self._was_connected
                and not self._manual_disconnect
                and cfg.get("wifi_auto", True)
                and self.has_saved_ssid()
            ):
                now = _ticks_ms()
                if self._last_reconnect_ms == 0 or _ticks_diff(now, self._last_reconnect_ms) >= 15000:
                    self._last_reconnect_ms = now
                    print("[wifi] Link dropped; reconnecting...")
                    self.start_auto_connect()
            return
        if self.is_connected():
            self._connecting = False
            self._was_connected = True
            self._manual_disconnect = False
            self.last_error = ""
            # Re-enforce PM_NONE after STA association so ESP-IDF does not revert to modem-sleep
            if not self._power_save:
                self.set_power_save(False)
            self.stop_rescue_ap()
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

    def sync_ntp(self, force=False):
        """Synchronize UTC clock using configured `ntp_server`."""
        if self._ntp_synced and not force:
            return True
        try:
            import ntptime  # type: ignore

            srv = str(cfg.get("ntp_server", "pool.ntp.org") or "pool.ntp.org").strip()
            if srv and hasattr(ntptime, "host"):
                ntptime.host = srv
            ntptime.settime()
            self._ntp_synced = True
            try:
                from pylotos import rtc

                rtc.sync_to_hw_rtc()
            except Exception:
                pass
            return True
        except Exception:
            return False

    def _sync_ntp_once(self):
        if not self._ntp_synced:
            self.sync_ntp(force=False)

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

    def set_power_save(self, enable):
        """Toggle Wi-Fi STA modem-sleep (`PM_PERFORMANCE` vs `PM_NONE`) without dropping beacons."""
        self._power_save = bool(enable)
        if self._wlan is None or not self.is_connected():
            return False
        try:
            if enable:
                # Prefer PM_PERFORMANCE (WIFI_PS_MIN_MODEM) over PM_POWERSAVE (WIFI_PS_MAX_MODEM)
                # so the STA still wakes on every DTIM beacon and stays reachable to LAN ARP/ping.
                mode = getattr(
                    self._wlan,
                    "PM_PERFORMANCE",
                    getattr(self._wlan, "PM_POWERSAVE", 1),
                )
            else:
                mode = getattr(self._wlan, "PM_NONE", 0)
            self._wlan.config(pm=mode)
            return True
        except Exception:
            return False


wifi = WifiManager()
