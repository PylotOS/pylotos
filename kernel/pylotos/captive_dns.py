"""Lightweight cooperative UDP `:53` Captive Portal DNS responder (`pylotos.captive_dns`).

Runs strictly while the First-Boot Rescue SoftAP (`192.168.4.1`) is active so phones,
tablets, and laptops automatically open PylotOS's Setup Control Center (`:8080`) on connect.
"""

try:
    import socket
except ImportError:
    import usocket as socket  # type: ignore


def _ipv4_to_bytes(ip_str):
    parts = str(ip_str or "192.168.4.1").strip().split(".")
    if len(parts) != 4:
        return b"\xc0\xa8\x04\x01"
    out = bytearray(4)
    for i in range(4):
        v = int(parts[i])
        if v < 0 or v > 255:
            return b"\xc0\xa8\x04\x01"
        out[i] = v
    return bytes(out)


def build_dns_response(query, ip_str="192.168.4.1"):
    """Build a minimal RFC 1035 DNS A-record response pointing any domain to `ip_str`.

    Returns `None` if `query` is truncated or malformed.
    """
    if not query or len(query) < 12:
        return None
    qdcount = (query[4] << 8) | query[5]
    if qdcount < 1:
        return None

    # Walk the first Question QNAME to find the exact end of the Question section
    idx = 12
    n = len(query)
    while idx < n:
        llen = query[idx]
        idx += 1
        if llen == 0:
            break
        if (llen & 0xC0) == 0xC0:
            idx += 1
            break
        idx += llen
    q_end = idx + 4  # QTYPE (2) + QCLASS (2)
    if q_end > n:
        return None

    txid = query[0:2]
    question = query[12:q_end]
    ip_bytes = _ipv4_to_bytes(ip_str)

    # Header: QR=1, AA=1, RD=copied, RA=0, RCODE=0 | QDCOUNT=1, ANCOUNT=1, NS=0, AR=0
    flags_hi = 0x84 | (query[2] & 0x01)
    header = bytes([
        txid[0],
        txid[1],
        flags_hi,
        0x00,
        0x00,
        0x01,
        0x00,
        0x01,
        0x00,
        0x00,
        0x00,
        0x00,
    ])
    # Answer: pointer 0xC00C -> QNAME, TYPE=A (1), CLASS=IN (1), TTL=60s, RDLENGTH=4, RDATA
    answer = b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + ip_bytes
    return header + question + answer


class CaptiveDnsServer:
    """Non-blocking wildcard UDP DNS responder polled from the OS cooperative loop."""

    def __init__(self, ip="192.168.4.1", port=53):
        self.ip = str(ip or "192.168.4.1")
        self.port = int(port)
        self.bound_port = self.port
        self._sock = None

    @property
    def is_running(self):
        return self._sock is not None

    def start(self, host="0.0.0.0", port=None):
        """Bind the non-blocking UDP socket if not already active."""
        if self._sock is not None:
            return True
        bind_port = self.port if port is None else int(port)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        try:
            s.bind((host, bind_port))
            s.setblocking(False)
            try:
                self.bound_port = int(s.getsockname()[1])
            except Exception:
                self.bound_port = bind_port
            self._sock = s
            return True
        except Exception:
            try:
                s.close()
            except Exception:
                pass
            return False

    def stop(self):
        """Close the UDP DNS socket."""
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def poll_once(self, max_packets=4):
        """Service up to `max_packets` pending UDP DNS queries without blocking."""
        if self._sock is None:
            return 0
        served = 0
        for _ in range(int(max_packets)):
            try:
                data, addr = self._sock.recvfrom(512)
            except OSError:
                break
            resp = build_dns_response(data, self.ip)
            if resp is not None:
                try:
                    self._sock.sendto(resp, addr)
                    served += 1
                except OSError:
                    pass
        return served


captive_dns = CaptiveDnsServer()
