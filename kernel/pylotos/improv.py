"""Improv Wi-Fi Provisioning Protocol over USB Serial & BLE GATT (`pylotos.improv`).

Implements the open Improv Wi-Fi specification (https://www.improv-wifi.com/):
- **Improv Serial v1 (`IMPROV\\x01...`):** Seamless zero-conflict framing alongside the
  `pylot>` USB CLI so browsers (WebSerial / ESP Web Tools) can provision Wi-Fi without
  flashing or manual AT commands.
- **Improv BLE GATT:** Standard `00467768-6228-2272-4663-277478268000` service using
  MicroPython's NimBLE `bluetooth.BLE` stack across ESP32, ESP32-S3, ESP32-C3, and ESP32-C6.
"""

import hal

from pylotos.config import cfg
from pylotos.wifi import wifi

try:
    import bluetooth  # type: ignore
except ImportError:
    bluetooth = None

IMPROV_HEADER = b"IMPROV"
IMPROV_VERSION = 0x01

TYPE_CURRENT_STATE = 0x01
TYPE_ERROR_STATE = 0x02
TYPE_RPC_COMMAND = 0x03
TYPE_RPC_RESULT = 0x04

STATE_READY = 0x01
STATE_AUTHORIZED = 0x02
STATE_PROVISIONING = 0x03
STATE_PROVISIONED = 0x04

ERR_NONE = 0x00
ERR_INVALID_RPC = 0x01
ERR_UNKNOWN_RPC = 0x02
ERR_UNABLE_TO_CONNECT = 0x03
ERR_NOT_AUTHORIZED = 0x04
ERR_UNKNOWN = 0xFF

CMD_WIFI_SETTINGS = 0x01
CMD_GET_CURRENT_STATE = 0x02
CMD_GET_DEVICE_INFO = 0x03
CMD_GET_WIFI_NETWORKS = 0x04

_UUID_PFX = "00467768-6228-2272-4663-27747826800"
BLE_SERVICE_UUID = _UUID_PFX + "0"
BLE_CHAR_STATUS_UUID = _UUID_PFX + "1"
BLE_CHAR_ERROR_UUID = _UUID_PFX + "2"
BLE_CHAR_RPC_CMD_UUID = _UUID_PFX + "3"
BLE_CHAR_RPC_RES_UUID = _UUID_PFX + "4"
BLE_CHAR_CAPS_UUID = _UUID_PFX + "5"

_IRQ_CENTRAL_CONNECT = 1
_IRQ_CENTRAL_DISCONNECT = 2
_IRQ_GATTS_WRITE = 3


def _checksum(data):
    return sum(data) & 0xFF


def encode_serial_packet(pkt_type, payload=b""):
    """Encode a single Improv Serial v1 packet with header, version, length, and checksum."""
    body = bytes(payload)[:255]
    frame = IMPROV_HEADER + bytes((IMPROV_VERSION, int(pkt_type) & 0xFF, len(body))) + body
    return frame + bytes((_checksum(frame), 0x0A))


def decode_serial_packets(buf):
    """Extract all complete Improv Serial v1 packets from `buf`.

    Returns:
        tuple[list[tuple[int, bytes, bool]], bytes]:
            List of `(pkt_type, payload, checksum_ok)` and any incomplete trailing bytes.
    """
    raw = bytes(buf)
    packets = []
    pos = 0
    n = len(raw)
    while pos < n:
        idx = raw.find(IMPROV_HEADER, pos)
        if idx < 0:
            # Keep possible partial header suffix (up to 5 bytes)
            tail = raw[n - min(5, n - pos) :]
            for i in range(len(tail)):
                if IMPROV_HEADER.startswith(tail[i:]):
                    return (packets, tail)
            return (packets, b"")
        if idx + 10 > n:
            return (packets, raw[idx:])
        plen = raw[idx + 8]
        total_len = 10 + plen
        if idx + total_len > n:
            return (packets, raw[idx:])
        frame = raw[idx : idx + total_len]
        cs_ok = (raw[idx + 6] == IMPROV_VERSION) and (_checksum(frame[:-1]) == frame[-1])
        packets.append((raw[idx + 7], frame[9 : 9 + plen], cs_ok))
        pos = idx + total_len
        if pos < n and raw[pos] in (0x0A, 0x0D):
            pos += 1
    return (packets, b"")


def encode_rpc_strings(cmd, strings):
    """Encode an Improv RPC command/result payload: `[cmd, total_len, (len, utf8)...]`."""
    body = bytearray()
    for s in strings:
        enc = str(s or "").encode("utf-8")[:250]
        body.append(len(enc))
        body.extend(enc)
    return bytes((int(cmd) & 0xFF, len(body) & 0xFF)) + bytes(body)


def decode_rpc_strings(payload):
    """Decode an Improv RPC payload into `(cmd, list[str])` or `(None, [])` on error."""
    if not payload or len(payload) < 2:
        return (None, [])
    end = 2 + payload[1]
    if end > len(payload):
        return (None, [])
    strings = []
    idx = 2
    while idx < end:
        slen = payload[idx]
        idx += 1
        if idx + slen > end:
            return (None, [])
        strings.append(payload[idx : idx + slen].decode("utf-8", "ignore"))
        idx += slen
    return (payload[0], strings)


class ImprovHandler:
    """Transport-agnostic Improv Wi-Fi command processor shared by Serial and BLE."""

    def __init__(self, wifi_mgr=None, cfg_store=None):
        self.wifi = wifi_mgr or wifi
        self.cfg = cfg_store or cfg
        self.last_error = ERR_NONE
        self._state = None

    def current_state(self):
        """Return active Improv state (`STATE_PROVISIONED` if Wi-Fi connected, else `AUTHORIZED`)."""
        if self._state == STATE_PROVISIONING:
            return STATE_PROVISIONING
        return STATE_PROVISIONED if self.wifi.is_connected() else STATE_AUTHORIZED

    def device_info_strings(self):
        """Return standard 4-tuple `[firmware, version, chip, device_name]`."""
        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        return [
            "PylotOS",
            str(binfo.get("kernel_version", "0.1.0") or "0.1.0"),
            str(binfo.get("chip", "esp32") or "esp32").upper(),
            str(binfo.get("board_name", "PylotOS") or "PylotOS"),
        ]

    def _provision_redirect_url(self):
        ip = self.wifi.status().get("ip", "")
        port = int(self.cfg.get("admin_http_port", 8080) or 8080)
        host = ip or (str(self.cfg.get("hostname", "pylotos") or "pylotos") + ".local")
        return "http://{}:{}/".format(host, port)

    def handle_rpc(self, payload):
        """Process an Improv RPC command bytes payload.

        Returns:
            tuple[int, int, list[bytes]]: `(new_state, error_code, rpc_result_payloads)`.
        """
        cmd, args = decode_rpc_strings(payload)
        if cmd is None:
            self.last_error = ERR_INVALID_RPC
            return (self.current_state(), ERR_INVALID_RPC, [])

        self.last_error = ERR_NONE

        if cmd == CMD_GET_CURRENT_STATE:
            return (self.current_state(), ERR_NONE, [])

        if cmd == CMD_GET_DEVICE_INFO:
            return (self.current_state(), ERR_NONE, [encode_rpc_strings(cmd, self.device_info_strings())])

        if cmd == CMD_GET_WIFI_NETWORKS:
            results = []
            try:
                nets = self.wifi.scan() or ()
            except Exception:
                nets = ()
            for net in nets[:12]:
                if not isinstance(net, dict):
                    continue
                ssid = str(net.get("ssid", "") or "")
                if not ssid:
                    continue
                is_open = bool(net["open"]) if "open" in net else (int(net.get("authmode", 0) or 0) <= 0)
                results.append(encode_rpc_strings(cmd, [ssid, str(net.get("rssi", 0)), "NO" if is_open else "YES"]))
            # Empty result signals end of scan list per Improv specification
            results.append(encode_rpc_strings(cmd, []))
            return (self.current_state(), ERR_NONE, results)

        if cmd == CMD_WIFI_SETTINGS:
            if not args or not args[0].strip():
                self.last_error = ERR_INVALID_RPC
                return (self.current_state(), ERR_INVALID_RPC, [])
            ssid = args[0].strip()
            pwd = args[1] if len(args) > 1 else ""
            self._state = STATE_PROVISIONING
            try:
                self.cfg.set("wifi_ssid", ssid, save=False)
                self.cfg.set("wifi_pass", pwd, save=True)
                if hasattr(self.wifi, "stop_rescue_ap"):
                    self.wifi.stop_rescue_ap()
                if hasattr(self.wifi, "connect"):
                    self.wifi.connect(ssid, pwd)
                elif hasattr(self.wifi, "start_auto_connect"):
                    self.wifi.start_auto_connect()
            except Exception:
                self._state = None
                self.last_error = ERR_UNABLE_TO_CONNECT
                return (STATE_AUTHORIZED, ERR_UNABLE_TO_CONNECT, [])
            self._state = None
            return (STATE_PROVISIONED, ERR_NONE, [encode_rpc_strings(cmd, [self._provision_redirect_url()])])

        self.last_error = ERR_UNKNOWN_RPC
        return (self.current_state(), ERR_UNKNOWN_RPC, [])

    def process_serial_bytes(self, raw_bytes, write_fn):
        """Decode and handle one or more Improv Serial v1 packets, emitting responses via `write_fn`."""
        packets, remainder = decode_serial_packets(raw_bytes)
        for pkt_type, payload, cs_ok in packets:
            if not cs_ok:
                write_fn(encode_serial_packet(TYPE_ERROR_STATE, bytes((ERR_INVALID_RPC,))))
                continue
            if pkt_type == TYPE_RPC_COMMAND:
                state, err, results = self.handle_rpc(payload)
                write_fn(encode_serial_packet(TYPE_ERROR_STATE, bytes((err,))))
                write_fn(encode_serial_packet(TYPE_CURRENT_STATE, bytes((state,))))
                for res in results:
                    write_fn(encode_serial_packet(TYPE_RPC_RESULT, res))
            else:
                write_fn(encode_serial_packet(TYPE_CURRENT_STATE, bytes((self.current_state(),))))
        return remainder


def _build_ble_adv_payload(name, service_uuid_bytes=None):
    """Build a compact BLE Legacy Advertising payload (flags + complete local name)."""
    # Flags: LE General Discoverable + BR/EDR Not Supported
    adv = bytearray(b"\x02\x01\x06")
    if name:
        nb = str(name).encode("utf-8")[:18]
        adv.append(len(nb) + 1)
        adv.append(0x09)
        adv.extend(nb)
    if service_uuid_bytes and len(adv) + len(service_uuid_bytes) + 2 <= 31:
        adv.append(len(service_uuid_bytes) + 1)
        adv.append(0x07)
        adv.extend(service_uuid_bytes)
    return bytes(adv)


class ImprovBleService:
    """Improv Wi-Fi BLE GATT service backed by MicroPython NimBLE (`bluetooth.BLE`)."""

    def __init__(self, handler=None):
        self.handler = handler or improv_handler
        self._ble = None
        self._running = False
        self._conn_handle = None
        self._handles = ()

    @property
    def is_running(self):
        return self._running

    def _advertise(self, ble, device_name=None):
        name = device_name or (cfg.get("hostname", "PylotOS") or "PylotOS")
        ble.gap_advertise(250000, adv_data=_build_ble_adv_payload(name))

    def start(self, device_name=None):
        """Activate NimBLE GATT server and advertise the Improv Wi-Fi service."""
        if self._running:
            return True
        if bluetooth is None or (hasattr(hal, "has_cap") and not hal.has_cap("ble")):
            return False
        try:
            ble = bluetooth.BLE()
            ble.active(True)
            ble.irq(self._on_irq)
            rn = bluetooth.FLAG_READ | bluetooth.FLAG_NOTIFY
            chars = []
            for uuid, flg in (
                (BLE_CHAR_STATUS_UUID, rn),
                (BLE_CHAR_ERROR_UUID, rn),
                (BLE_CHAR_RPC_CMD_UUID, bluetooth.FLAG_WRITE),
                (BLE_CHAR_RPC_RES_UUID, rn),
                (BLE_CHAR_CAPS_UUID, bluetooth.FLAG_READ),
            ):
                chars.append((bluetooth.UUID(uuid), flg))
            ((h_st, h_err, h_cmd, h_res, h_cap),) = ble.gatts_register_services(
                ((bluetooth.UUID(BLE_SERVICE_UUID), tuple(chars)),)
            )
            self._handles = (h_st, h_err, h_cmd, h_res, h_cap)
            ble.gatts_write(h_st, bytes((self.handler.current_state(),)))
            ble.gatts_write(h_err, bytes((ERR_NONE,)))
            ble.gatts_write(h_cap, b"\x01")  # Identify capability
            self._advertise(ble, device_name)
            self._ble = ble
            self._running = True
            return True
        except Exception:
            self._running = False
            return False

    def stop(self):
        """Stop Improv BLE advertising and deactivate NimBLE to save RAM/power."""
        self._running = False
        self._conn_handle = None
        if self._ble is not None:
            try:
                self._ble.gap_advertise(None)
                self._ble.active(False)
            except Exception:
                pass
            self._ble = None

    def _notify(self, handle, data):
        if self._ble is None:
            return
        try:
            self._ble.gatts_write(handle, data)
            if self._conn_handle is not None:
                self._ble.gatts_notify(self._conn_handle, handle, data)
        except Exception:
            pass

    def _on_irq(self, event, data):
        if event == _IRQ_CENTRAL_CONNECT:
            self._conn_handle = data[0]
        elif event == _IRQ_CENTRAL_DISCONNECT:
            self._conn_handle = None
            if self._running and self._ble is not None:
                try:
                    self._advertise(self._ble)
                except Exception:
                    pass
        elif event == _IRQ_GATTS_WRITE and len(self._handles) == 5:
            h_st, h_err, h_cmd, h_res, _h_cap = self._handles
            if data[1] == h_cmd and self._ble is not None:
                state, err, results = self.handler.handle_rpc(self._ble.gatts_read(h_cmd))
                self._notify(h_err, bytes((err,)))
                self._notify(h_st, bytes((state,)))
                for res in results:
                    self._notify(h_res, res)


improv_handler = ImprovHandler()
improv_ble = ImprovBleService(improv_handler)
