"""Zero-dependency mDNS (`_pylotos._tcp.local.`) and LAN device discovery."""

from __future__ import annotations

import json
import os
import socket
import struct
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
PYLOTOS_SERVICE = "_pylotos._tcp.local."
DEFAULT_LAN_PORT = 8266

_TYPE_A = 1
_TYPE_PTR = 12
_TYPE_TXT = 16
_TYPE_AAAA = 28
_TYPE_SRV = 33


@dataclass
class DiscoveredDevice:
    """Metadata describing a discovered or configured PylotOS LAN device."""

    host: str
    port: int = DEFAULT_LAN_PORT
    name: str = ""
    hostname: str = ""
    board_id: str = ""
    board_name: str = ""
    chip: str = ""
    version: str = ""
    ota_schema: str = ""
    auth_mode: str = ""
    source: str = "manual"
    online: bool = False
    txt: dict[str, str] = field(default_factory=dict)
    info: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of the device."""
        return asdict(self)


def _encode_dns_name(name: str) -> bytes:
    out = bytearray()
    for label in name.strip(".").split("."):
        if not label:
            continue
        enc = label.encode("utf-8")
        if len(enc) > 63:
            raise ValueError(f"DNS label too long: {label!r}")
        out.append(len(enc))
        out.extend(enc)
    out.append(0)
    return bytes(out)


def _decode_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    orig_next = offset
    seen: set[int] = set()
    n = len(packet)

    while offset < n:
        if offset in seen:
            break
        seen.add(offset)
        length = packet[offset]
        if length == 0:
            offset += 1
            if not jumped:
                orig_next = offset
            break
        if (length & 0xC0) == 0xC0:
            if offset + 1 >= n:
                break
            ptr = ((length & 0x3F) << 8) | packet[offset + 1]
            if not jumped:
                orig_next = offset + 2
                jumped = True
            offset = ptr
            continue
        offset += 1
        if offset + length > n:
            break
        labels.append(packet[offset : offset + length].decode("utf-8", "replace"))
        offset += length
        if not jumped:
            orig_next = offset

    return ".".join(labels), orig_next


def build_mdns_ptr_query(service: str = PYLOTOS_SERVICE) -> bytes:
    """Build an RFC 6762 mDNS PTR query packet for a DNS-SD service name."""
    header = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    question = _encode_dns_name(service) + struct.pack(">HH", _TYPE_PTR, 1)
    return header + question


def _parse_txt_rdata(rdata: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    pos = 0
    n = len(rdata)
    while pos < n:
        ln = rdata[pos]
        pos += 1
        if pos + ln > n:
            break
        entry = rdata[pos : pos + ln].decode("utf-8", "replace")
        pos += ln
        if "=" in entry:
            k, v = entry.split("=", 1)
            out[k.strip()] = v.strip()
        elif entry:
            out[entry] = ""
    return out


def parse_mdns_packet(packet: bytes) -> dict[str, Any]:
    """Decode DNS-SD PTR, SRV, TXT, A, and AAAA records from a raw mDNS UDP datagram."""
    if len(packet) < 12:
        return {"ptrs": {}, "srvs": {}, "txts": {}, "addrs": {}}
    _txid, _flags, qdcount, ancount, nscount, arcount = struct.unpack(">HHHHHH", packet[:12])
    off = 12
    for _ in range(qdcount):
        _qname, off = _decode_dns_name(packet, off)
        off += 4

    ptrs: dict[str, list[str]] = {}
    srvs: dict[str, tuple[str, int]] = {}
    txts: dict[str, dict[str, str]] = {}
    addrs: dict[str, list[str]] = {}

    total_rr = ancount + nscount + arcount
    n = len(packet)
    for _ in range(total_rr):
        if off >= n:
            break
        name, off = _decode_dns_name(packet, off)
        if off + 10 > n:
            break
        rtype, _rclass, _ttl, rdlen = struct.unpack(">HHIH", packet[off : off + 10])
        off += 10
        if off + rdlen > n:
            break
        rdata_start = off
        rdata = packet[off : off + rdlen]
        off += rdlen

        lname = name.lower()
        if rtype == _TYPE_PTR:
            target, _ = _decode_dns_name(packet, rdata_start)
            ptrs.setdefault(lname, []).append(target)
        elif rtype == _TYPE_SRV and rdlen >= 6:
            _prio, _weight, port = struct.unpack(">HHH", rdata[:6])
            target, _ = _decode_dns_name(packet, rdata_start + 6)
            srvs[lname] = (target, port)
        elif rtype == _TYPE_TXT:
            txts[lname] = _parse_txt_rdata(rdata)
        elif rtype == _TYPE_A and rdlen == 4:
            addrs.setdefault(lname, []).append(socket.inet_ntoa(rdata))
        elif rtype == _TYPE_AAAA and rdlen == 16:
            addrs.setdefault(lname, []).append(socket.inet_ntop(socket.AF_INET6, rdata))

    return {"ptrs": ptrs, "srvs": srvs, "txts": txts, "addrs": addrs}


def records_to_devices(
    records: dict[str, Any],
    service: str = PYLOTOS_SERVICE,
    peer_ip: str = "",
) -> list[DiscoveredDevice]:
    """Assemble `DiscoveredDevice` objects from parsed mDNS DNS-SD records."""
    svc_key = service.strip(".").lower()
    ptrs: dict[str, list[str]] = records.get("ptrs", {})
    srvs: dict[str, tuple[str, int]] = records.get("srvs", {})
    txts: dict[str, dict[str, str]] = records.get("txts", {})
    addrs: dict[str, list[str]] = records.get("addrs", {})

    instances = list(ptrs.get(svc_key, []))
    if not instances:
        instances = [k for k in srvs if k.endswith("." + svc_key)]

    devices: list[DiscoveredDevice] = []
    for inst in instances:
        linst = inst.lower()
        target_host, port = srvs.get(linst, ("", DEFAULT_LAN_PORT))
        txt = dict(txts.get(linst, {}))
        ip_list = addrs.get(target_host.lower(), []) if target_host else []
        host = ip_list[0] if ip_list else (peer_ip or target_host)
        if not host:
            continue
        devices.append(
            DiscoveredDevice(
                host=host,
                port=int(port or DEFAULT_LAN_PORT),
                name=inst.split("." + svc_key)[0],
                hostname=target_host,
                board_id=txt.get("board", ""),
                chip=txt.get("chip", ""),
                version=txt.get("ver", ""),
                source="mdns",
                txt=txt,
            )
        )
    return devices


def browse_mdns(
    timeout_s: float = 1.0,
    service: str = PYLOTOS_SERVICE,
) -> list[DiscoveredDevice]:
    """Send an mDNS PTR query for `_pylotos._tcp.local.` and collect responses."""
    query = build_mdns_ptr_query(service)
    found: dict[tuple[str, int], DiscoveredDevice] = {}

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(0.2)
        try:
            sock.sendto(query, (MDNS_ADDR, MDNS_PORT))
        except OSError:
            return []

        deadline = time.monotonic() + max(0.1, float(timeout_s))
        merged: dict[str, Any] = {"ptrs": {}, "srvs": {}, "txts": {}, "addrs": {}}
        peer_ips: dict[str, str] = {}

        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break
            parsed = parse_mdns_packet(data)
            for k, v in parsed["ptrs"].items():
                merged["ptrs"].setdefault(k, [])
                for item in v:
                    if item not in merged["ptrs"][k]:
                        merged["ptrs"][k].append(item)
            for k, v in parsed["srvs"].items():
                merged["srvs"][k] = v
                peer_ips[k] = addr[0]
            for k, v in parsed["txts"].items():
                merged["txts"][k] = v
            for k, v in parsed["addrs"].items():
                merged["addrs"].setdefault(k, [])
                for ip in v:
                    if ip not in merged["addrs"][k]:
                        merged["addrs"][k].append(ip)

        for dev in records_to_devices(merged, service=service):
            found[(dev.host, dev.port)] = dev
        if not found:
            for inst, (target, port) in merged["srvs"].items():
                if inst.endswith("." + service.strip(".").lower()):
                    host = peer_ips.get(inst, target)
                    if host:
                        found[(host, port)] = DiscoveredDevice(
                            host=host,
                            port=port,
                            name=inst,
                            hostname=target,
                            source="mdns",
                            txt=dict(merged["txts"].get(inst, {})),
                        )
    finally:
        sock.close()

    return list(found.values())


def parse_host_spec(spec: str, default_port: int = DEFAULT_LAN_PORT) -> tuple[str, int]:
    """Parse `'host'`, `'host:port'`, or `'http://host:port'` into `(host, port)`."""
    raw = str(spec or "").strip()
    if raw.startswith("http://"):
        raw = raw[7:]
    elif raw.startswith("https://"):
        raw = raw[8:]
    raw = raw.split("/", 1)[0]
    if ":" in raw and not raw.startswith("["):
        host, port_s = raw.rsplit(":", 1)
        return host.strip(), int(port_s)
    return raw.strip(), int(default_port)


def load_configured_devices(
    extra_hosts: list[str] | None = None,
    config_path: Path | None = None,
) -> list[DiscoveredDevice]:
    """Load static devices from explicit args, `PYLOTOS_DEVICES` env, and config JSON."""
    specs: list[tuple[str, int, str]] = []

    for h in extra_hosts or []:
        if h and str(h).strip():
            host, port = parse_host_spec(str(h))
            specs.append((host, port, "arg"))

    env_raw = os.environ.get("PYLOTOS_DEVICES", "").strip()
    if env_raw:
        if env_raw.startswith("["):
            try:
                parsed = json.loads(env_raw)
                for item in parsed:
                    if isinstance(item, str):
                        host, port = parse_host_spec(item)
                        specs.append((host, port, "env"))
                    elif isinstance(item, dict) and item.get("host"):
                        specs.append(
                            (
                                str(item["host"]),
                                int(item.get("port", DEFAULT_LAN_PORT)),
                                "env",
                            )
                        )
            except Exception:
                pass
        else:
            for item in env_raw.split(","):
                item = item.strip()
                if item:
                    host, port = parse_host_spec(item)
                    specs.append((host, port, "env"))

    cfg_file = config_path or (Path.home() / ".config" / "pylotos" / "devices.json")
    if cfg_file.is_file():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            items = data.get("devices", data) if isinstance(data, dict) else data
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, str):
                        host, port = parse_host_spec(item)
                        specs.append((host, port, "config"))
                    elif isinstance(item, dict) and item.get("host"):
                        specs.append(
                            (
                                str(item["host"]),
                                int(item.get("port", DEFAULT_LAN_PORT)),
                                "config",
                            )
                        )
        except Exception:
            pass

    out: list[DiscoveredDevice] = []
    seen: set[tuple[str, int]] = set()
    for host, port, src in specs:
        if host and (host, port) not in seen:
            seen.add((host, port))
            out.append(DiscoveredDevice(host=host, port=port, source=src))
    return out


def probe_device_info(dev: DiscoveredDevice, timeout_s: float = 2.0) -> DiscoveredDevice:
    """Enrich a `DiscoveredDevice` by querying `GET /api/ota/info`."""
    url = f"http://{dev.host}:{dev.port}/api/ota/info"
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "pylotos-mcp/0.1"})
    try:
        with urlopen(req, timeout=timeout_s) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict):
                    dev.online = True
                    dev.info = data
                    dev.board_id = str(data.get("board_id", dev.board_id) or dev.board_id)
                    dev.board_name = str(data.get("board_name", dev.board_name) or dev.board_name)
                    dev.chip = str(data.get("chip", dev.chip) or dev.chip)
                    dev.version = str(data.get("version", dev.version) or dev.version)
                    dev.auth_mode = str(data.get("auth_mode", "") or "")
                    ota = data.get("ota") or {}
                    if isinstance(ota, dict):
                        dev.ota_schema = str(ota.get("ota_schema", "") or "")
                    if not dev.hostname and data.get("hostname"):
                        dev.hostname = str(data["hostname"])
    except (URLError, OSError, ValueError):
        dev.online = False
    return dev


def discover_devices(
    *,
    timeout_s: float = 1.0,
    extra_hosts: list[str] | None = None,
    use_mdns: bool = True,
    probe: bool = True,
    probe_timeout_s: float = 2.0,
    config_path: Path | None = None,
) -> list[DiscoveredDevice]:
    """Discover PylotOS devices via mDNS + static config and optionally probe `/api/ota/info`."""
    merged: dict[tuple[str, int], DiscoveredDevice] = {}

    for dev in load_configured_devices(extra_hosts=extra_hosts, config_path=config_path):
        merged[(dev.host, dev.port)] = dev

    if use_mdns:
        for dev in browse_mdns(timeout_s=timeout_s):
            key = (dev.host, dev.port)
            if key not in merged:
                merged[key] = dev

    devices = list(merged.values())
    if probe:
        for dev in devices:
            probe_device_info(dev, timeout_s=probe_timeout_s)
    return devices
