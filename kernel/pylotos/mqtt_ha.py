"""Lightweight Zero-Dependency Async MQTT 3.1.1 + Home Assistant Auto-Discovery Service.

Publishes `homeassistant/sensor/pylotos_<node>/*/config` discovery descriptors generated
from `hal.describe()`, forwards OS Event Bus (`pylotos.events`) telemetry, and validates
incoming MQTT command topics through `pylotos.policy`.
"""

import struct

import hal

from pylotos._compat import asyncio, json
from pylotos.config import cfg
from pylotos.policy import evaluate as policy_evaluate

_HA_SENSORS = (
    "|heap_free|Heap Free|B|data_size\n"
    "|uptime_s|Uptime|s|duration\n"
    "battery|battery_pct|Battery|%|battery\n"
    "wifi|wifi_rssi|Wi-Fi RSSI|dBm|signal_strength"
)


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


def _pkt(hdr, body):
    return bytes((hdr,)) + _encode_remaining_len(len(body)) + body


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
    return _pkt(0x10, b"\x00\x04MQTT\x04" + bytes((flags,)) + struct.pack(">H", keepalive) + bytes(payload))


def build_publish_packet(topic, payload, retain=False):
    """Build an MQTT 3.1.1 QoS-0 PUBLISH packet."""
    p = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    return _pkt(0x31 if retain else 0x30, _encode_str(topic) + p)


def build_subscribe_packet(packet_id, topic):
    """Build an MQTT 3.1.1 QoS-0 SUBSCRIBE packet."""
    return _pkt(0x82, struct.pack(">H", packet_id & 0xFFFF) + _encode_str(topic) + b"\x00")


def build_ha_discovery_messages(node_id=None, prefix="homeassistant"):
    """Generate Home Assistant MQTT Auto-Discovery `(topic, json_payload)` tuples."""
    info = hal.describe()
    bid = str(info.get("board_id", "pylotos"))
    nid = node_id or bid
    uid_pfx = "pylotos_" + nid
    state_topic = "pylotos/" + nid + "/state"
    device = {
        "identifiers": [uid_pfx],
        "name": str(info.get("board_name", bid)),
        "manufacturer": "PylotOS",
        "model": bid,
        "sw_version": str(info.get("kernel_version", "0.1.0")),
    }
    caps = info.get("caps") or ()
    msgs = []
    for row in _HA_SENSORS.split("\n"):
        cap, key, label, unit, dev_cls = row.split("|")
        if cap and cap not in caps:
            continue
        topic = "{}/sensor/{}/{}/config".format(prefix, uid_pfx, key)
        doc = {
            "name": label,
            "unique_id": uid_pfx + "_" + key,
            "state_topic": state_topic,
            "unit_of_measurement": unit,
            "device_class": dev_cls,
            "value_template": "{{ value_json." + key + " }}",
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
