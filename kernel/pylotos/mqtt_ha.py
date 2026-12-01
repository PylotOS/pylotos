"""Lightweight Zero-Dependency Async MQTT 3.1.1 + Home Assistant Auto-Discovery Service.

Publishes `homeassistant/sensor/pylotos_<node>/*/config` discovery descriptors generated
from `hal.describe()`, forwards OS Event Bus (`pylotos.events`) telemetry, and validates
incoming MQTT command topics through `pylotos.policy`.
"""

import asyncio
import json
import struct

import hal

from pylotos.config import cfg
from pylotos.policy import evaluate as policy_evaluate


def _encode_remaining_len(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            break
    return bytes(out)


def _encode_str(s):
    b = s.encode("utf-8") if isinstance(s, str) else bytes(s)
    return struct.pack(">H", len(b)) + b


def build_connect_packet(client_id, username="", password="", keepalive=60):
    """Build an MQTT 3.1.1 CONNECT packet."""
    flags = 0x02  # CleanSession
    payload = bytearray(_encode_str(client_id))
    if username:
        flags |= 0x80
        payload.extend(_encode_str(username))
    if password:
        flags |= 0x40
        payload.extend(_encode_str(password))
    var_hdr = b"\x00\x04MQTT\x04" + bytes((flags,)) + struct.pack(">H", keepalive)
    body = var_hdr + bytes(payload)
    return b"\x10" + _encode_remaining_len(len(body)) + body


def build_publish_packet(topic, payload, retain=False):
    """Build an MQTT 3.1.1 QoS-0 PUBLISH packet."""
    p = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    body = _encode_str(topic) + p
    hdr = 0x31 if retain else 0x30
    return bytes((hdr,)) + _encode_remaining_len(len(body)) + body


def build_subscribe_packet(packet_id, topic):
    """Build an MQTT 3.1.1 QoS-0 SUBSCRIBE packet."""
    body = struct.pack(">H", packet_id & 0xFFFF) + _encode_str(topic) + b"\x00"
    return b"\x82" + _encode_remaining_len(len(body)) + body


def build_ha_discovery_messages(node_id=None, prefix="homeassistant"):
    """Generate Home Assistant MQTT Auto-Discovery `(topic, json_payload)` tuples."""
    info = hal.describe()
    bid = str(info.get("board_id", "pylotos"))
    nid = node_id or bid
    base = "pylotos/" + nid
    device = {
        "identifiers": ["pylotos_" + nid],
        "name": str(info.get("board_name", bid)),
        "manufacturer": "PylotOS",
        "model": bid,
        "sw_version": str(info.get("kernel_version", "0.1.0")),
    }
    sensors = [
        ("heap_free", "Heap Free", "B", "data_size", "{{ value_json.heap_free }}"),
        ("uptime_s", "Uptime", "s", "duration", "{{ value_json.uptime_s }}"),
    ]
    caps = info.get("caps") or []
    if "battery" in caps:
        sensors.append(("battery_pct", "Battery", "%", "battery", "{{ value_json.battery_pct }}"))
    if "wifi" in caps:
        sensors.append(("wifi_rssi", "Wi-Fi RSSI", "dBm", "signal_strength", "{{ value_json.wifi_rssi }}"))

    msgs = []
    for key, label, unit, dev_cls, tpl in sensors:
        topic = prefix + "/sensor/pylotos_" + nid + "/" + key + "/config"
        doc = {
            "name": label,
            "unique_id": "pylotos_" + nid + "_" + key,
            "state_topic": base + "/state",
            "unit_of_measurement": unit,
            "device_class": dev_cls,
            "value_template": tpl,
            "device": device,
        }
        msgs.append((topic, json.dumps(doc)))
    return msgs


class MqttHaService:
    """Cooperative asyncio MQTT + Home Assistant Discovery background client."""

    def __init__(self, host=None, port=1883, username="", password="", node_id=None):
        self.host = host or cfg.get("mqtt_host", "")
        self.port = int(port or cfg.get("mqtt_port", 1883))
        self.username = username or cfg.get("mqtt_user", "")
        self.password = password or cfg.get("mqtt_pass", "")
        self.node_id = node_id or str(hal.board_info().get("board_id", "pylotos"))
        self.connected = False
        self._reader = None
        self._writer = None

    async def connect(self):
        if not self.host:
            raise ValueError("mqtt_host not configured")
        self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
        pkt = build_connect_packet("pylotos-" + self.node_id, self.username, self.password)
        self._writer.write(pkt)
        await self._writer.drain()
        ack = await self._reader.readexactly(4)
        if len(ack) < 4 or ack[0] != 0x20 or ack[3] != 0x00:
            raise OSError("MQTT CONNACK rejected")
        self.connected = True
        return True

    async def publish(self, topic, payload, retain=False):
        if not self.connected or self._writer is None:
            raise OSError("MQTT not connected")
        self._writer.write(build_publish_packet(topic, payload, retain=retain))
        await self._writer.drain()

    async def publish_ha_discovery(self, prefix="homeassistant"):
        msgs = build_ha_discovery_messages(node_id=self.node_id, prefix=prefix)
        for topic, payload in msgs:
            await self.publish(topic, payload, retain=True)
        return len(msgs)

    publish_discovery = publish_ha_discovery

    async def publish_state(self, state_dict):
        await self.publish("pylotos/" + self.node_id + "/state", json.dumps(state_dict), retain=False)

    def authorize_command(self, action, target=""):
        """Evaluate an incoming MQTT command against PylotOS runtime policy."""
        return policy_evaluate(action, target=target, source="mqtt")

    async def close(self):
        self.connected = False
        if self._writer is not None:
            try:
                self._writer.write(b"\xe0\x00")
                await self._writer.drain()
            except Exception:
                pass
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None
            self._reader = None
